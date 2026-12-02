# terminal/: trading terminal

`kalshibot terminal` serves one local page over two accounts: **paper** (simulated fills
on Kalshi's real books, nothing sent) and **live** (the user's Kalshi account). How to
run it and arm live orders: [README](../../../README.md#terminal). It imports only
`kalshi`.

| File | What |
|------|------|
| `portfolio.py` | Accounting both accounts share: `replay` (fills + settlements → positions, cash, round trips), `settled` (a finalized market's payout), `performance` (statistics) |
| `account.py` | `OrderRequest` (a V2 limit order), `Order`, `Rejected`/`OutcomeUnknown`, and `LiveAccount`: cached reads, and orders only when armed, checked against the cost limit, sent once |
| `paper.py` | `PaperAccount`: the fill model (its docstring is the model's one home), cash holds, state in one SQLite file |
| `markets.py` | `Markets`: cached public market data (markets, fee terms, books, tape, candles, series search) |
| `server.py` | `Terminal` (what the page shows, order routing, the paper matching loop) and the loopback HTTP server; its docstring says whom the server trusts |
| `static/` | The page: `index.html`, `style.css`, `app.js` (no build step, no outside scripts) |

## Rules for code here

- **Agents never run an armed terminal** (root rule 7). Test order code only against
  mocks (`tests/terminal/`), and try the page with a scratch `DATA_DIR` so the user's
  paper account is untouched.
- A live order passes a confirm dialog in the page, and after it is sent anything but a
  definite refusal is shown as an unknown outcome, never as refused
  (`LiveAccount._send`; why: [RESEARCH §1](../../../docs/RESEARCH.md), Orders).
- Prices, sizes and money reach the page as the integers of `kalshi.models`; only
  `app.js` formats them. The one exception is `fees` in `/api/market`: float
  coefficients the page estimates with.
- Text from Kalshi reaches the DOM as text nodes only (`h()` in `app.js`).
- New endpoints go through `Handler._route`, behind `Handler._handle`'s token and `Host`
  checks.
- Change the paper fill model in `paper.py`'s docstring and tests together.
