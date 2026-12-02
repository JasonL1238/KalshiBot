# Research notes

Venue and API facts the pipeline and backtests rely on. Kalshi changes fast (fees, rate
limits, key types and settlement sources all changed in 2026), so re-check the
[docs](https://docs.kalshi.com) and [changelog](https://docs.kalshi.com/changelog)
before relying on a detail. ✅ = verified against the API or our own data.

## 1. Kalshi API

Hosts: prod only (`config.MARKET_DATA_URL`, `kalshi.ws.WS_URL`); demo has fake markets.
Kalshi runs in AWS us-east-2 (Ohio) behind CloudFront.

### Authentication
Signing: `kalshi/auth.py` (Ed25519, the default since 2026-10-01, or RSA-PSS);
WebSocket handshakes are signed even for public channels.
- Keys carry scopes (`read`, `write`, and narrower ones), listed by `GET /api_keys`; a
  key created without scopes has full access. The recorder refuses any key that isn't
  read-only.
- A key needs a current location attestation: past `api_key_region_expiration_ts` it
  can't trade Sports, Elections or Entertainment.

### Market data (no auth) ✅
- `GET /markets`: filters `series_ticker`, `event_ticker`, `status` (the filter value is
  `open`, responses say `active`), `mve_filter` = only|exclude for KXMVE combos,
  `limit` ≤ 1000, `cursor`.
- `GET /series` returns every series (~17k) at once. `GET /events` (`limit` ≤ 200) covers
  settled events too.
- `GET /series/fee_changes?show_historical=true`: per-series fee changes, logged from
  2025-10-04, new value only. Earlier history, with sources: `kalshi/fee_history.json`.
- `GET /markets/orderbooks?tickers=…`: up to 100 books from one instant.
- `GET /markets/trades` and `/historical/trades`: `min_ts` inclusive, `max_ts` exclusive,
  whole seconds; combo prints included, no series filter. `taker_side` is deprecated for
  `taker_outcome_side`/`taker_book_side` but still served (2026-10-21), and the backfill
  reads it.
- Candlesticks (1, 60 or 1440 min; OHLC of YES bid, YES ask and trade price, volume, open
  interest): `/series/{s}/markets/{t}/candlesticks` live, `/historical/markets/{t}/…`
  once archived (the live one 404s then). The archive names fields `close`, `volume`;
  the live endpoint `close_dollars`, `volume_fp`. Only minutes with a change are
  returned; `[start_ts, end_ts]` includes a candle ending exactly at `start_ts`; an empty
  side reads 0 (bid) or 1 (ask); a closed market gets one last candle with its book
  emptied.
- `GET /incentive_programs` (paged by `next_cursor`) keeps ended programs;
  `period_reward` is in $0.0001.

### Historical data ✅
- A cutoff advances each night at 00:00 UTC; older settled markets and trades move to
  `/historical/*` (`GET /historical/cutoff`). `data/backfill.py` picks the archive per
  day. `/historical/markets` rejects `mve_filter=only`.
- **No historical order books anywhere:** book history exists only if we record it.
- **Becker dataset** ([repo](https://github.com/jon-becker/prediction-market-analysis),
  downloaded 2026-10-08 to `data/external/becker/`): 72,134,741 Kalshi trades from
  2021-06-30 to 2025-11-25 22:00:15 UTC, whose end sets the calendar's discovery seam. It
  stores integer cents (sub-cent prints truncated from 2025-10-09) and lacks 3,714
  markets (mostly hourly crypto, FX and index series), so backtests read the API tape
  and Becker is only a cross-check (`pytest -m data`): on the 15th of each month
  (2021-07 to 2025-09), 6,733 of 1,109,042 API trades (0.6%) aren't in Becker, all in
  those markets. Fetch missing sample days with
  `kalshibot backfill trades --start D --end D+1`.

### Data formats ✅
- Prices are dollar strings with up to 4 decimals (`"0.5600"`), sizes `*_fp` strings:
  fractional contracts exist. Parse both to integers (`kalshi/models.py`).
- `price_ranges` (`{start, end, step}`) give each market's tick grid; some have
  sub-penny ticks near 0 and 1.
- Books return **bids only** for YES and NO; best YES ask = 1 − best NO bid. WebSocket
  `orderbook_snapshot` omits an empty side's key; `orderbook_delta` carries
  `price_dollars`, signed `delta_fp`, `side`; snapshots carry `[price, size]` pairs in
  `yes_dollars_fp`/`no_dollars_fp`; `seq` must be contiguous per `sid`.
- A trade's `created_time` is to the microsecond and a sweep's levels share it;
  `trade_id` doesn't order an instant's prints.
- **No as-listed column gives a game's start** (`occurrence_datetime` and
  `expected_expiration_time` are post-hoc). In game-winner series it is
  `latest_expiration_time` less a league offset in whole days, or the time in the event
  ticker where present (MLB since 2026). Offsets were 14 days until each league switched
  (MLB to 3 from 2026-03-25; WNBA, NHL and NCAAMB to 2 during 2026), 730 for some 2025
  listings; tennis, e-sports and darts keep 14, table tennis 7 (listings from 2026-09,
  unchecked). Early-2026 MLB listings count from placeholder times, and moved games keep
  their listed time. Details: commit 97d3b7a.
- Combos outside the KXMVE collections (multi-city weather, award shows, pre-packed
  parlays) pass `mve_filter=exclude`; they name their legs under `custom_strike`'s
  "Associated Markets" key, and the loader drops them (`backtest.load.NON_MVE_COMBO`).
- **No market orders** since 2026-02-11, which may have made deep sweeps rarer.

### Orders and the account (docs read 2026-12-01; reads ✅ on our account, writes untried)
- Orders are V2 only: `POST /portfolio/events/orders` and
  `DELETE /portfolio/events/orders/{id}?market_ticker=…` (the ticker routes the cancel
  to the order's exchange shard). The V1 writes under `/portfolio/orders` return 410;
  `GET /portfolio/orders` still lists orders.
- One YES book: `side` is `bid` (buy YES) or `ask` (sell YES, which is buying NO at
  1 − price), `price` is always the YES price, `count` and `price` are strings.
  `time_in_force` (`good_till_canceled`, `immediate_or_cancel`, `fill_or_kill`) and
  `self_trade_prevention_type` are required. `post_only` needs GTC; `reduce_only` needs
  IOC. Fills and orders report `book_side` and `outcome_side` (`bid` ≡ `yes`).
- A 201 means accepted, not resting: read `fill_count` and `remaining_count`. A
  `post_only` cross is a 400 and a short `fill_or_kill` a 409. After a 408, a 5xx or a
  dropped connection the outcome is unknown: look the order up, never resend blindly. A
  `client_order_id` rejects a duplicate only while the first order is open.
- ✅ The account's history is archived with the market: fills before the cutoff are
  only in `/historical/fills`, archived markets 404 on `/markets/{ticker}` and are
  served by `/historical/markets` (also `?tickers=`), and `/portfolio/settlements`
  drops them with no archive. A market's own `settlement_value_dollars` and
  `settlement_ts` give the payout instead.
- ✅ Replaying our 33 fills with average-cost accounting and those payouts
  (`terminal/portfolio.py`) reproduces `realized_pnl_dollars` and `fees_paid_dollars`
  of `/historical/positions` in all 19 markets, to the micro-dollar (2026-12-01).
- Balances are per exchange shard (`GET /exchange/status` lists four); an order on a
  shard never funded is refused.

### Fees
- Mechanics: `kalshi/fees.py`; which terms applied when: `kalshi/fee_history.py`. Read
  `fee_type` and `fee_multiplier` from `GET /series`; never hard-code them.
- Taker fee = 0.07 × multiplier × P(1 − P) per contract: at multiplier 1 at most 1.75¢
  (at 50¢), to first order 0.07 × multiplier in log-odds at every price. Makers pay a
  quarter of that on `quadratic_with_maker_fees` series. Nothing is charged at
  settlement.
- ✅ Fee classes on 2026-11-30, with their share of contracts traded 2026-10-01..19
  (combos aside):

  | Class (`fee_type`, multiplier) | Series | Contracts | Taker at 50¢ | Maker at 50¢ |
  |--------------------------------|--------|-----------|--------------|--------------|
  | Standard (`quadratic`, 1) | 17,062 | 67.7% | 1.75¢ | 0 |
  | Maker fee (`quadratic_with_maker_fees`, 1) | 159 | 28.4% | 1.75¢ | 0.44¢ |
  | Maker fee, half rate: KXMLBGAME | 1 | 2.5% | 0.88¢ | 0.22¢ |
  | Half rate (`quadratic`, 0.5): other MLB series | 18 | 1.4% | 0.88¢ | 0 |
  | No fee (`quadratic`, 0): KXBTCY, KXETHY, KXGDPYEAR, 11 others | 14 | 0.02% | 0 | 0 |

  Maker-fee series are mostly big-league game winners, NFL/college football/NBA/college
  basketball spreads and totals, top soccer leagues, ATP/WTA, golf, futures, economic
  releases and GPU prices. Makers pay nothing on nearly all crypto, Challenger/ITF
  tennis, most props, team totals, NHL lines, e-sports, weather, mentions, politics and
  elections.
- Dated changes since discovery: maker fees on KXWCGAME (2026-06-05) and 30 GPU series
  (09-03); index taker discount ended 07-03; MLB multipliers halved 08-07; KXBTCY and
  KXETHY waived 02-26, KXGDPYEAR 07-28. Combo series have their own maker shares
  (`fee_history.MAKER_SHARE`).
- Rounding rules: the `kalshi/fees.py` docstring.
- **Interest:** 3.50% APY (variable) on cash and open positions for accounts averaging
  $250+ (read 2026-12-01).

### Makers and incentives (programs read 2026-11-30)
- **Liquidity Incentive Program** (to 2027-01-01): pays for two-sided resting depth,
  scored on one random snapshot a second; a snapshot counts only if both sides hold the
  target size, and bids score by size times a discount per tick below a reference
  price. On 2026-11-30 it offered $122k a day over 7,428 markets, target 1,000 contracts,
  discount 0.5; 83% of those books held the target on both sides, and 250 more
  contracts a side would have taken a median 4% of a market's reward (at most ~$7k a
  day on $1.46M of resting bids, before losses on fills).
- **What we compete with:** taker rebates (15–50% back at 2M–100M effective volume a
  month, self-clearing net makers only, from 2026-10-27 at the earliest to 2027-12-31),
  the Market Maker and Designated Liquidity Provider programs (fee cuts, 10× position
  limits, quoting rewards; SIG since 2024), and institutional L1/L2 and FIX feeds likely
  faster than our WebSocket. In our exploration fast takers reacted 54–146 ms (p10–p25)
  after BTC spot moves.

### Settlement indices
- CF Benchmarks values stream on the WebSocket at ~1 Hz (5 Hz for BTC, ETH, SOL, XRP,
  DOGE since 2026-09-03). KXBTCD settles on the 60-second average of BRTI before the hour
  (markets listed from 2025-03-18).

### Rate limits
Token buckets, read and write separate, most calls 10 tokens. Basic tier: 200 read
tokens/s (~20 req/s). 429s carry no `Retry-After`; the client backs off and the
pipeline stays under 8 req/s (`config.READ_BUDGET`).

### Operational rules
- Weekly maintenance Thursdays 3–5 AM ET: trading pauses; reconnect sockets after.
- Developer Agreement: API use for your own trading only; backoff required; no
  redistribution (root `AGENTS.md`).
- Release markets (CPI, payrolls) close at 8:25 or 8:29 ET, before the 8:30 release ✅.
- State closures (2026-11-30): sports contracts closed in Michigan, Nevada (political
  too) and Washington; every prediction market in Louisiana under a temporary order
  ([tracker](https://www.cbssports.com/prediction/news/prediction-market-legal-states/)).

## 2. Weather markets

- `KXHIGHNY` (Central Park) and other cities; each daily event has ~6 exclusive buckets.
- **Settlement source changed 2026-08-14** ✅ from the NWS climate report to The Weather
  Company, same station. Trust each market's `rules_primary`.
- ✅ Settlement values match the free
  [IEM CLI archive](https://mesonet.agron.iastate.edu/json/cli.py?station=KNYC&year=2025)
  on 99.9% of 936 days, so IEM is a usable label source.
- Climate day = midnight to midnight local standard time. Bucket math with integer
  reporting: "63° to 64°" = P(62.5 ≤ T < 64.5); "71° or above" = P(T ≥ 70.5).
- ✅ Bucket mids sum above $1 (overround ~1.025). Of 1,880 NYC events, 98 have no YES
  winner and 64 have two or more (`data/raw/kalshi/markets.parquet`, grouped by event);
  2021–22 events had different bucket structures.

| Free source | What | Use |
|-------------|------|-----|
| [NWS API](https://www.weather.gov/documentation/services-web-api) ✅ | Live forecasts | Live features |
| [Open-Meteo Previous Runs](https://open-meteo.com/en/docs/previous-runs-api) ✅ | Forecasts as issued, back to 2022 | Leak-free training features (non-commercial) |
| [IEM CLI](https://mesonet.agron.iastate.edu/nws/clitable.php) ✅ | Official daily highs/lows | Labels |
| [IEM ASOS](https://mesonet.agron.iastate.edu/request/download.phtml) | Station observations | Same-day features |
| NOAA on AWS via [Herbie](https://herbie.readthedocs.io/) | GFS/GEFS/HRRR/NBM output | Ensemble spread |

## 3. Sports and election markets (2026-12-01)

From our tape, listings and a live snapshot of 2026-12-01 ✅ unless linked
(`data/exploration/2026-12-sports-elections/`, local only); no outcome after 2025-11-25
was read. What we make of them: STRATEGIES.

On 2026-10-01..19 Sports traded 554M contracts a day, Elections 8.2M (in the weeks
before the midterms). The table has no NBA, NHL or college basketball rows only
because the tape ends as their seasons begin (their game series listed 1,345, 1,452
and 9,274 events in the year). Counts are by type (KXNFLGAME alone listed 305 of 346).

| Sports type | Contracts a day | Events a year (months) | Maker fee at 50¢ | In last 3 h |
|---|---|---|---|---|
| Challenger and ITF tennis winner | 96M | 57,763 (10) | 0 | 97% |
| NFL game winner | 66M | 346 (5) | 0.44¢ | 79% |
| College football game winner | 59M | 1,436 (5) | 0.44¢ | 77% |
| Soccer match winner | 55M | 20,934 (12) | 0.44¢ top leagues, else 0 | 91% |
| ATP and WTA match winner | 46M | 9,007 (12) | 0.44¢ | 95% |
| NFL and college football spreads | 34M | 1,511 (5) | 0.44¢ | 55% |
| MLB game winner (postseason) | 24M | 2,949 (9) | 0.22¢ | 70% |
| NFL player props | 23M | 4,136 (7) | 0 (first TD 0.44¢) | 55% |
| NFL and college football totals | 18M | 1,607 (5–7) | 0.44¢ | 62–68% |
| Soccer totals | 14M | 11,998 (12) | 0 | 94% |
| MLB totals, spreads, props (postseason) | 10M | 2,488 totals, 2,484 spreads, 15,584 props (8) | 0 | 49–68% |
| E-sports match winner | 6M | 15,637 (12) | 0 | 79% |

- 82% of Sports contracts print in a market's last 3 hours (roughly, in play). Of the
  105M a day printed earlier, winners were 52M and lines and props 40M (33M of it NFL
  and college football; 17M where makers pay nothing, 7M of it outside football).
- Where both sides trade, the median gap between opposite-side taker prints within 10 s
  is 1¢; live quoted spreads have a median of 1–3¢ by type (NCAAF spreads 3¢).
- **Elections recur only on election days.** Discovery: 1.65B contracts over 112
  settlement days, 84% in the 2024 general election. House winner contracts may now
  resolve once four of eight named media sources call the race
  ([terms](https://assets.kalshi.com/contract_terms/HOUSEPARTY.pdf)), and Kalshi says
  most 2026 races settled by 2:00 AM ET the next day
  ([recap](https://news.kalshi.com/p/2026-midterms-recap-the-mega-mega-blue-tsunami));
  margins settle on certified results, weeks later
  ([filing](https://www.cftc.gov/filings/orgrules/rules09102624600.pdf)); the 2024
  presidential contract settled at the inauguration
  ([terms](https://kalshi-public-docs.s3.amazonaws.com/contract_terms/PRES.pdf)).
- Listed in the year to 2026-10: 707 primary winners, 412 House and Congress winners,
  2,220 House and other US ladders (margin, turnout, vote share), 515 international
  events. Open on 2026-12-01: 289M contracts of open interest in the 2028 nominations,
  80M in the 2028 presidency.
- Poll-settled series: KXTRUMPAPPROVE (RCP average, daily, 424k contracts a day),
  KXVHGCB and KXTRUMPVH (VoteHub), KXAPRPOTUS (weekly).

**Outside data** (opened 2026-12-01).
[The Odds API](https://the-odds-api.com/historical-odds-data/) sells sportsbook odds
including Circa and Pinnacle (read off Pinnacle's public site, possibly delayed), with
history on paid plans ($30–$249/month): main markets from 2020-06, props from 2023-05;
no Challenger/ITF tennis or e-sports; storing and training allowed, resale not. Free:
[nflverse](https://github.com/nflverse/nflverse-data),
[hoopR](https://github.com/sportsdataverse/hoopR) (play-by-play),
[pybaseball](https://github.com/jldbc/pybaseball) (non-commercial).
