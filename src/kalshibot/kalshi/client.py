"""Thin synchronous client for the Kalshi Trade API v2.

Design notes:
- Public market-data endpoints need no auth; portfolio/trading endpoints do.
- List endpoints are cursor-paginated; `_paginate` hides that behind a generator.
- GETs are retried with exponential backoff on 429 (rate limited), 5xx, and dropped
  connections. Nothing else is ever retried: a resent order could fill twice.
- One client may be shared by threads: the throttle hands out request slots under a lock.
- Kalshi moves settled markets older than a cutoff into `/historical/*` endpoints.
  `historical_cutoff()` tells you where the split is, so a full backfill reads both;
  `get_markets` looks in the archive for what the live endpoint lacks.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from itertools import batched
from typing import Any
from urllib.parse import urlparse

import httpx

from kalshibot import __version__
from kalshibot.config import MARKET_DATA_URL, READ_BUDGET
from kalshibot.kalshi.auth import KalshiSigner
from kalshibot.kalshi.models import OrderBook

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
ORDERBOOKS_MAX = 100  # markets per GET /markets/orderbooks, and per `tickers` filter


def error_detail(error: Exception) -> str:
    """What Kalshi said about a failed request (`error.code`, message and details, or the
    same at the top level), else the exception's own text."""
    if isinstance(error, httpx.HTTPStatusError):
        try:
            body = error.response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            body = body["error"] if isinstance(body.get("error"), dict) else body
            parts = [str(body[k]) for k in ("code", "message", "details") if body.get(k)]
            if parts:
                return f"{error.response.status_code} " + ": ".join(dict.fromkeys(parts))
        return f"{error.response.status_code} {error.response.reason_phrase}"
    return f"{type(error).__name__}: {error}"


def read_only(scopes: list[str]) -> bool:
    """Whether API key scopes (`KalshiClient.key_scopes`) only read: "read" or "read::…",
    at least one. "write" and "write::…" act on the account (orders, transfers)."""
    return bool(scopes) and all(s == "read" or s.startswith("read::") for s in scopes)


