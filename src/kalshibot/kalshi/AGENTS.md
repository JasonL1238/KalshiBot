# kalshi/: exchange API

Thin, dependency-light access to Kalshi Trade API v2, used by the data pipeline, the
backtester and the terminal. It imports nothing else from `kalshibot` but its version and
`config`.

| File | What |
|------|------|
| `auth.py` | `KalshiSigner`: signs `timestamp_ms + METHOD + path` (Ed25519 or RSA-PSS) |
| `client.py` | `KalshiClient`: sync REST (markets with an archive fallback, events, series, fee changes, trades, candles, books, incentive programs, API key scopes with `read_only`; the account's balance, positions, orders and fills; V2 `create_order`/`cancel_order`) with pagination, a thread-safe throttle, and backoff on 429/5xx/dropped connections (GET only: orders are never retried); `error_detail` reads Kalshi's error body; `public_clients` keeps parallel fetchers within the read budget |
| `models.py` | Fixed-point units (`price_units`, `size_units`, `money_units` and back with `price_text`, `size_text`; `on_tick` checks a price against a market's tick grid) and the mutable `OrderBook` (a dict + price bitmap `BookSide` per side; asks derived from the other side's bids) |
| `ws.py` | WebSocket: `connect_feed` (signed), `Connection.subscribe` (chunked), `BookFeed` (books from snapshots/deltas, `SequenceGap` on missing seq) |
| `fees.py` | `fee()`: the net fee on a fill (vectorized), given `FeeTerms` and member precision |
| `fee_history.py` | `FeeSchedule.terms(series, time)`: the fee terms in force (Kalshi's change log, else the series' current terms from the log's start, else `fee_history.json` from cited archived schedules); `plausible()`: every regime that could have applied |

## Rules for code here

- Prices and sizes are integers parsed from Kalshi's strings with `price_units` /
  `size_units`, never through float (`int(0.57 * 10000) == 5699`).
- Market data always comes from prod (`config.MARKET_DATA_URL`).
- Only `terminal/account.py` calls `create_order` and `cancel_order`
  ([terminal rules](../terminal/AGENTS.md)).

API facts (signing, units, historical cutoff, rate limits):
[docs/RESEARCH.md §1](../../../docs/RESEARCH.md).
