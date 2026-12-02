"""The terminal over HTTP: who may call it, what it shows, where orders go. Market data
comes from a mock of Kalshi's public API; the live account, where there is one, from a mock
of its portfolio API."""

import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from kalshibot.kalshi.auth import KalshiSigner
from kalshibot.kalshi.models import MICROS
from kalshibot.terminal.account import LiveAccount
from kalshibot.terminal.markets import Markets
from kalshibot.terminal.paper import PaperAccount
from kalshibot.terminal.server import Terminal, make_server

CENT = MICROS // 100
MARKET = {"ticker": "KXA-1-T5", "event_ticker": "KXA-1", "status": "active", "result": "",
          "title": "Will it?", "yes_sub_title": "5 or more", "close_time": "2026-12-03T06:00:00Z",
          "price_ranges": [{"start": "0.0000", "end": "1.0000", "step": "0.0100"}],
          "yes_bid_dollars": "0.4700", "yes_ask_dollars": "0.4900", "last_price_dollars": "0.4800",
          "volume_fp": "1532.57", "open_interest_fp": "1453.17"}
BOOK = {"ticker": "KXA-1-T5", "orderbook_fp": {
    "yes_dollars": [["0.4600", "20.00"], ["0.4700", "8.00"]],
    "no_dollars": [["0.5000", "30.00"], ["0.5100", "6.00"]]}}  # asks: 49¢ × 6, 50¢ × 30


