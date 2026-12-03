# KalshiBot

A data pipeline, backtester and trading terminal for [Kalshi](https://kalshi.com)
prediction markets.

- **Data** (`src/kalshibot/data/`): Kalshi's reference tables, trade tape and candles
  backfilled to Parquet, plus a live order-book recorder.
- **Backtesting** (`src/kalshibot/backtest/`): strategies tested on point-in-time data
  at prices you could have traded, net of dated fees, then put through pre-registered
  anti-overfitting gates. Method: [docs/BACKTESTING.md](docs/BACKTESTING.md). Verdicts:
  [docs/STRATEGIES.md](docs/STRATEGIES.md).
- **Terminal** (`src/kalshibot/terminal/`): a local page for watching and trading a
  paper account and your live account. See [Terminal](#terminal).

Plan: [docs/ROADMAP.md](docs/ROADMAP.md). Setup, code map and contributor rules:
[AGENTS.md](AGENTS.md). Venue facts: [docs/RESEARCH.md](docs/RESEARCH.md).

```bash
kalshibot markets --series KXHIGHNY      # live top of book for one series
kalshibot backfill reference             # series, events, markets, fees, incentive programs
kalshibot backfill trades --start YYYY-MM-DD --end YYYY-MM-DD   # trade tape by UTC day
kalshibot backtest discover FAMILY       # a family's configurations on discovery, logged
kalshibot backtest candles FAMILY        # the quotes its confirmation test needs
kalshibot backtest confirm FAMILY        # its one confirmation test (once its window ends)
kalshibot backtest report FAMILY         # Tier 2 on that confirmation, again
kalshibot terminal                       # the trading terminal, in your browser
```

Market data uses Kalshi's public endpoints and needs no account. Recording live order
books needs a read-only prod key in `.env` (see `.env.example`); `kalshibot whoami`
checks with Kalshi that the key can only read, and `record` refuses any other. Without
a key, `kalshibot record --rest --series KXBTCD` snapshots full books keylessly. Run the
recorder on an always-on machine inside tmux:

```bash
tmux new -d -s record "$PWD/.venv/bin/kalshibot record; echo exited \$?; read"
tail -f data/raw/ws/coverage.jsonl   # expect "connect", then "subscribed" events
```

## Terminal

```bash
kalshibot terminal
```

opens a page on `127.0.0.1` with live books, a chart and the tape for any market, an order
ticket, and your positions, resting orders, fills, closed trades and performance (win
rate, profit factor, drawdown, P&L by day and series). Type a series (`KXHIGHNY`), a
market ticker or search words in the command line; `HELP` lists the rest. Drag the bar
between two panels to resize them (double-click it to reset), and minimize a panel with the
`–` in its header or the book and tape with `BOOK` and `TAPE`; the layout is remembered, and
`LAYOUT` puts every panel back.

The **PAPER / LIVE** switch in the top bar picks the account everything shows and the
ticket trades. Every launch starts on PAPER:

- **PAPER**: orders fill against Kalshi's real books and tape with real fees, but
  nothing is sent to the exchange. The model and its limits are in
  [`terminal/paper.py`](src/kalshibot/terminal/paper.py). The account starts with
  $1,000 (`--paper-cash`), lives in `data/terminal/paper.sqlite`, and `RESET` starts it
  over. Resting paper orders are matched only while the terminal runs.
- **LIVE** shows your Kalshi account through the read-only key in `.env`, with orders
  off. To trade real money, start the terminal yourself with a key that can trade, named
  on the command line and never put in `.env`:

  ```bash
  KALSHIBOT_ALLOW_ORDERS=1 kalshibot terminal --trade-key-id KEY_ID --trade-key-path ~/.kalshi/prod-trade.pem
  ```

  Each live order asks you to confirm, may cost at most `--max-order` dollars (default
  100; closing a position is never blocked), and is sent once. If Kalshi doesn't answer
  clearly, the terminal says the outcome is unknown: check ORDERS before sending again.
