#!/usr/bin/env python3
"""verify_payment.py — multi-asset, READ-ONLY on-chain payment verifier for Bnlestry0xI.

No keys, no signing, no wallet. Stdlib only. Never trust a screenshot — run this.

Usage:
    python3 verify_payment.py <chain> <asset> <tx_hash> <recipient> <expected> [options]
    python3 verify_payment.py --list          # supported chain/asset pairs + contracts
    python3 verify_payment.py --selftest      # offline unit tests

    <expected> is a human amount in the asset's unit: 60 = 60 USDC, 0.25 = 0.25 LTC.

Options:
    --exact          fail on overpayment too (default: overpay passes with a warning)
    --min-conf N     override minimum confirmations (defaults: BTC 2, LTC 1, EVM 1;
                     Solana uses 'finalized' commitment; Tron uses the solidified API)
    --rpc URL        put URL first in the endpoint failover list (repeatable)

Exit codes: 0 = verified · 1 = verification failed · 2 = usage / network error

Adapters
    evm-token   USDC/USDT on base, arbitrum, optimism, polygon   eth_getTransactionReceipt
    evm-native  ETH on base, arbitrum, optimism                   eth_getTransactionByHash
    solana-spl  USDC/USDT on solana                               getTransaction (finalized)
    tron-trc20  USDT on tron                                      walletsolidity/gettransactioninfobyid
    utxo        BTC on bitcoin, LTC on litecoin                   Esplora API, Blockchair fallback

High-value deals (>= 500 USD-equivalent stables, or any BTC): this tool's result is
necessary but NOT sufficient — also open the explorer link it prints and confirm by eye.
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterable

UA = "Bnlestry0xI-verify-payment/2.0 (+read-only)"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
HIGH_VALUE_STABLE = Decimal("500")


class UsageError(Exception):
    """Bad CLI input / unsupported pair -> exit 2."""


class NetworkError(Exception):
    """Every endpoint failed -> exit 2 (unknown, NOT 'failed')."""


class VerificationError(Exception):
    """Chain data says the payment is not valid -> exit 1."""


# --------------------------------------------------------------------------- registry
# Every contract / mint below was checked live (symbol + decimals + deployed code) on
# 2026-12-25. Note: Arbitrum and Polygon USDT now report symbol "USD₮0"/"USDT0" — Tether's
# official USDT0 upgrade at the SAME contract address; that is expected, not a lookalike.
EVM: dict[str, dict] = {
    "base": {
        "chain_id": 8453,
        "explorer": "https://basescan.org/tx/",
        "rpcs": ["https://mainnet.base.org", "https://base-rpc.publicnode.com",
                 "https://base.drpc.org", "https://1rpc.io/base"],
        "tokens": {"usdc": ("0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", 6)},
        "native": "eth",
    },
    "arbitrum": {
        "chain_id": 42161,
        "explorer": "https://arbiscan.io/tx/",
        "rpcs": ["https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com",
                 "https://arbitrum.drpc.org", "https://1rpc.io/arb"],
        "tokens": {"usdc": ("0xaf88d065e77c8cc2239327c5edb3a432268e5831", 6),
                   "usdt": ("0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9", 6)},
        "native": "eth",
    },
    "optimism": {
        "chain_id": 10,
        "explorer": "https://optimistic.etherscan.io/tx/",
        "rpcs": ["https://mainnet.optimism.io", "https://optimism-rpc.publicnode.com",
                 "https://optimism.drpc.org", "https://1rpc.io/op"],
        "tokens": {"usdc": ("0x0b2c639c533813f4aa9d7837caf62653d097ff85", 6)},
        "native": "eth",
    },
    "polygon": {
        "chain_id": 137,
        "explorer": "https://polygonscan.com/tx/",
        "rpcs": ["https://polygon-bor-rpc.publicnode.com", "https://polygon.drpc.org",
                 "https://polygon.gateway.tenderly.co", "https://rpc-mainnet.matic.quiknode.pro"],
        "tokens": {"usdc": ("0x3c499c542cef5e3811e1192ce70d8cc03d5c3359", 6),
                   "usdt": ("0xc2132d05d31c914a87c6611c10748aeb04b58e8f", 6)},
        "native": None,  # POL is not an accepted rail
    },
}
SOLANA = {
    "explorer": "https://solscan.io/tx/",
    "rpcs": ["https://api.mainnet-beta.solana.com", "https://solana-rpc.publicnode.com"],
    "tokens": {"usdc": ("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", 6),
               "usdt": ("Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", 6)},
}
TRON = {
    "explorer": "https://tronscan.org/#/transaction/",
    "apis": ["https://api.trongrid.io", "https://tron-rpc.publicnode.com"],
    "tokens": {"usdt": ("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", 6)},
}
UTXO = {
    "bitcoin": {"asset": "btc", "decimals": 8, "min_conf": 2,
                "explorer": "https://mempool.space/tx/",
                "esplora": ["https://mempool.space/api", "https://blockstream.info/api"],
                "blockchair": "https://api.blockchair.com/bitcoin",
                "prefixes": ("bc1", "1", "3")},
    "litecoin": {"asset": "ltc", "decimals": 8, "min_conf": 1,
                 "explorer": "https://litecoinspace.org/tx/",
                 "esplora": ["https://litecoinspace.org/api"],
                 "blockchair": "https://api.blockchair.com/litecoin",
                 "prefixes": ("ltc1", "L", "M", "3")},
}
STABLES = {"usdc", "usdt"}


def supported_pairs() -> list[tuple[str, str, str, str]]:
    """(chain, asset, adapter, contract/mint) for --list and docs."""
    out = []
    for c, cfg in EVM.items():
        for a, (addr, _) in cfg["tokens"].items():
            out.append((c, a, "evm-token", addr))
        if cfg["native"]:
            out.append((c, cfg["native"], "evm-native", "native"))
    for a, (mint, _) in SOLANA["tokens"].items():
        out.append(("solana", a, "solana-spl", mint))
    for a, (addr, _) in TRON["tokens"].items():
        out.append(("tron", a, "tron-trc20", addr))
    for c, cfg in UTXO.items():
        out.append((c, cfg["asset"], "utxo", "native"))
    return out


# --------------------------------------------------------------------------- amounts
def parse_amount(value: Any, decimals: int) -> int:
    """Human amount -> integer base units, exactly (Decimal, never float math).
    Rejects <= 0, non-finite, bools, and more precision than the asset has."""
    if isinstance(value, bool):
        raise UsageError("invalid amount: bool")
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise UsageError(f"invalid amount: {value!r}")
    if not d.is_finite() or d <= 0:
        raise UsageError(f"amount must be a positive finite number: {value!r}")
    units = d.scaleb(decimals)
    if units != units.to_integral_value():
        raise UsageError(f"amount {value!r} has more than {decimals} decimals")
    return int(units)


def fmt_units(units: int, decimals: int) -> str:
    s = format(Decimal(units).scaleb(-decimals), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _hex_int(v: Any, field: str = "value") -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if not isinstance(v, str):
        raise ValueError(f"{field}: not hex")
    s = v[2:] if v.lower().startswith("0x") else v
    if s == "":
        return 0
    return int(s, 16)


# --------------------------------------------------------------------------- addresses
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            raise ValueError(f"invalid base58 char {ch!r}")
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + raw


def norm_evm_address(a: str) -> str:
    a = (a or "").strip().lower()
    if not (a.startswith("0x") and len(a) == 42 and all(c in "0123456789abcdef" for c in a[2:])):
        raise UsageError(f"invalid EVM address: {a!r}")
    return a


def tron_to_hex(addr: str) -> str:
    """T-address (base58check) -> 20-byte hex, no 0x/41 prefix. Validates checksum."""
    try:
        raw = b58decode(addr.strip())
    except ValueError as e:
        raise UsageError(f"invalid Tron address: {e}")
    if len(raw) != 25 or raw[0] != 0x41:
        raise UsageError(f"invalid Tron address: {addr!r}")
    body, chk = raw[:21], raw[21:]
    if hashlib.sha256(hashlib.sha256(body).digest()).digest()[:4] != chk:
        raise UsageError(f"invalid Tron address checksum: {addr!r}")
    return body[1:].hex()


def norm_solana_address(a: str) -> str:
    a = (a or "").strip()
    try:
        if len(b58decode(a)) != 32:
            raise ValueError
    except ValueError:
        raise UsageError(f"invalid Solana address: {a!r}")
    return a


def norm_utxo_address(chain: str, a: str) -> str:
    a = (a or "").strip()
    cfg = UTXO[chain]
    low = a.lower()
    bech_prefix = cfg["prefixes"][0]
    if low.startswith(bech_prefix):
        if not all(c in "qpzry9x8gf2tvdw0s3jn54khce6mua7l" for c in low[len(bech_prefix):]):
            raise UsageError(f"invalid {chain} bech32 address: {a!r}")
        return low
    if a.startswith(cfg["prefixes"][1:]) and 26 <= len(a) <= 35 and all(c in B58 for c in a):
        return a
    raise UsageError(f"invalid {chain} address: {a!r}")


def norm_txid(kind: str, tx: str) -> str:
    t = (tx or "").strip()
    if kind in ("evm-token", "evm-native"):
        t = t.lower()
        if not (t.startswith("0x") and len(t) == 66 and all(c in "0123456789abcdef" for c in t[2:])):
            raise UsageError(f"invalid EVM tx hash: {tx!r}")
        return t
    if kind in ("tron-trc20", "utxo"):
        t = t.lower()
        t = t[2:] if t.startswith("0x") else t
        if len(t) != 64 or not all(c in "0123456789abcdef" for c in t):
            raise UsageError(f"invalid tx id: {tx!r}")
        return t
    if kind == "solana-spl":
        try:
            if len(b58decode(t)) != 64:
                raise ValueError
        except ValueError:
            raise UsageError(f"invalid Solana signature: {tx!r}")
        return t
    raise UsageError(f"unknown adapter {kind}")


# --------------------------------------------------------------------------- policy
def settle(received: int, expected: int, decimals: int, exact: bool) -> dict:
    """Common amount policy: underpay fails; overpay passes with a warning unless --exact."""
    if received <= 0:
        raise VerificationError("no transfer to the recipient found in this transaction")
    if received < expected:
        raise VerificationError(
            f"underpaid: received {fmt_units(received, decimals)}, "
            f"expected {fmt_units(expected, decimals)}")
    out = {"received": fmt_units(received, decimals), "received_units": received}
    if received > expected:
        msg = f"overpaid by {fmt_units(received - expected, decimals)} — decide refund manually"
        if exact:
            raise VerificationError(msg)
        out["warnings"] = [msg]
    return out


def need_conf(confs: int, minimum: int) -> None:
    if confs < minimum:
        raise VerificationError(f"only {confs} confirmation(s); need >= {minimum}")


# --------------------------------------------------------------------------- adapter: EVM
def check_evm_token(receipt: dict | None, *, token: str, recipient: str, expected: int,
                    decimals: int, chain_id_seen: int, chain_id_expected: int,
                    head_block: int | None, min_conf: int = 1, exact: bool = False) -> dict:
    if chain_id_seen != chain_id_expected:
        raise VerificationError(f"wrong chain: node reports {chain_id_seen}, expected {chain_id_expected}")
    if not receipt:
        raise VerificationError("transaction not found or not yet mined")
    if str(receipt.get("status", "")).lower() not in ("0x1", "1"):
        raise VerificationError(f"transaction reverted (status {receipt.get('status')!r})")
    token, recipient = token.lower(), recipient.lower()
    total, malformed = 0, 0
    for log in receipt.get("logs") or []:
        try:
            if not isinstance(log, dict) or log.get("removed"):
                continue
            if str(log.get("address", "")).lower() != token:
                continue
            topics = log.get("topics") or []
            if len(topics) < 3 or str(topics[0]).lower() != TRANSFER_TOPIC:
                continue
            to = "0x" + str(topics[2])[-40:].lower()
            if len(str(topics[2])) != 66:
                raise ValueError("bad topic length")
            if to != recipient:
                continue
            total += _hex_int(log.get("data"), "data")
        except (ValueError, TypeError):
            malformed += 1
    out = settle(total, expected, decimals, exact)
    confs = 0
    if head_block is not None and receipt.get("blockNumber") is not None:
        confs = head_block - _hex_int(receipt["blockNumber"], "blockNumber") + 1
        need_conf(confs, min_conf)
        out["confirmations"] = confs
    if malformed:
        out.setdefault("warnings", []).append(f"skipped {malformed} malformed log(s)")
    return out


def check_evm_native(tx: dict | None, receipt: dict | None, *, recipient: str, expected: int,
                     chain_id_seen: int, chain_id_expected: int, head_block: int | None,
                     min_conf: int = 1, exact: bool = False) -> dict:
    if chain_id_seen != chain_id_expected:
        raise VerificationError(f"wrong chain: node reports {chain_id_seen}, expected {chain_id_expected}")
    if not tx or not receipt:
        raise VerificationError("transaction not found or not yet mined")
    if str(receipt.get("status", "")).lower() not in ("0x1", "1"):
        raise VerificationError("transaction reverted")
    if tx.get("chainId") is not None and _hex_int(tx["chainId"]) != chain_id_expected:
        raise VerificationError("transaction signed for a different chain id")
    to = str(tx.get("to") or "").lower()
    if to != recipient.lower():
        raise VerificationError(
            "direct ETH transfer to recipient not found (tx.to differs). Payments routed "
            "through a contract/smart wallet need manual explorer review.")
    out = settle(_hex_int(tx.get("value", "0x0")), expected, 18, exact)
    if head_block is not None and receipt.get("blockNumber") is not None:
        confs = head_block - _hex_int(receipt["blockNumber"]) + 1
        need_conf(confs, min_conf)
        out["confirmations"] = confs
    return out


# --------------------------------------------------------------------------- adapter: Solana
def _sol_account_keys(tx: dict) -> list[str]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg.get("accountKeys") or []]
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    return keys + list(loaded.get("writable") or []) + list(loaded.get("readonly") or [])


def check_solana_spl(tx: dict | None, *, mint: str, recipient: str, expected: int,
                     decimals: int, exact: bool = False) -> dict:
    """`tx` = getTransaction(jsonParsed, commitment=finalized). `recipient` may be the
    wallet (token-account owner) or the token account (ATA) itself."""
    if not tx:
        raise VerificationError("transaction not found or not yet finalized")
    meta = tx.get("meta")
    if not isinstance(meta, dict):
        raise VerificationError("malformed transaction: no meta")
    if meta.get("err") is not None:
        raise VerificationError(f"transaction failed on-chain: {meta.get('err')!r}")
    keys = _sol_account_keys(tx)

    def index(bals: Any) -> dict[int, tuple[str, str, int]]:
        out = {}
        for b in bals or []:
            try:
                out[int(b["accountIndex"])] = (b.get("mint", ""), b.get("owner", ""),
                                               int(b["uiTokenAmount"]["amount"]))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    pre, post = index(meta.get("preTokenBalances")), index(meta.get("postTokenBalances"))
    delta = 0
    for idx in set(pre) | set(post):
        m, owner, _ = post.get(idx) or pre.get(idx)
        if m != mint:
            continue
        acct = keys[idx] if idx < len(keys) else ""
        if recipient not in (owner, acct):
            continue
        delta += (post.get(idx, (m, owner, 0))[2]) - (pre.get(idx, (m, owner, 0))[2])
    return settle(delta, expected, decimals, exact)


# --------------------------------------------------------------------------- adapter: Tron
def check_tron_trc20(info: dict | None, *, contract_hex: str, recipient_hex: str,
                     expected: int, decimals: int, exact: bool = False) -> dict:
    """`info` = walletsolidity/gettransactioninfobyid (only returns once irreversible)."""
    if not info:
        raise VerificationError("transaction not found or not yet solidified (irreversible)")
    if info.get("result") == "FAILED":
        raise VerificationError(f"transaction failed: {info.get('resMessage', '')}")
    rcpt = (info.get("receipt") or {}).get("result")
    if rcpt != "SUCCESS":
        raise VerificationError(f"contract execution not successful: {rcpt!r}")
    contract_hex, recipient_hex = contract_hex.lower(), recipient_hex.lower()
    total, malformed = 0, 0
    for log in info.get("log") or []:
        try:
            addr = str(log.get("address", "")).lower()
            addr = addr[2:] if addr.startswith("41") and len(addr) == 42 else addr
            if addr != contract_hex:
                continue
            topics = [str(t).lower().removeprefix("0x") for t in log.get("topics") or []]
            if len(topics) < 3 or topics[0] != TRANSFER_TOPIC[2:]:
                continue
            if len(topics[2]) != 64:
                raise ValueError("bad topic")
            if topics[2][-40:] != recipient_hex:
                continue
            total += _hex_int(log.get("data") or "", "data")
        except (ValueError, TypeError, AttributeError):
            malformed += 1
    out = settle(total, expected, decimals, exact)
    out["block"] = info.get("blockNumber")
    if malformed:
        out.setdefault("warnings", []).append(f"skipped {malformed} malformed log(s)")
    return out


# --------------------------------------------------------------------------- adapter: UTXO
def normalize_blockchair(resp: dict, txid: str) -> tuple[dict | None, int | None]:
    """Blockchair dashboard -> (esplora-shaped tx, tip height)."""
    data = (resp or {}).get("data") or {}
    entry = data.get(txid)
    if not entry:
        return None, None
    tx = entry.get("transaction") or {}
    block = tx.get("block_id", -1)
    vout = [{"scriptpubkey_address": o.get("recipient"), "value": int(o.get("value", 0))}
            for o in entry.get("outputs") or []]
    tip = ((resp.get("context") or {}).get("state"))
    status = {"confirmed": isinstance(block, int) and block > 0,
              "block_height": block if isinstance(block, int) and block > 0 else None}
    return {"txid": txid, "vout": vout, "status": status}, tip


def check_utxo(tx: dict | None, tip_height: int | None, *, address: str, expected: int,
               decimals: int, min_conf: int, exact: bool = False) -> dict:
    if not tx:
        raise VerificationError("transaction not found")
    total = 0
    for o in tx.get("vout") or []:
        a = o.get("scriptpubkey_address") or ""
        a = a.lower() if a.lower().startswith(("bc1", "ltc1")) else a
        if a == address:
            try:
                total += int(o.get("value", 0))
            except (TypeError, ValueError):
                continue
    out = settle(total, expected, decimals, exact)
    st = tx.get("status") or {}
    if not st.get("confirmed") or st.get("block_height") is None or tip_height is None:
        confs = 0
    else:
        confs = int(tip_height) - int(st["block_height"]) + 1
    need_conf(confs, min_conf)
    out["confirmations"] = confs
    return out


# --------------------------------------------------------------------------- network
def http_json(url: str, payload: Any = None, timeout: float = 20.0) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"User-Agent": UA, "Accept": "application/json",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
    return json.loads(body) if body.strip().startswith(("{", "[")) else body.strip()


def failover(urls: Iterable[str], fn: Callable[[str], Any]) -> Any:
    errs = []
    for u in urls:
        try:
            return fn(u)
        except VerificationError:
            raise
        except Exception as e:  # network / decode / rpc error -> next endpoint
            errs.append(f"{u.split('/')[2]}: {type(e).__name__}: {str(e)[:80]}")
    raise NetworkError("all endpoints failed — " + " | ".join(errs))


def rpc(url: str, method: str, params: list) -> Any:
    r = http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if not isinstance(r, dict):
        raise ValueError("non-JSON RPC response")
    if r.get("error"):
        raise ValueError(f"rpc error {r['error']}")
    return r.get("result")


def fetch_evm(cfg: dict, txid: str, native: bool, rpcs: list[str]) -> tuple:
    def go(u: str):
        cid = _hex_int(rpc(u, "eth_chainId", []))
        rcpt = rpc(u, "eth_getTransactionReceipt", [txid])
        tx = rpc(u, "eth_getTransactionByHash", [txid]) if native else None
        head = _hex_int(rpc(u, "eth_blockNumber", []))
        return cid, rcpt, tx, head
    return failover(rpcs, go)


def fetch_solana(txid: str, rpcs: list[str]) -> dict | None:
    opts = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "finalized"}
    return failover(rpcs, lambda u: rpc(u, "getTransaction", [txid, opts]))


def fetch_tron(txid: str, apis: list[str]) -> dict | None:
    return failover(apis, lambda u: http_json(f"{u}/walletsolidity/gettransactioninfobyid",
                                              {"value": txid}))


def fetch_utxo(cfg: dict, txid: str, extra: list[str]) -> tuple:
    def esplora(base: str):
        tx = http_json(f"{base}/tx/{txid}")
        tip = int(http_json(f"{base}/blocks/tip/height"))
        return tx, tip
    try:
        return failover(extra + cfg["esplora"], esplora)
    except NetworkError as first:
        try:
            return normalize_blockchair(http_json(f"{cfg['blockchair']}/dashboards/transaction/{txid}"), txid)
        except Exception as e:
            raise NetworkError(f"{first} | blockchair: {e}")


# --------------------------------------------------------------------------- orchestration
def verify(chain: str, asset: str, txid: str, recipient: str, expected: Any, *,
           exact: bool = False, min_conf: int | None = None,
           extra_rpcs: list[str] | None = None) -> dict:
    chain, asset = chain.lower().strip(), asset.lower().strip()
    extra = list(extra_rpcs or [])
    base = {"chain": chain, "asset": asset}

    if chain in EVM:
        cfg = EVM[chain]
        native = asset == cfg["native"]
        if not native and asset not in cfg["tokens"]:
            raise UsageError(f"{asset} on {chain} is not an accepted rail")
        kind = "evm-native" if native else "evm-token"
        txid = norm_txid(kind, txid)
        rcp = norm_evm_address(recipient)
        decimals = 18 if native else cfg["tokens"][asset][1]
        exp = parse_amount(expected, decimals)
        cid, rcpt, tx, head = fetch_evm(cfg, txid, native, extra + cfg["rpcs"])
        mc = 1 if min_conf is None else min_conf
        if native:
            res = check_evm_native(tx, rcpt, recipient=rcp, expected=exp, chain_id_seen=cid,
                                   chain_id_expected=cfg["chain_id"], head_block=head,
                                   min_conf=mc, exact=exact)
        else:
            res = check_evm_token(rcpt, token=cfg["tokens"][asset][0], recipient=rcp,
                                  expected=exp, decimals=decimals, chain_id_seen=cid,
                                  chain_id_expected=cfg["chain_id"], head_block=head,
                                  min_conf=mc, exact=exact)
        base.update(chain_id=cfg["chain_id"],
                    contract=None if native else cfg["tokens"][asset][0])
        explorer = cfg["explorer"] + txid

    elif chain == "solana":
        if asset not in SOLANA["tokens"]:
            raise UsageError(f"{asset} on solana is not an accepted rail")
        mint, decimals = SOLANA["tokens"][asset]
        txid = norm_txid("solana-spl", txid)
        rcp = norm_solana_address(recipient)
        exp = parse_amount(expected, decimals)
        res = check_solana_spl(fetch_solana(txid, extra + SOLANA["rpcs"]), mint=mint,
                               recipient=rcp, expected=exp, decimals=decimals, exact=exact)
        res["confirmations"] = "finalized"
        base.update(mint=mint)
        explorer = SOLANA["explorer"] + txid

    elif chain == "tron":
        if asset not in TRON["tokens"]:
            raise UsageError(f"{asset} on tron is not an accepted rail")
        contract, decimals = TRON["tokens"][asset]
        txid = norm_txid("tron-trc20", txid)
        rcp_hex = tron_to_hex(recipient)
        rcp = recipient.strip()
        exp = parse_amount(expected, decimals)
        res = check_tron_trc20(fetch_tron(txid, extra + TRON["apis"]),
                               contract_hex=tron_to_hex(contract), recipient_hex=rcp_hex,
                               expected=exp, decimals=decimals, exact=exact)
        res["confirmations"] = "solidified"
        base.update(contract=contract)
        explorer = TRON["explorer"] + txid

    elif chain in UTXO:
        cfg = UTXO[chain]
        if asset != cfg["asset"]:
            raise UsageError(f"{asset} on {chain} is not an accepted rail")
        decimals = cfg["decimals"]
        txid = norm_txid("utxo", txid)
        rcp = norm_utxo_address(chain, recipient)
        exp = parse_amount(expected, decimals)
        tx, tip = fetch_utxo(cfg, txid, extra)
        res = check_utxo(tx, tip, address=rcp, expected=exp, decimals=decimals,
                         min_conf=cfg["min_conf"] if min_conf is None else min_conf,
                         exact=exact)
        explorer = cfg["explorer"] + txid
    else:
        raise UsageError(f"unsupported chain {chain!r} (see --list)")

    out = {"ok": True, **base, "tx": txid, "recipient": rcp,
           "expected": fmt_units(exp, decimals), **res, "explorer": explorer}
    high = asset == "btc" or (asset in STABLES and Decimal(out["expected"]) >= HIGH_VALUE_STABLE)
    if high:
        out.setdefault("warnings", []).append(
            "high-value: confirm independently on the explorer link before delivering")
    return out


# --------------------------------------------------------------------------- CLI
def main(argv: list[str]) -> int:
    args = argv[1:]
    if "--selftest" in args:
        import unittest
        from pathlib import Path
        here = Path(__file__).resolve().parent
        if not (here / "test_verify_payment.py").exists():
            print("selftest: test_verify_payment.py must sit next to verify_payment.py", file=sys.stderr)
            return 2
        sys.path.insert(0, str(here))
        suite = unittest.defaultTestLoader.loadTestsFromName("test_verify_payment")
        return 0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1
    if "--list" in args:
        for row in supported_pairs():
            print("  ".join(f"{c:<12}" for c in row))
        return 0
    exact, min_conf, rpcs, pos = False, None, [], []
    it = iter(args)
    try:
        for a in it:
            if a == "--exact":
                exact = True
            elif a == "--min-conf":
                min_conf = int(next(it))
            elif a == "--rpc":
                rpcs.append(next(it))
            elif a.startswith("--"):
                raise UsageError(f"unknown option {a}")
            else:
                pos.append(a)
        if len(pos) != 5:
            raise UsageError("expected 5 positional args")
        out = verify(*pos, exact=exact, min_conf=min_conf, extra_rpcs=rpcs)
    except (UsageError, StopIteration, ValueError) as e:
        print(json.dumps({"ok": False, "error": f"usage: {e}"}, indent=2))
        print(__doc__.split("Adapters")[0], file=sys.stderr)
        return 2
    except NetworkError as e:
        print(json.dumps({"ok": False, "error": f"network: {e}", "verified": "UNKNOWN"}, indent=2))
        return 2
    except VerificationError as e:
        print(json.dumps({"ok": False, "error": str(e)}, indent=2))
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
