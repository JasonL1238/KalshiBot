# Roadmap

Current focus: a reliable Kalshi data pipeline and honest backtests. Whether a strategy
makes money is a result to measure, not an assumption. Automated execution (order
engine, risk, latency) waits until a family is validated; the terminal
([README](../README.md#terminal)) is for trading by hand, on paper or live.

## Next

Backtester:
- Revise `gauntlet.power` before any confirmation, and clear the other method holds
  before the families they block register ([BACKTESTING](BACKTESTING.md#registration)).
- Hold Tier 1 taker fills near the decision-time ask (a floor as well as the limit, and
  a shorter wait).
- Round-trip accounting and a path null, for families that exit before settlement.
- A recorded-stretch selection window in `calendar.py` and `run.py`, for families
  selected on recorded books.
- Queue-model maker fills from recorded books, calibrated on real fills.
- Latency as a pre-registered parameter: PnL against latency, a negative-latency canary,
  a time-shift placebo.

Terminal:
- Calibrate the paper fill model on real fills once there are some, with the queue-model
  maker fills above.
- Stream books over the WebSocket instead of polling REST, if the REST poll proves
  too coarse.

Data:
- Loaders honor the recorder's coverage log.
- External data (scores, forecasts, spot prices) keyed by when it became available.

Research:
- Re-run each picked design as `backtest discover` configurations, then pre-register,
  confirm and record verdicts ([BACKTESTING](BACKTESTING.md#pipeline)).

## You (the user)

1. Create a **read-only** prod API key (scope `read`), put it in `.env`, and start the
   recorder now (README; until the key exists, the keyless `record --rest`) on an
   always-on host, not a laptop (Kalshi runs in AWS us-east-2). Every day
   without it is forward-window book data lost, and the market-making families need
   weeks of it. Keep any key that can trade (demo) out of `.env`.
2. Add `commit_attribution = ""` to `~/.codex/config.toml` so Codex adds no co-author line.
3. Confirm that sports and election contracts are open to you in your state, and keep
   the API key's location attestation current ([RESEARCH §1](RESEARCH.md), Operational rules;
   Authentication).
4. Rule on the [designs awaiting your pick](STRATEGIES.md#designs-awaiting-your-pick):
   which sports or elections design to build first (your direction of 2026-12-01);
   whether the two elections designs take new places (changing m); and whether the
   crypto, mentions and weeklies designs are still wanted and, outside H2's, take places.
5. If you pick the sports design, decide whether to buy a sportsbook odds feed with
   history ([RESEARCH §3](RESEARCH.md), Outside data): the version priced from
   sportsbooks (H12) cannot be tested without one; the first version, anchored on
   Kalshi's own prices (H3), needs none.
