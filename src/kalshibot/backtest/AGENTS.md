# backtest/: which strategies have real edge

Method and pass rules: [docs/BACKTESTING.md](../../../docs/BACKTESTING.md). Hypotheses
and verdicts: [docs/STRATEGIES.md](../../../docs/STRATEGIES.md).

| File | What |
|------|------|
| `calendar.py` | Research windows (discovery / confirmation / lockbox / forward), forward (`FORWARD`) and withdrawn (`WITHDRAWN`) families, `confirmation_window` |
| `ledger.py` | Append-only trial ledger (`ledger/<family>.jsonl`, committed), trial returns, the single lockbox unlock |
| `load.py` | `Loader`: the only way backtests read market data (trade tape without combos, candles, post-hoc masking, lockbox refusal), `fee_schedule()`, `fingerprint()`, `fetched()`, and the memory-capped DuckDB `connect()` |
| `run.py` | The runner, recording everything in the ledger: `discover`, `fetch_candles`, `confirm` (one per family), `report` (Tier 2) |
| `evaluate.py` | Tier-1 evaluation of one configuration on one window, a month at a time (`CHUNK`): intents, holding rule, fills, priced positions. Records nothing: only `run.py` calls it |
| `fills.py` | Tier 1 fill rules, `reach`, the fill schema |
| `settle.py` | Tier 1 net PnL per fill and daily returns |
| `quotes.py` | The null's prices: candle mids a day at a time (`needed`, `mids`), strike ladders from tickers |
| `calibration.py` | Taker calibration by price paid: the positive control's table |
| `engines/` | Tier 2 (model uncertainty): third-party engines fill the same taker intents; shared `no_fills`, `tape_order` |
| `engines/replay.py` | NautilusTrader replays the tape |
| `engines/bars.py` | vectorbt fills at 1-minute bar closes |
| `validation/` | Anti-overfitting gates |
| `validation/null.py` | Market-calibrated null: de-vigged inputs, cluster-coherent draws, dependence widening, the Maker null's covariance and jackknife SE |
| `validation/stats.py` | PSR/DSR, effective trial count, PBO via CSCV, stationary-bootstrap p-value, Holm |
| `validation/gauntlet.py` | The pre-registered `Gates`: selection, confirmation test, power, Holm across families (`decide`) |

## Rules for code here

- Read data only through `Loader`, never `data/` Parquet directly: that bypasses the
  calendar and look-ahead masking.
- Evaluate families only through `run.py`'s public functions: they record every
  evaluation in the ledger first, run on the calendar's windows only, and allow one
  confirmation per family. In a worktree, set `KALSHIBOT_LEDGER` to the main checkout's
  `ledger/`.
