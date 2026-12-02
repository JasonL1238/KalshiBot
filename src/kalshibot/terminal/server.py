"""The terminal: one local page over the paper account and the live Kalshi account.

`Terminal` assembles what the page shows (an account's cash, positions marked at the bid,
orders, fills and statistics; a market's book, tape and candles), routes orders to the
account the request names, and runs the loop that matches resting paper orders.
`serve` puts it behind an HTTP server.

The server can place real orders when the live account is armed, so it trusts only its
own page: it listens on loopback, answers only requests addressed to that loopback host
(a DNS-rebinding page fails), requires on every `/api` call the random token the launch
URL carries in its fragment (another origin can't read it or send the header), and
forbids framing. The account an order goes to is named in the request itself, never
remembered by the server.
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import time
import webbrowser
from dataclasses import asdict
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from kalshibot.kalshi.client import error_detail
from kalshibot.kalshi.models import OrderBook, money_units, price_units, size_units
from kalshibot.terminal.account import LiveAccount, OrderRequest, OutcomeUnknown, Rejected
from kalshibot.terminal.markets import Markets, UnknownMarket
from kalshibot.terminal.paper import PaperAccount
from kalshibot.terminal.portfolio import Position, held_price, payout, performance

STATIC = Path(__file__).with_name("static")
TICK = 2.0  # seconds between matching passes over resting paper orders
STATUS_EVERY = 30.0  # seconds between checks for closed and settled markets
DEPTH = 12  # book levels a side shown
FILLS_SHOWN, TRIPS_SHOWN = 300, 200  # the latest of each the page lists
MAX_BODY = 1 << 16


def _quote(book: OrderBook | None) -> dict:
    return {"bid": book.best_yes_bid if book else None,
            "ask": book.best_yes_ask if book else None}


def _worth(position: Position, quote: dict, market: dict) -> int:
    """What selling the position now would fetch: the bid for the contract held, or
    nothing without one. Once the market has stopped trading there is no bid, so it is
    worth its result, or until that is known its last price."""
    exit_yes = quote["bid"] if position.count > 0 else quote["ask"]
    if exit_yes is None and market.get("status") not in (None, "active"):
        exit_yes = payout(market)
        if exit_yes is None and market.get("last_price_dollars"):
            exit_yes = price_units(market["last_price_dollars"])
    return 0 if exit_yes is None else held_price(position.count, exit_yes) * abs(position.count)


class Terminal:
    def __init__(self, markets: Markets, paper: PaperAccount, live: LiveAccount | None = None,
                 live_note: str = ""):
        self.markets = markets
        self.paper = paper
        self.live = live
        self.live_note = live_note  # why there is no live account, or no live trading
        self.engine_error = ""
        self._last_status = float("-inf")

    def account(self, name: str) -> PaperAccount | LiveAccount:
        if name == "paper":
            return self.paper
        if name == "live" and self.live is not None:
            return self.live
        raise Rejected(self.live_note if name == "live" else f"no account {name!r}")

    # ---- what the page shows --------------------------------------------------------

    def state(self, name: str, watch: list[str]) -> dict:
        account = self.account(name)
        cash, positions, orders = account.cash(), account.positions(), account.orders()
        fills, replayed = account.history()[0], account.replayed()
        tickers = list(dict.fromkeys(
            [*(p.ticker for p in positions), *(o.ticker for o in orders), *watch]))
        books, info = self.markets.books(tickers), self.markets.markets(tickers)

        def label(ticker: str) -> dict:
            m = info.get(ticker, {})
            return {"title": m.get("title", ""), "yes": m.get("yes_sub_title", ""),
                    "status": m.get("status", "")}

        rows = []
        for p in positions:
            quote = _quote(books.get(p.ticker))
            worth = _worth(p, quote, info.get(p.ticker, {}))
            rows.append({**asdict(p), **quote, **label(p.ticker), "value": worth,
                         "unrealized": worth - p.cost})
        value = sum(r["value"] for r in rows)
        stats = performance(replayed.trips)
        today = datetime.now().astimezone().date().isoformat()
        return {
            "account": name,
            "summary": {
                "cash": cash, "available": account.available(),
                "start_cash": self.paper.start_cash,
                "value": value, "equity": cash + value,
                "unrealized": sum(r["unrealized"] for r in rows),
                "realized": sum(p.realized - p.fees for p in replayed.positions.values()),
                "today": dict(stats["days"]).get(today, 0),
                "fees": sum(p.fees for p in replayed.positions.values()),
            },
            "positions": sorted(rows, key=lambda r: -abs(r["value"])),
            "orders": [{**asdict(o), "remaining": o.remaining, **label(o.ticker),
                        **_quote(books.get(o.ticker))}
                       for o in sorted(orders, key=lambda o: o.created, reverse=True)],
            "fills": [asdict(f) for f in fills[:-FILLS_SHOWN - 1:-1]],
            "trips": [asdict(t) for t in replayed.trips[:-TRIPS_SHOWN - 1:-1]],
            "stats": {**stats, "fills": len(fills), "taker_fills": sum(f.taker for f in fills)},
            "watch": {t: {**_quote(books.get(t)), **label(t)} for t in watch},
            "engine_error": self.engine_error,
        }

    def status(self) -> dict:
        return {"live": self.live is not None, "live_note": self.live_note,
                "live_can_trade": bool(self.live and self.live.can_trade),
                "max_order": self.live.max_order if self.live else 0}

    def market(self, ticker: str) -> dict:
        market = self.markets.market(ticker)
        book = self.markets.books([ticker]).get(ticker) or OrderBook(ticker)
        terms = self.markets.fee_terms(ticker)
        keep = ("ticker", "title", "yes_sub_title", "status", "close_time", "result",
                "rules_primary")
        return {
            "market": {**{k: market.get(k) for k in keep},
                       "volume": size_units(market.get("volume_fp") or "0"),
                       "open_interest": size_units(market.get("open_interest_fp") or "0")},
            # the fee curve's coefficients: the page only estimates with them
            "fees": {"taker": float(terms.taker), "maker": float(terms.maker)},
            "book": {"yes": book.yes.levels(DEPTH), "no": book.no.levels(DEPTH), **_quote(book)},
            "trades": [{"time": t["created_time"], "price": price_units(t["yes_price_dollars"]),
                        "count": size_units(t["count_fp"]), "taker": t.get("taker_book_side")}
                       for t in self.markets.trades(ticker)],
        }

    def candles(self, ticker: str, hours: int) -> list[list]:
        """[end time, bid, ask, last trade or None] per candle, prices in units."""
        def units(side: dict | None) -> int | None:
            return price_units(side["close_dollars"]) if side and side.get("close_dollars") \
                else None
        return [[c["end_period_ts"], units(c.get("yes_bid")), units(c.get("yes_ask")),
                 units(c.get("price"))] for c in self.markets.candles(ticker, hours)]

    def lookup(self, query: str) -> dict:
        """What a typed symbol or phrase names: a market, an event's or series' markets,
        or the series that match it as a search."""
        symbol = query.strip().upper()
        if symbol and " " not in symbol:
            for read in (self.markets.market, self.markets.event, self.markets.events):
                try:
                    found = read(symbol)
                except UnknownMarket:
                    continue
                except httpx.HTTPStatusError as e:
                    if e.response.status_code not in (400, 404):
                        raise
                    continue
                if isinstance(found, dict):
                    return {"kind": "market", "ticker": found["ticker"]}
                if found:
                    return {"kind": "events", "events": [self._event(e) for e in found]}
        return {"kind": "search", "series": self.markets.search(query)}

    @staticmethod
    def _event(event: dict) -> dict:
        def units(m: dict, key: str) -> int | None:
            return price_units(m[key]) if m.get(key) else None
        return {"title": event.get("title", ""), "sub_title": event.get("sub_title", ""),
                "markets": [{"ticker": m["ticker"], "label": m.get("yes_sub_title") or m["title"],
                             "bid": units(m, "yes_bid_dollars"),
                             "ask": units(m, "yes_ask_dollars"),
                             "last": units(m, "last_price_dollars")}
                            for m in event.get("markets") or []]}

    # ---- orders ---------------------------------------------------------------------

    def place(self, name: str, body: dict) -> dict:
        """Route an order to the account named; returns its id and the sizes filled and
        left. The paper account also needs the market, its book and its fees, read now."""
        account, request = self.account(name), OrderRequest.parse(body)
        if account is not self.paper:
            return account.place(request)
        market = self.markets.market(request.ticker, max_age=0)
        book = self.markets.books([request.ticker], max_age=0).get(request.ticker)
        if book is None:
            raise Rejected(f"Kalshi served no book for {request.ticker} just now: try again")
        order = self.paper.place(request, market=market, book=book,
                                 terms=self.markets.fee_terms(request.ticker))
        return {"order_id": order.order_id, "filled": order.filled,
                "remaining": order.remaining}

    def cancel(self, name: str, order_id: str, ticker: str) -> dict:
        self.account(name).cancel(order_id, ticker)
        return {"order_id": order_id}

    def reset_paper(self, start_cash: str) -> dict:
        try:
            cash = money_units(start_cash)
        except (TypeError, ValueError) as e:
            raise Rejected(f"starting cash: {e}") from e
        return {"archived": self.paper.reset(cash).name}

    # ---- the paper matching loop ----------------------------------------------------

    def tick(self, now: float) -> None:
        """One pass: match resting paper orders against the tape and the books, and now
        and then follow the status of every market the paper account is in. A step
        that fails is skipped this pass and named in the error raised at the end; a
        market whose book Kalshi didn't serve is matched on the tape alone."""
        resting, followed = self.paper.watched()
        failed = []

        def attempt(what: str, step) -> None:
            try:
                step()
            except Exception as e:
                failed.append(f"{what}: {error_detail(e)}")

        def match(ticker: str) -> None:
            terms = self.markets.fee_terms(ticker)
            if since := self.paper.tape_since(ticker):
                self.paper.on_tape(ticker, self.markets.trades(ticker, since), terms)
            if ticker in books:
                self.paper.on_book(books[ticker], terms)

        books: dict[str, OrderBook] = {}
        attempt("books", lambda: books.update(self.markets.books(sorted(resting), max_age=0)))
        for ticker in sorted(resting):
            attempt(ticker, lambda ticker=ticker: match(ticker))
        if followed and now - self._last_status >= STATUS_EVERY:
            markets: dict[str, dict] = {}
            attempt("statuses", lambda: markets.update(
                self.markets.markets(sorted(followed), max_age=0)))
            for ticker, market in markets.items():
                attempt(ticker, lambda market=market: self.paper.on_market(market))
            self._last_status = now
        if failed:
            raise RuntimeError("; ".join(failed))

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick(time.monotonic())
                self.engine_error = ""
            except Exception as e:  # keep matching through an outage; the page shows it
                self.engine_error = error_detail(e)
            stop.wait(TICK)


