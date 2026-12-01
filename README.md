# KalshiBot

A data pipeline and backtester for [Kalshi](https://kalshi.com) prediction markets.

- **Data** (`src/kalshibot/data/`): Kalshi's reference tables, trade tape and candles
  backfilled to Parquet, plus a live order-book recorder.
- **Backtesting** (`src/kalshibot/backtest/`): strategies tested on point-in-time data
  at prices you could have traded, net of dated fees, then put through pre-registered
  anti-overfitting gates. Method: [docs/BACKTESTING.md](docs/BACKTESTING.md). Verdicts:
  [docs/STRATEGIES.md](docs/STRATEGIES.md).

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
