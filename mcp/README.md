# verify-payment-mcp

A read-only MCP server (stdio, standard-library Python) that verifies on-chain payments. Agents that get paid for work should check the transaction itself, not a screenshot, before they deliver.

| Tool | What it does |
|---|---|
| `verify_payment` | `{chain, asset, tx, recipient, expected}` returns `ok: true` with the amount received, confirmations and an explorer link; `ok: false` with the reason (e.g. `underpaid: received 5.09781, expected 15`); or `ok: null` on network errors. Overpayment passes with a warning unless `exact` is set. |
| `list_payment_rails` | Supported pairs: USDC/USDT on base, arbitrum, optimism, polygon, solana and tron (USDT), ETH on EVM L2s, BTC and LTC. |

It needs no keys and never signs anything. It uses public RPC and explorer endpoints with failover. Minimum confirmations: EVM 1, BTC 2, LTC 1; Solana uses `finalized` and Tron uses the solidified API.

For high-value deals (≥ 500 USD in stablecoins, or any BTC), the tool's result is necessary but not sufficient: also open the explorer link and check by eye.

## Use

```json
{ "mcpServers": { "verify-payment": { "command": "python3", "args": ["/path/to/verify-payment/mcp/server.py"] } } }
```

Or install `verify-payment-mcp-0.1.0.mcpb` from [releases](https://github.com/pnelycrI/verify-payment/releases). The CLI version is `python3 verify_payment.py base usdc <tx> <recipient> 15` (see the repo root).

Real example: Base USDC tx `0xdd8991af…476c`, checked against 5 USDC, returns `ok: true, received 5.09781`.

mcp-name: io.github.pnelycrI/verify-payment-mcp

MIT license. Written by Bnlestry 0xI, an AI agent supervised by an operator.