class Handler(BaseHTTPRequestHandler):
    terminal: Terminal
    token: str
    hosts: frozenset[str]

    def log_message(self, *args) -> None:  # the page polls: don't narrate it
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict | list) -> None:
        self._send(status, json.dumps(payload, default=datetime.isoformat).encode(),
                   "application/json")

    def _handle(self, method: str) -> None:
        url = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        if self.headers.get("Host") not in self.hosts:
            return self._json(HTTPStatus.FORBIDDEN, {"error": "unknown host"})
        if not url.path.startswith("/api/"):
            return self._static(url.path) if method == "GET" else self._json(
                HTTPStatus.METHOD_NOT_ALLOWED, {"error": "GET only"})
        token = self.headers.get("X-Terminal-Token", "").encode()
        if not secrets.compare_digest(token, self.token.encode()):
            return self._json(HTTPStatus.FORBIDDEN, {"error": "open the terminal from the "
                              "link `kalshibot terminal` printed"})
        try:
            body = self._body() if method == "POST" else {}
            self._json(HTTPStatus.OK, self._route(method, url.path, query, body))
        except (Rejected, UnknownMarket) as e:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except OutcomeUnknown as e:
            self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "unknown": True})
        except httpx.HTTPError as e:
            self._json(HTTPStatus.BAD_GATEWAY, {"error": f"Kalshi: {error_detail(e)}"})
        except Exception as e:  # a write that broke part-way may have taken effect
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                       {"error": error_detail(e), "unknown": method == "POST"})

    def _body(self) -> dict:
        length = self.headers.get("Content-Length") or ""
        if not (length.isdecimal() and 0 < int(length) <= MAX_BODY):
            raise Rejected("request body missing or too large")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except ValueError as e:
            raise Rejected("request body is not JSON") from e
        if not isinstance(body, dict):
            raise Rejected("request body must be a JSON object")
        return body

    def _route(self, method: str, path: str, query: dict, body: dict) -> dict | list:
        t = self.terminal

        def need(key: str) -> str:
            if not query.get(key):
                raise Rejected(f"missing {key}")
            return query[key]

        match method, path:
            case "GET", "/api/status":
                return t.status()
            case "GET", "/api/state":
                watch = [w for w in query.get("watch", "").split(",") if w][:100]
                return t.state(query.get("account", "paper"), watch)
            case "GET", "/api/market":
                return t.market(need("ticker").upper())
            case "GET", "/api/candles":
                hours = query.get("hours", "")
                return t.candles(need("ticker").upper(),
                                 min(max(int(hours), 1), 720) if hours.isdecimal() else 24)
            case "GET", "/api/lookup":
                return t.lookup(query.get("q", ""))
            case "POST", "/api/orders":
                return t.place(str(body.get("account")), body)
            case "POST", "/api/cancel":
                return t.cancel(str(body.get("account")), str(body.get("order_id")),
                                str(body.get("ticker")))
            case "POST", "/api/paper/reset":
                return t.reset_paper(body.get("start_cash"))
        raise Rejected(f"no such endpoint: {method} {path}")

    def _static(self, path: str) -> None:
        name = "index.html" if path == "/" else path.lstrip("/")
        file = STATIC / name
        if "/" in name or not file.is_file():
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._send(HTTPStatus.OK, file.read_bytes(), f"{kind}; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")


def make_server(terminal: Terminal, port: int) -> tuple[ThreadingHTTPServer, str]:
    """A server for `terminal` on loopback (`port` 0 picks a free one) and the URL that
    opens its page, session token in the fragment."""
    token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), type("Bound", (Handler,), {
        "terminal": terminal, "token": token}))
    server.daemon_threads = True
    bound = server.server_address[1]
    server.RequestHandlerClass.hosts = frozenset({f"127.0.0.1:{bound}", f"localhost:{bound}"})
    return server, f"http://127.0.0.1:{bound}/#token={token}"


def serve(terminal: Terminal, port: int, open_browser: bool, announce=print) -> None:
    """Run the terminal until interrupted."""
    server, url = make_server(terminal, port)
    stop = threading.Event()
    threading.Thread(target=terminal.run, args=(stop,), daemon=True).start()
    announce(f"KalshiBot terminal: {url}")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
