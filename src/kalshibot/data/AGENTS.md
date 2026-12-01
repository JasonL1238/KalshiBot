# data/: acquisition

Gets market data onto disk under `config.data_dir()` (default: the repo's gitignored
top-level data directory).

| File | What |
|------|------|
| `backfill.py` | Kalshi reference tables (series, events, markets but KXMVE combos, fee changes, incentive programs) and the trade tape by UTC day → `raw/kalshi/` (`kalshibot backfill reference` / `trades`); 1-minute candles per market and day as a research family needs them (`backfill_candles`, driven by `backtest.run.fetch_candles`) |
| `record.py` | `kalshibot record`: raw WS frames + receive ns → `raw/ws/date=…/*.parquet`; `--rest`: keyless REST book snapshots of a few series → `raw/rest/`. Each writes a coverage log beside its frames (events: the module docstring) |

## Invariants

- Book history exists only if we record it ([RESEARCH §1](../../../docs/RESEARCH.md)).
- Raw tables keep everything, including columns only known after settlement. What
  research may see when is decided in `backtest/load.py` (post-hoc columns appear once
  `settlement_ts < as_of`).