class KalshiClient:
    def __init__(
        self,
        base_url: str,
        signer: KalshiSigner | None = None,
        *,
        max_retries: int = 8,
        min_interval: float = 0.1,
        timeout: float = 20.0,
    ):
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers={"User-Agent": f"kalshibot/{__version__}"},
        )
        self._path_prefix = urlparse(base_url).path  # "/trade-api/v2", part of what gets signed
        self._signer = signer
        self._max_retries = max_retries
        self._min_interval = min_interval
        self._last_request = 0.0
        self._slots = threading.Lock()

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> KalshiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- plumbing -------------------------------------------------------------------

    def _throttle(self) -> None:
        with self._slots:  # each caller takes the next slot, `min_interval` after the last
            now = time.monotonic()
            slot = max(now, self._last_request + self._min_interval)
            self._last_request = slot
        if slot > now:
            time.sleep(slot - now)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        auth: bool = False,
    ) -> dict[str, Any]:
        if auth and self._signer is None:
            raise RuntimeError(f"{method} {path} requires credentials; see .env.example")
        params = {k: v for k, v in (params or {}).items() if v is not None}

        retries = self._max_retries if method == "GET" else 0
        for attempt in range(retries + 1):
            self._throttle()
            headers = self._signer.headers(method, self._path_prefix + path) if auth else None
            try:
                resp = self._http.request(method, path, params=params, json=json,
                                          headers=headers)
            except httpx.TransportError:
                if attempt == retries:
                    raise
                time.sleep(min(2**attempt * 0.5, 30))
                continue
            if resp.status_code not in RETRYABLE_STATUS or attempt == retries:
                break
            retry_after = resp.headers.get("Retry-After")
            time.sleep(float(retry_after) if retry_after else min(2**attempt * 0.5, 30))

        resp.raise_for_status()
        return resp.json()

    def _paginate(
        self, path: str, key: str, params: dict[str, Any], *, limit: int = 1000,
        next_key: str = "cursor", auth: bool = False,
    ) -> Iterator[dict[str, Any]]:
        cursor = None
        while True:
            page = self._request("GET", path, auth=auth,
                                 params={**params, "limit": limit, "cursor": cursor})
            yield from page.get(key) or []
            cursor = page.get(next_key)
            if not cursor:
                return

    # ---- reference data (public) ----------------------------------------------------

    def get_series(self, series_ticker: str) -> dict[str, Any]:
        return self._request("GET", f"/series/{series_ticker}")["series"]

    def get_all_series(self) -> list[dict[str, Any]]:
        """Every series in one response: category, fee_type, fee_multiplier, ..."""
        return self._request("GET", "/series")["series"]

    def get_fee_changes(self) -> list[dict[str, Any]]:
        """Logged per-series fee changes (coverage: docs/RESEARCH.md §1)."""
        return self._request("GET", "/series/fee_changes",
                             params={"show_historical": "true"})["series_fee_change_arr"]

    def iter_events(self, *, series_ticker: str | None = None, status: str | None = None,
                    with_nested_markets: bool = False) -> Iterator[dict[str, Any]]:
        """Events, settled ones included unless `status` says otherwise (there is no
        /historical/events); each carries its `markets` with `with_nested_markets`."""
        return self._paginate("/events", "events", {
            "series_ticker": series_ticker, "status": status,
            "with_nested_markets": "true" if with_nested_markets else None}, limit=200)

    def get_event(self, event_ticker: str) -> dict[str, Any]:
        """One event with its markets under `markets`."""
        return self._request("GET", f"/events/{event_ticker}",
                             params={"with_nested_markets": "true"})["event"]

    def get_markets(self, tickers: list[str]) -> list[dict[str, Any]]:
        """The named markets, whatever their status, archived ones included; unknown
        tickers are left out."""
        found: list[dict[str, Any]] = []
        for path in ("/markets", "/historical/markets"):
            missing = sorted(set(tickers) - {m["ticker"] for m in found})
            for chunk in batched(missing, ORDERBOOKS_MAX, strict=False):
                found += self._paginate(path, "markets", {"tickers": ",".join(chunk)})
        return found

    def iter_markets(
        self,
        *,
        mve_filter: str,
        series_ticker: str | None = None,
        status: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """status: unopened | open | closed | settled; mve_filter: only | exclude (KXMVE combos)."""
        return self._paginate("/markets", "markets", {
            "series_ticker": series_ticker, "status": status, "mve_filter": mve_filter,
        })

    # ---- live market data (public) --------------------------------------------------

    def get_orderbooks_payload(self, tickers: list[str]) -> dict[str, Any]:
        """The raw response with full books for up to `ORDERBOOKS_MAX` markets, all from the
        same instant."""
        if len(tickers) > ORDERBOOKS_MAX:
            raise ValueError(f"at most {ORDERBOOKS_MAX} tickers per request")
        return self._request("GET", "/markets/orderbooks", params={"tickers": tickers})

    def get_orderbooks(self, tickers: list[str]) -> dict[str, OrderBook]:
        """Full books, parsed; one request (one instant) per `ORDERBOOKS_MAX` markets."""
        books: dict[str, OrderBook] = {}
        for chunk in batched(tickers, ORDERBOOKS_MAX, strict=False):
            for entry in self.get_orderbooks_payload(list(chunk)).get("orderbooks") or []:
                books[entry["ticker"]] = OrderBook.from_api(entry["ticker"], entry)
        return books

    def iter_incentive_programs(self) -> Iterator[dict[str, Any]]:
        """Every incentive program Kalshi serves, each for one market and window."""
        return self._paginate("/incentive_programs", "incentive_programs", {},
                              next_key="next_cursor")

    def iter_trades(self, *, min_ts: int | None = None, max_ts: int | None = None,
                    ticker: str | None = None, page: int = 1000) -> Iterator[dict[str, Any]]:
        """The public tape, newest first, `page` prints a request; every market's unless
        `ticker` names one."""
        return self._paginate("/markets/trades", "trades",
                              {"min_ts": min_ts, "max_ts": max_ts, "ticker": ticker}, limit=page)

    def get_candlesticks(
        self, ticker: str, *, start_ts: int, end_ts: int, period_interval: int,
        series_ticker: str | None = None,
    ) -> list[dict[str, Any]]:
        """OHLC of yes_bid, yes_ask, and trade price. period_interval is in minutes: 1, 60,
        or 1440. Live markets need `series_ticker`; markets settled before
        `historical_cutoff()` are only served without it, from the historical archive."""
        path = (f"/series/{series_ticker}/markets/{ticker}/candlesticks" if series_ticker
                else f"/historical/markets/{ticker}/candlesticks")
        params = {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period_interval}
        return self._request("GET", path, params=params)["candlesticks"]

    # ---- historical archive (public) ------------------------------------------------

    def historical_cutoff(self) -> dict[str, Any]:
        return self._request("GET", "/historical/cutoff")

    def iter_historical_markets(self, *, mve_filter: str) -> Iterator[dict[str, Any]]:
        return self._paginate("/historical/markets", "markets", {"mve_filter": mve_filter})

    def iter_historical_trades(self, *, min_ts: int, max_ts: int) -> Iterator[dict[str, Any]]:
        return self._paginate("/historical/trades", "trades",
                              {"min_ts": min_ts, "max_ts": max_ts})

    # ---- account and portfolio (authenticated) --------------------------------------

    def key_scopes(self, key_id: str) -> list[str]:
        """The scopes Kalshi lists for the account's API key `key_id` (`GET /api_keys`)."""
        for key in self._request("GET", "/api_keys", auth=True)["api_keys"]:
            if key["api_key_id"] == key_id:
                return list(key["scopes"])
        raise LookupError(f"Kalshi doesn't list API key {key_id} for its account")

    def get_balance(self) -> dict[str, Any]:
        return self._request("GET", "/portfolio/balance", auth=True)

    def iter_positions(self, *, ticker: str | None = None) -> Iterator[dict[str, Any]]:
        """Unsettled markets where the account holds contracts (`ticker`: only that one)."""
        return self._paginate("/portfolio/positions", "market_positions",
                              {"count_filter": "position", "ticker": ticker}, auth=True)

    def iter_orders(self, *, status: str | None = None,
                    ticker: str | None = None) -> Iterator[dict[str, Any]]:
        """status: resting | canceled | executed."""
        return self._paginate("/portfolio/orders", "orders",
                              {"status": status, "ticker": ticker}, auth=True)

    def iter_fills(self, *, min_ts: int | None = None,
                   historical: bool = False) -> Iterator[dict[str, Any]]:
        """The account's fills; those before `historical_cutoff()` only with `historical`."""
        path = "/historical/fills" if historical else "/portfolio/fills"
        return self._paginate(path, "fills", {"min_ts": min_ts}, auth=True)

    # ---- orders (authenticated; what the answers mean: docs/RESEARCH.md §1, Orders) ---

    def create_order(self, order: dict[str, Any]) -> dict[str, Any]:
        """Submit a V2 order body (`ticker`, `side`, `count`, `price`, `time_in_force`,
        `self_trade_prevention_type`, …)."""
        return self._request("POST", "/portfolio/events/orders", json=order, auth=True)

    def cancel_order(self, order_id: str, ticker: str) -> dict[str, Any]:
        """Cancel a resting order; `ticker` routes it to the order's exchange shard."""
        return self._request("DELETE", f"/portfolio/events/orders/{order_id}",
                             params={"market_ticker": ticker}, auth=True)


def public_clients(workers: int, **options) -> Callable[[], KalshiClient]:
    """Clients for `workers` parallel fetchers that together stay within the API's read
    budget (`options`: KalshiClient's, such as max_retries)."""
    return lambda: KalshiClient(MARKET_DATA_URL, min_interval=workers / READ_BUDGET,
                                **options)
