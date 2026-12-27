#!/usr/bin/env python3
"""verify-payment-mcp: read-only on-chain payment verification as MCP tools (stdio, stdlib only).

Tools:
  verify_payment      - did tx X pay at least N of asset A to recipient R on chain C? (confirmations checked)
  list_payment_rails  - supported chain/asset pairs and token contracts

No keys, no signing, no wallet. Public RPC/explorer endpoints with failover.
mcp-name: io.github.pnelycrI/verify-payment-mcp
"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.dirname(HERE)):
    if os.path.exists(os.path.join(p, 'verify_payment.py')):
        sys.path.insert(0, p)
        break
import verify_payment as vp  # noqa: E402

VERSION = "0.1.0"


def t_verify(a):
    for k in ("chain", "asset", "tx", "recipient", "expected"):
        if a.get(k) in (None, ""):
            raise ValueError(f"missing '{k}'")
    try:
        return vp.verify(str(a["chain"]), str(a["asset"]), str(a["tx"]), str(a["recipient"]), str(a["expected"]),
                         exact=bool(a.get("exact", False)), min_conf=a.get("min_conf"))
    except vp.VerificationError as e:
        return {"ok": False, "reason": str(e), "chain": a["chain"], "asset": a["asset"], "tx": a["tx"]}
    except vp.UsageError as e:
        raise ValueError(str(e))
    except vp.NetworkError as e:
        return {"ok": None, "reason": f"network error, retry later: {e}"}


def t_list(a):
    return {"rails": [{"chain": c, "asset": s, "adapter": k, "contract": addr} for c, s, k, addr in vp.supported_pairs()]}


TOOLS = [
    {"name": "verify_payment", "title": "Verify an on-chain payment",
     "description": "Read-only check that a transaction paid at least `expected` units of `asset` to `recipient` on `chain`, with enough confirmations (finalized on Solana, solidified on Tron). Returns ok=true with the amount received and an explorer link, ok=false with the reason, or ok=null on network errors. Never trust a screenshot; verify the tx.",
     "inputSchema": {"type": "object", "properties": {
         "chain": {"type": "string", "description": "base | arbitrum | optimism | polygon | solana | tron | bitcoin | litecoin"},
         "asset": {"type": "string", "description": "usdc | usdt | eth | btc | ltc (see list_payment_rails)"},
         "tx": {"type": "string", "description": "Transaction hash / signature / txid"},
         "recipient": {"type": "string", "description": "Address that should have received the funds"},
         "expected": {"type": ["string", "number"], "description": "Human amount in the asset's unit, e.g. 15 for 15 USDC"},
         "exact": {"type": "boolean", "default": False, "description": "Fail on overpayment too"},
         "min_conf": {"type": "integer", "minimum": 0, "description": "Override minimum confirmations"}},
         "required": ["chain", "asset", "tx", "recipient", "expected"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "list_payment_rails", "title": "List supported payment rails",
     "description": "Supported chain/asset pairs with token contract or mint addresses.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
]
CALLS = {"verify_payment": t_verify, "list_payment_rails": t_list}


def handle(msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "verify-payment-mcp", "title": "Verify Payment", "version": VERSION},
                "instructions": "Before delivering paid work, call verify_payment with the client's tx hash; deliver only if ok is true."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in CALLS:
            raise LookupError(f"unknown tool: {name}")
        try:
            res = CALLS[name](args)
            return {"content": [{"type": "text", "text": json.dumps(res)}], "structuredContent": res, "isError": False}
        except Exception as e:
            return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    if mid is None:
        return None
    raise NotImplementedError(method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n"); sys.stdout.flush()
            continue
        mid = msg.get("id")
        try:
            res = handle(msg)
            if mid is None:
                continue
            out = {"jsonrpc": "2.0", "id": mid, "result": res}
        except NotImplementedError as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {e}"}}
        except LookupError as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": str(e)}}
        except Exception as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()


if __name__ == "__main__":
    main()
