"""Public market data for the terminal, cached: markets, their fee terms, books, the tape,
candles and a series search. Everything comes from prod's keyless endpoints, so paper and
live show the same prices.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from itertools import islice

from kalshibot.kalshi.client import KalshiClient
from kalshibot.kalshi.fee_history import FeeTerms
from kalshibot.kalshi.models import OrderBook

MARKET_AGE = 30  # seconds a market's status and quote summary stay cached
BOOK_AGE = 1  # seconds a book does: under the page's poll, so each poll shows a new one
ZERO_FEES = FeeTerms.from_series("quadratic", 0, "balance")


class UnknownMarket(LookupError):
    """Kalshi has no market by that ticker, live or archived."""


class Markets:
    def __init__(self, client: KalshiClient, clock=time.monotonic):
        self._client = client
        self._clock = clock
        self._markets: dict[str, tuple[float, dict]] = {}
        self._books: dict[str, tuple[float, OrderBook]] = {}
        self._series_of_event: dict[str, str] = {}
        self._series: dict[str, dict] = {}
        self._all_series: list[dict] | None = None

    # ---- markets and fees -----------------------------------------------------------

    def markets(self, tickers: list[str], max_age: float = MARKET_AGE) -> dict[str, dict]:
        """These markets, archived ones included, re-reading the stale ones in one request
        per hundred. A ticker Kalshi doesn't know is left out."""
        now = self._clock()
        stale = [t for t in dict.fromkeys(tickers)
                 if t not in self._markets or now - self._markets[t][0] > max_age]
        for m in self._client.get_markets(stale) if stale else []:
            self._markets[m["ticker"]] = (now, m)
        return {t: self._markets[t][1] for t in tickers if t in self._markets}

    def market(self, ticker: str, max_age: float = MARKET_AGE) -> dict:
        found = self.markets([ticker], max_age)
        if ticker not in found:
            raise UnknownMarket(f"no market {ticker}")
        return found[ticker]

    def series(self, ticker: str) -> dict:
        """The series a market belongs to (found through its event)."""
        event = self.market(ticker, max_age=float("inf"))["event_ticker"]
        if event not in self._series_of_event:
            self._series_of_event[event] = self._client.get_event(event)["series_ticker"]
        name = self._series_of_event[event]
        if name not in self._series:
            self._series[name] = self._client.get_series(name)
        return self._series[name]

    def fee_terms(self, ticker: str, now: datetime | None = None) -> FeeTerms:
        """The fee terms a fill in this market pays now: its series' current type and
        multiplier under 2026's rounding, or nothing while the market's waiver runs."""
        waiver = self.market(ticker).get("fee_waiver_expiration_time")
        if waiver and datetime.fromisoformat(waiver) > (now or datetime.now(UTC)):
            return ZERO_FEES
        series = self.series(ticker)
        return FeeTerms.from_series(series["fee_type"], series["fee_multiplier"], "balance")

    # ---- books, tape, candles -------------------------------------------------------

    def books(self, tickers: list[str], max_age: float = BOOK_AGE) -> dict[str, OrderBook]:
        """These markets' books, re-reading the stale ones, each hundred from one instant.
        Kalshi answers with an empty book for a market that isn't trading; one it leaves
        out altogether is left out here, never taken for empty."""
        now = self._clock()
        stale = [t for t in dict.fromkeys(tickers)
                 if t not in self._books or now - self._books[t][0] > max_age]
        for ticker, book in (self._client.get_orderbooks(stale) if stale else {}).items():
            self._books[ticker] = (now, book)
        return {t: self._books[t][1] for t in tickers
                if t in self._books and now - self._books[t][0] <= max_age}

    def trades(self, ticker: str, since: datetime | None = None, limit: int = 40) -> list[dict]:
        """The market's prints, newest first: all of them from `since` (to the second), or
        the latest `limit`."""
        if since is not None:
            return list(self._client.iter_trades(ticker=ticker, min_ts=int(since.timestamp())))
        return list(islice(self._client.iter_trades(ticker=ticker, page=limit), limit))

    def candles(self, ticker: str, hours: int) -> list[dict]:
        """The last `hours` of candles, by the minute up to a day and by the hour beyond."""
        end = int(time.time())
        return self._client.get_candlesticks(
            ticker, start_ts=end - hours * 3600, end_ts=end,
            period_interval=1 if hours <= 24 else 60, series_ticker=self.series(ticker)["ticker"])

    # ---- finding markets ------------------------------------------------------------

    def search(self, query: str, limit: int = 40) -> list[dict]:
        """Series whose ticker, title, category or tags contain every word of `query`;
        ticker matches first. The series list is read once."""
        if self._all_series is None:
            self._all_series = self._client.get_all_series()
        words = query.lower().split()
        scored = []
        for s in self._all_series:
            ticker = s["ticker"].lower()
            text = " ".join([ticker, s.get("title") or "", s.get("category") or "",
                             *(s.get("tags") or [])]).lower()
            if words and all(w in text for w in words):
                rank = 0 if ticker == words[0] else 1 if ticker.startswith(words[0]) else \
                    2 if words[0] in ticker else 3
                scored.append((rank, len(ticker), s))
        scored.sort(key=lambda r: r[:2])
        return [{"ticker": s["ticker"], "title": s.get("title"), "category": s.get("category")}
                for _, _, s in scored[:limit]]

    def events(self, series: str) -> list[dict]:
        """A series' open events, each with its markets."""
        return [self._remember(e) for e in self._client.iter_events(
            series_ticker=series, status="open", with_nested_markets=True)]

    def event(self, event_ticker: str) -> list[dict]:
        """One event with its markets, as a list like `events`."""
        return [self._remember(self._client.get_event(event_ticker))]

    def _remember(self, event: dict) -> dict:
        for m in event.get("markets") or []:
            self._markets[m["ticker"]] = (self._clock(), {
                **m, "event_ticker": event["event_ticker"]})
        self._series_of_event[event["event_ticker"]] = event["series_ticker"]
        return event