@pytest.fixture
def world(mock_client, tmp_path):
    """A terminal over a fake Kalshi. `world.kalshi` holds the public API's state; change it
    to move the market."""
    state = {"market": dict(MARKET), "book": BOOK, "trades": [], "orders": []}

    def public(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path.rsplit("/v2", 1)[1], request.url.params
        assert "KALSHI-ACCESS-KEY" not in request.headers
        if path == "/markets/KXA-1-T5":
            return httpx.Response(200, json={"market": state["market"]})
        if path == "/markets" and params.get("tickers"):
            return httpx.Response(200, json={"markets": [
                state["market"]] if "KXA-1-T5" in params["tickers"] else []})
        if path == "/historical/markets":
            return httpx.Response(200, json={"markets": []})
        if path == "/markets/orderbooks":
            return httpx.Response(200, json={"orderbooks": [
                state["book"] if t == "KXA-1-T5" else
                {"ticker": t, "orderbook_fp": {"yes_dollars": [], "no_dollars": []}}
                for t in params.get_list("tickers")]})
        if path == "/markets/trades":
            return httpx.Response(200, json={"trades": state["trades"], "cursor": ""})
        event = {"event_ticker": "KXA-1", "series_ticker": "KXA", "title": "It",
                 "sub_title": "today", "markets": [state["market"]]}
        if path == "/events/KXA-1":
            return httpx.Response(200, json={"event": event})
        if path == "/events" and params.get("series_ticker") == "KXA":
            return httpx.Response(200, json={"cursor": "", "events": [event]})
        if path == "/events":
            return httpx.Response(200, json={"cursor": "", "events": []})
        if path == "/series/KXA":
            return httpx.Response(200, json={"series": {
                "ticker": "KXA", "fee_type": "quadratic", "fee_multiplier": 1}})
        if path == "/series":
            return httpx.Response(200, json={"series": [
                {"ticker": "KXA", "title": "Will it happen", "category": "Weather",
                 "tags": ["rain"]},
                {"ticker": "KXBTCD", "title": "Bitcoin price", "category": "Crypto",
                 "tags": None}]})
        if path == "/series/KXA/markets/KXA-1-T5/candlesticks":
            return httpx.Response(200, json={"candlesticks": [{
                "end_period_ts": 1796164380, "volume_fp": "3.00",
                "yes_bid": {"close_dollars": "0.4700"}, "yes_ask": {"close_dollars": "0.4900"},
                "price": {"previous_dollars": "0.4800"}}]})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})

    def account(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/v2", 1)[1]
        if request.method == "POST":
            state["orders"].append(request)
            return state.get("reply") or httpx.Response(201, json={
                "order_id": "live-1", "fill_count": "0.00", "remaining_count": "2.00", "ts_ms": 1})
        body = {"/portfolio/balance": {"balance_dollars": "25.0000"},
                "/portfolio/positions": {"market_positions": state.get("held", [])},
                "/portfolio/orders": {"orders": []}}.get(path, {"fills": [], "markets": []})
        return httpx.Response(200, json=body)

    signer = KalshiSigner("key", ed25519.Ed25519PrivateKey.generate())

    def make(live: str | None = None):
        """A terminal with no live account, a read-only one ("read") or an armed one."""
        return Terminal(
            Markets(mock_client(public)), PaperAccount(tmp_path / "paper.sqlite", 100 * MICROS),
            LiveAccount(mock_client(account, signer=signer, max_retries=0),
                        can_trade=live == "armed", max_order=5 * MICROS) if live else None,
            "" if live == "armed" else "Live orders are off." if live else "No live account.")

    make.kalshi = state
    return make


@pytest.fixture
def served(world):
    """Serve a terminal on a free loopback port; yields a function making signed-in calls."""
    servers = []

    def start(live: str | None = None):
        terminal = world(live)
        server, url = make_server(terminal, 0)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        base, token = url.split("/#token=")
        http = httpx.Client(base_url=base, headers={"X-Terminal-Token": token}, trust_env=False)

        def call(method: str, path: str, **kwargs) -> httpx.Response:
            return http.request(method, path, **kwargs)
        call.terminal, call.base, call.token = terminal, base, token
        return call

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


ORDER = {"account": "paper", "ticker": "KXA-1-T5", "side": "bid", "price": "0.5000",
         "count": "10.00"}


# ---- who may call ---------------------------------------------------------------------

def test_the_api_needs_the_launch_token_and_the_loopback_host(served):
    call = served()
    bare = httpx.Client(base_url=call.base, trust_env=False)
    assert bare.get("/api/status").status_code == 403
    assert bare.get("/api/status", headers={"X-Terminal-Token": "guess"}).status_code == 403
    assert bare.post("/api/orders", json=ORDER).status_code == 403
    assert bare.get("/api/status", headers={"X-Terminal-Token": "clé".encode()}).status_code == 403
    assert bare.get("/api/status", params={"token": call.token}).status_code == 403
    rebound = call("GET", "/api/status", headers={"Host": "evil.example:80"})
    assert rebound.status_code == 403 and rebound.json() == {"error": "unknown host"}
    assert bare.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert call("GET", "/api/status").json() == {
        "live": False, "live_note": "No live account.", "live_can_trade": False, "max_order": 0}
    assert not call.terminal.paper.history()[0]


def test_the_page_is_served_locked_down_and_nothing_else_is(served):
    call = served()
    page = call("GET", "/")
    assert page.status_code == 200 and "KalshiBot Terminal" in page.text
    assert call.token not in page.text  # the token travels only in the launch URL's fragment
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert "default-src 'self'" in page.headers["Content-Security-Policy"]
    assert page.headers["Cache-Control"] == "no-store"
    assert call("GET", "/app.js").headers["Content-Type"].startswith("text/javascript")
    assert call("GET", "/style.css").status_code == 200
    for path in ("/../server.py", "/static/app.js", "/nope.js", "/%2e%2e/paper.py"):
        assert call("GET", path).status_code == 404
    assert call("POST", "/", json={}).status_code == 405
    assert call("POST", "/api/nope", json={"a": 1}).status_code == 400
    assert call("POST", "/api/orders", content=b"not json").status_code == 400
    assert call("GET", "/api/market").json() == {"error": "missing ticker"}
    assert call("GET", "/api/market", params={"ticker": "NOPE"}).json() == {
        "error": "no market NOPE"}
    odd = call("GET", "/api/candles", params={"ticker": "KXA-1-T5", "hours": "²"})
    assert odd.status_code == 200


# ---- paper ----------------------------------------------------------------------------

def test_a_paper_order_fills_on_the_book_and_shows_marked_at_the_bid(served):
    call = served()
    placed = call("POST", "/api/orders", json=ORDER)
    assert placed.status_code == 200
    assert placed.json() | {"order_id": ""} == {
        "order_id": "", "filled": 1000, "remaining": 0}  # 6 @ 49¢, 4 @ 50¢
    state = call("GET", "/api/state", params={"account": "paper", "watch": "KXA-1-T5"}).json()
    [position] = state["positions"]
    fees = sum(f["fee"] for f in state["fills"])
    assert (position["count"], position["cost"], position["bid"], position["ask"]) == (
        1000, 494 * CENT, 4700, 4900)
    assert (position["value"], position["unrealized"]) == (470 * CENT, -24 * CENT)
    assert (position["title"], position["yes"], position["status"]) == (
        "Will it?", "5 or more", "active")
    assert state["summary"] == {
        "cash": 100 * MICROS - 494 * CENT - fees, "available": 100 * MICROS - 494 * CENT - fees,
        "start_cash": 100 * MICROS, "value": 470 * CENT,
        "equity": 100 * MICROS - 24 * CENT - fees, "unrealized": -24 * CENT, "realized": -fees,
        "today": 0, "fees": fees}
    assert state["watch"]["KXA-1-T5"]["bid"] == 4700
    assert [f["price"] for f in state["fills"]] == [5000, 4900]  # newest first


def test_a_resting_paper_order_is_matched_by_the_loop_and_settled_by_status(served, world):
    call = served()
    resting = call("POST", "/api/orders", json={**ORDER, "price": "0.4700"}).json()
    assert (resting["filled"], resting["remaining"]) == (0, 1000)
    soon = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()
    world.kalshi["trades"] = [{  # 8 were ahead at 47¢; a taker sells 12 there, then 3 at 46¢
        "ticker": "KXA-1-T5", "trade_id": "a", "taker_book_side": "ask", "count_fp": "12.00",
        "yes_price_dollars": "0.4700", "created_time": soon}, {
        "ticker": "KXA-1-T5", "trade_id": "b", "taker_book_side": "ask", "count_fp": "3.00",
        "yes_price_dollars": "0.4600", "created_time": soon}]
    call.terminal.tick(0.0)
    state = call("GET", "/api/state", params={"account": "paper"}).json()
    assert state["orders"][0]["remaining"] == 300 and state["positions"][0]["count"] == 700
    call.terminal.tick(1.0)  # the same prints again: nothing more
    assert call.terminal.paper.orders()[0].remaining == 300
    world.kalshi["market"] |= {"status": "finalized", "result": "yes",
                               "settlement_value_dollars": "1.0000", "settlement_ts": soon}
    call.terminal.tick(100.0)
    state = call("GET", "/api/state", params={"account": "paper"}).json()
    assert not state["orders"] and not state["positions"]
    assert state["trips"][0] | {"opened": 0, "closed": 0} == {
        "ticker": "KXA-1-T5", "side": "yes", "opened": 0, "closed": 0, "count": 700,
        "cost": 329 * CENT, "pnl": 371 * CENT, "fees": 0, "settled": True}
    assert state["stats"]["wins"] == 1 and state["summary"]["realized"] == 371 * CENT
    assert call.terminal.engine_error == ""


def test_cancel_and_reset(served):
    call = served()
    order_id = call("POST", "/api/orders", json={**ORDER, "price": "0.4000"}).json()["order_id"]
    body = {"account": "paper", "order_id": order_id, "ticker": "KXA-1-T5"}
    assert call("POST", "/api/cancel", json=body).json() == {"order_id": order_id}
    assert call("POST", "/api/cancel", json=body).status_code == 400
    assert call("POST", "/api/paper/reset", json={"start_cash": "abc"}).status_code == 400
    done = call("POST", "/api/paper/reset", json={"start_cash": "250.50"})
    assert done.json()["archived"].startswith("paper-")
    summary = call("GET", "/api/state", params={"account": "paper"}).json()["summary"]
    assert summary["cash"] == 250_500_000 and summary["start_cash"] == 250_500_000


def test_a_refused_paper_order_says_why(served):
    call = served()
    refused = call("POST", "/api/orders", json={**ORDER, "count": "100000.00"})
    assert refused.status_code == 400 and "insufficient_balance" in refused.json()["error"]
    assert call("POST", "/api/orders", json={**ORDER, "ticker": "NOPE"}).status_code == 400
    assert call("POST", "/api/orders", json={**ORDER, "account": "margin"}).status_code == 400


# ---- live -----------------------------------------------------------------------------

def test_orders_go_only_to_the_account_the_request_names(served, world):
    call = served("armed")
    assert call("POST", "/api/orders", json={**ORDER, "count": "2.00"}).json()["filled"] == 200
    assert not world.kalshi["orders"]  # a paper order never reaches the exchange
    sent = call("POST", "/api/orders", json={**ORDER, "account": "live", "count": "2.00"})
    assert sent.json() == {"order_id": "live-1", "filled": 0, "remaining": 200}
    assert len(world.kalshi["orders"]) == 1 and not call.terminal.paper.orders()
    over = call("POST", "/api/orders", json={**ORDER, "account": "live", "count": "11.00"})
    assert over.status_code == 400 and "limit per order" in over.json()["error"]
    assert call("POST", "/api/orders", json={"ticker": "KXA-1-T5", "side": "bid",
                                             "price": "0.5000", "count": "1.00"}).status_code == 400
    assert len(world.kalshi["orders"]) == 1  # an order that names no account goes nowhere


def test_a_live_order_with_no_clear_answer_is_reported_as_unknown(served, world):
    call = served("armed")
    live = {**ORDER, "account": "live", "count": "2.00"}
    world.kalshi["reply"] = httpx.Response(504)
    lost = call("POST", "/api/orders", json=live)
    assert lost.status_code == 502 and lost.json()["unknown"] is True
    assert "check your orders" in lost.json()["error"]
    world.kalshi["reply"] = httpx.Response(201, json={"unexpected": "shape"})
    assert call("POST", "/api/orders", json=live).json()["unknown"] is True
    world.kalshi["reply"] = httpx.Response(400, json={"error": {"code": "invalid_price"}})
    refused = call("POST", "/api/orders", json=live)
    assert refused.status_code == 400 and "unknown" not in refused.json()
    assert len(world.kalshi["orders"]) == 3  # each sent once


def test_positions_are_worth_the_bid_for_the_contract_held(served, world):
    world.kalshi["held"] = [{
        "ticker": "KXA-1-T5", "position_fp": "-10.00", "market_exposure_dollars": "5.200000",
        "realized_pnl_dollars": "0.000000", "fees_paid_dollars": "0.000000"}]
    call = served("read")

    def position():
        call.terminal.live._cached.clear()
        call.terminal.markets._markets.clear()
        call.terminal.markets._books.clear()
        return call("GET", "/api/state", params={"account": "live"}).json()["positions"][0]
    assert position()["value"] == 10 * 51 * CENT  # NO sells at 1 − the 49¢ YES ask
    world.kalshi["book"] = {"ticker": "KXA-1-T5", "orderbook_fp": {
        "yes_dollars": [["0.4700", "8.00"]], "no_dollars": []}}
    assert position()["value"] == 0  # nobody bids for NO
    world.kalshi["market"] |= {"status": "closed"}  # stopped: its last price, then its result
    assert position()["value"] == 10 * 52 * CENT
    world.kalshi["market"] |= {"status": "determined", "result": "no"}
    assert (position()["value"], position()["unrealized"]) == (1000 * CENT, 480 * CENT)


def test_one_failing_step_does_not_stall_the_rest_of_the_loop(served, world):
    call = served()
    call("POST", "/api/orders", json={**ORDER, "price": "0.4000"})  # rests
    call("POST", "/api/orders", json={**ORDER, "price": "0.4900", "count": "3.00"})  # a position
    call.terminal.markets.fee_terms = lambda ticker: 1 / 0
    world.kalshi["market"] |= {"status": "finalized", "result": "no",
                               "settlement_value_dollars": "0.0000"}
    with pytest.raises(RuntimeError, match="KXA-1-T5: ZeroDivisionError"):
        call.terminal.tick(0.0)
    assert not call.terminal.paper.orders() and not call.terminal.paper.positions()  # still settled


def test_a_book_kalshi_does_not_serve_is_never_taken_for_an_empty_one(served, world):
    call = served()
    # takes the 6 offered at 49¢ and rests 2
    call("POST", "/api/orders", json={**ORDER, "price": "0.4900", "count": "8.00"})
    call.terminal.markets._client.get_orderbooks = lambda tickers: {}
    call.terminal.tick(0.0)  # nothing matched on a missing book, and the 6 taken stay taken
    assert call.terminal.paper.orders()[0].remaining == 200
    refused = call("POST", "/api/orders", json=ORDER)
    assert refused.status_code == 400 and "no book" in refused.json()["error"]


@pytest.mark.parametrize("live, note", [
    (None, "No live account."), ("read", "Live orders are off")])
def test_without_a_trading_key_no_live_order_is_sent(served, world, live, note):
    call = served(live)
    refused = call("POST", "/api/orders", json={**ORDER, "account": "live"})
    assert refused.status_code == 400 and note in refused.json()["error"]
    assert not world.kalshi["orders"]
    if live:
        state = call("GET", "/api/state", params={"account": "live"}).json()
        assert state["summary"]["cash"] == 25 * MICROS
        assert call("GET", "/api/status").json()["live_can_trade"] is False


# ---- markets --------------------------------------------------------------------------

def test_market_view_and_lookup(served):
    call = served()
    view = call("GET", "/api/market", params={"ticker": "kxa-1-t5"}).json()
    assert view["book"] == {"yes": [[4700, 800], [4600, 2000]], "no": [[5100, 600], [5000, 3000]],
                            "bid": 4700, "ask": 4900}
    assert view["fees"] == {"taker": 0.07, "maker": 0.0}
    assert (view["market"]["title"], view["market"]["volume"]) == ("Will it?", 153257)
    assert call("GET", "/api/candles", params={"ticker": "KXA-1-T5", "hours": "6"}).json() == [
        [1796164380, 4700, 4900, None]]

    def lookup(q):
        return call("GET", "/api/lookup", params={"q": q}).json()
    assert lookup("kxa-1-t5") == {"kind": "market", "ticker": "KXA-1-T5"}
    for symbol in ("KXA-1", "kxa"):
        [event] = lookup(symbol)["events"]
        assert event["markets"] == [{"ticker": "KXA-1-T5", "label": "5 or more",
                                     "bid": 4700, "ask": 4900, "last": 4800}]
    assert lookup("bitcoin")["series"] == [
        {"ticker": "KXBTCD", "title": "Bitcoin price", "category": "Crypto"}]
    assert [s["ticker"] for s in lookup("kx")["series"]] == ["KXA", "KXBTCD"]
    assert lookup("rain weather")["series"][0]["ticker"] == "KXA"
    assert lookup("nothing here") == {"kind": "search", "series": []}
