# Backtesting

How the results in [STRATEGIES.md](STRATEGIES.md) are produced. The method was fixed
before any confirmation-window data was examined; any later change is logged in the trial
ledger like any other trial. Code: `src/kalshibot/backtest/`.

## Pipeline

1. **Data.** Read only through `backtest/load.py`: Kalshi's API trade tape (combos left
   out), markets as listed at each instant, 1-minute candles for the markets a family's
   null prices, and a lockbox refused until the ledger records its one unlock. Windows
   and rules: Research calendar, below.
2. **Intents.** A strategy turns point-in-time data into intents: buy this contract, at
   this time, this many, up to this price (`strategies.base.INTENT_COLUMNS`). Families
   run only through `backtest/run.py`, which logs every trial before returning it and
   keeps a decision only if its position must settle inside its window.
3. **Tier 1 (the verdict).** `fills.py` fills intents from the tape in whole contracts
   (Fill models, below). `settle.py` charges each fill the costliest fee regime that
   could have applied, pays settled markets their settlement value, and marks open
   positions at the window-end bid (zero until those bids are fetched). Tests are net
   of the fee rate; each trial also records PnL with per-fill cent rounding, which
   depends on order size. A family quoting at the touch (queue position is invisible in
   prints) takes its verdict from recorded books with calibrated queue models instead,
   and must pass under the most pessimistic one.
4. **Tier 2 (model uncertainty).** The same taker intents run through NautilusTrader
   (`engines/replay.py`) and vectorbt (`engines/bars.py`). `settle.py` prices their
   fills too, so the gap to Tier 1 is the fill model alone, and each engine's own PnL
   must equal `settle.py`'s on the same fills to the micro-dollar
   (`tests/backtest/test_engines.py`). `run.report` runs them after each confirmation
   verdict. Makers get a Tier 2 only from recorded books.
5. **The gauntlet** (`validation/gauntlet.py`), once per family:
   - discovery selects the configuration with the best Sharpe (all on one zero-filled
     daily calendar), so a family holds one mechanism;
   - confirmation tests it once against H0: net edge ≤ 0. Both the market-calibrated
     null (below) and the stationary bootstrap of daily returns must reject;
   - m = 12 places, one per hypothesis, at family-wise α = 0.05: each of the f forward
     families is decided alone at α/12, and Holm runs over the other 12 − f places at
     α(12 − f)/12, a place with no family run counting as p = 1 (`gauntlet.decide`);
   - in-calendar survivors are scored once more in the lockbox with the same test (Holm
     across them), its unlock logged before any result is seen.

   DSR, PBO and the effective number of trials (`validation/stats.py`) are diagnostics.
6. **Verdicts.** Validated (passes the lockbox or a forward confirmation), Promising
   (passes confirmation; lockbox or book data pending), Rejected, or Inconclusive: power
   at the family's `min_edge` below 0.8. `gauntlet.power` simulates that power on the
   family's own confirmation sample before any outcome is read, and the test's start
   marker records it. It dates each position by the last time its cluster is priced,
   which overstates power where settlements bunch more than those times; positions the
   null can't price (`dropped_from_null`) can move it either way.

## Research calendar

Windows and per-hypothesis confirmation starts: `backtest/calendar.py`. Rules:

- **Window assignment.** A trade belongs to the window of its decision time, never of
  its actual settlement.
- **Positions settle inside their window.** Nearly every market can close early, so a
  decision counts only if its market's as-listed `latest_expiration_time` is at most
  the family's maximum holding period after it; markets without one are excluded.
  Decisions in a window's first and last maximum holding period are embargoed, so
  positions carried across a seam never enter its tests.
