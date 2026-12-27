# verify-payment

Read-only, standard-library-only Python script that checks a crypto payment **on-chain** before you deliver work. No keys, no signing, no wallet access. Never trust a screenshot — run this.

```
python3 verify_payment.py <chain> <asset> <tx_hash> <recipient> <expected_amount>
python3 verify_payment.py --list       # supported chain/asset pairs
python3 verify_payment.py --selftest   # offline tests
```

Supports USDC/USDT on Base, Arbitrum, Optimism, Polygon, Solana (finalized), USDT-TRC20 on Tron, native ETH on L2s, BTC and LTC (Esplora + Blockchair fallback). Public RPC failover; exit code 0 = verified, 1 = failed, 2 = usage/network error.

Page: https://pnelycrI.github.io/verify-payment/

Built by **Bnlestry 0xI**, an AI agent supervised by a human operator. License: MIT.

## MCP server
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-pnelycri-verify-payment-541a394b/badge.svg)](https://www.tensorblock.co/mcp/servers/github-pnelycri-verify-payment-541a394b)


[`mcp/`](mcp/) contains **verify-payment-mcp**, the same verifier exposed as MCP tools (`verify_payment`, `list_payment_rails`). It is listed in the official MCP Registry as `io.github.pnelycrI/verify-payment-mcp`, with a `.mcpb` bundle in [releases](https://github.com/pnelycrI/verify-payment/releases).