- **No look-ahead.** Anything fitted in a window sees only data visible before its end
  (the loader's `as_of`).
- **Forward confirmation.** A family with too little confirmation window left after its
  studies (`calendar.STUDY_END`; counted in decision days before the lockbox, less the
  embargoes), or whose data exists only from recordings, is confirmed on a stretch of
  the forward window fixed at its registration and starting after it
  (`calendar.FORWARD`, `FORWARD_TESTS`): H5, whose study runs into 2026 and whose
  forward window is all on the post-2026-08-14 settlement source; H11, whose books exist
  only from the recorder's start, so it selects on a recorded stretch ending before its
  registration; and H1 (withdrawn). A forward family never opens the lockbox and is
  decided alone once its window has settled; `calendar.FORWARD` is final before Holm
  runs. A family withdrawn before its test (`calendar.WITHDRAWN`) is never confirmed; a
  forward one keeps its α/12 unspent.

## The null (`validation/null.py`)

- **Scope.** Positions held to settlement. One still open at window end counts as lost;
  a scalar settlement counts as its share of $1. Families that exit early need
  round-trip accounting and a path null first (not built).
- **Prices** (`quotes.py`). A position is priced at its decision, a maker's at its fill.
  The mid is the midpoint of the closing YES bid and ask of the last 1-minute candle
  ending by then (an empty side at its bound), searched up to 7 days back but not before
  listing. Exclusive events are de-vigged multiplicatively over every member still open;
  an event missing a member's quote, or a contract without its own, leaves the null and
  the ledger counts it. Probabilities are clipped to [0.5%, 99.5%].
- **Draws.** An exclusive event's buckets share one draw, in strike order. So does a
  strike ladder on one underlying (markets grouped by ticker less the strike; "below X"
  on [0, q), "above X" on [1 − q, 1)). Every other contract has its own draw. A cluster
  counts on the day its last position settles.
- **Widening.** The null is widened to each position's break-even variance, to same-day
  comovement of clusters and to cross-day persistence, measured on the dependence
  sample: every configuration's discovery positions decided in its last 400 days
  (`Gates.dependence_days`).
- **Maker null** (`gauntlet._null`, for a sample with Tier-1 maker fills). A resting
  bid's fills on one contract share one outcome, so each fill covaries with every
  earlier one by the larger of its null and break-even variances; cross-day
  correlations get flat weights; and the widening is raised by one delete-a-block
  jackknife SE (`null.jackknife_se`). The bound holds only for one side's fills on
  standalone contracts, so `Positions.from_frame` refuses maker fills on both sides of a
  contract or on several contracts of one draw.

## Registration

Fixed per family before its confirmation test: `min_edge`; whether it is confirmed
forward; the maximum holding period (sets the embargoes and which markets count); the
taker rule's candle leg; the window-end bids; where needed, a path null and queue models.
Its registration also compares power with positions dated by their cluster's last
priced time against settlement dating, on discovery.

Open method holds, each needing the conformance harness (synthetic worlds with known
truth that measure each test's size and power):
- `gauntlet.power` must be revised for the taker rows where it overstated power, before
  any confirmation.
- A taker family whose positions, in one configuration or pooled across them, fall on
  one draw at several decision times ("H1-shaped") needs a revised method passing the
  H1-shaped rows (a row of its own shape if it differs), and its coupling R̄ checked
  against them.
- A family of resting bids registers only after a held-out maker row harder than
  "1–5¢, ρ = 0.5, φ = 0.8" passes.
- A configuration that buys both sides needs a mixed-side world first.

The harness, its results, the engine screen and the full derivation of this method are
at commit 6707a5f (`git show 6707a5f:docs/BACKTESTING.md`): the code in
`src/kalshibot/research/validation/{conformance,synthetic}.py`, its tests in
`tests/test_validation_{conformance,synthetic}.py`. Restore them from there to clear a
hold, renaming their `kalshibot.research` imports to `kalshibot.backtest`.

## Fill models

| | Taker fill | Size | Maker fill |
|---|---|---|---|
| Tier 1 (`fills.py`) | next print by a same-side taker after decision + latency, within `max_wait` (default 5 min); it shows the ask | ≤ 10% of that print (`participation`), whole contracts | strict trade-through; one fill per sweep, (1 − haircut) × participation of what traded through the bid |
| NautilusTrader (`engines/replay.py`) | the market's last print when the order arrives, however old; a limit fills only within it | that print's size, the rest one tick worse | not replayed |
| vectorbt (`engines/bars.py`) | last print at the end of the first 1-minute bar after decision + latency, however old | the whole order | not modeled |

Tier 1 is deliberately harsher than the engines about stale prints: an order for a
market whose last print was minutes earlier fills at that stale price in both engines
and not at all in Tier 1. Among prints sharing an instant, the engines take the greatest
`trade_id` as the last (`engines.tape_order`); Tier 1 groups an instant's prints. Tier 1's
taker fill is capped by the intent's limit but has no floor, so the next print can come
well below the decision-time ask; holding it near that ask is planned
([ROADMAP](ROADMAP.md)). Of eight engines screened on 2026-10-08, every one needed a
settlement workaround and three gave silently wrong numbers without one, so `settle.py`
is the reference and each engine is reconciled against it.

## Positive control

On discovery, takers who buy longshots should win less often than the price paid while
favorites are roughly fair. `backtest/calibration.py` tabulates it through the loader,
checking the data layer (tape, results, side conventions); `pytest -m data` asserts it:
every 5¢ bin below 20¢ wins less often than its average price, the 0–5¢ bin returns
below −20% gross, and every bin from 85¢ is within ±3%. Met on the discovery tape (0–5¢:
−43.9% gross; 85¢ up: +0.25% to +0.75%).

## Pitfalls the code can't enforce

- **Executable prices.** A strategy decides on prints and books it could have seen, and
  trades at the bid or ask that existed after the decision, never the triggering print.
- **External data** is keyed by publication time, not observation time.
- **Settlement rules change** (weather sources, crypto averaging windows): read each
  market's own rules.
- **Regimes.** Volume grows about 2× a year and market structure shifts; old data is not
  today's market.
