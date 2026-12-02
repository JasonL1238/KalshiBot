"""Order requests and the live account, against a mock of Kalshi's REST API. Nothing here
reaches Kalshi."""

import json
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from kalshibot.kalshi.auth import KalshiSigner
from kalshibot.kalshi.models import MICROS
from kalshibot.terminal.account import LiveAccount, OrderRequest, OutcomeUnknown, Rejected
from kalshibot.terminal.portfolio import Position, replay

# Rows shaped like Kalshi's (docs.kalshi.com OpenAPI, read 2026-12-01), fields we don't use dropped.
FILL = {"fill_id": "f1", "order_id": "o1", "ticker": "KXA-1", "book_side": "bid",
        "outcome_side": "yes", "count_fp": "10.00", "yes_price_dollars": "0.4000",
        "no_price_dollars": "0.6000", "is_taker": True, "fee_cost": "0.1700",
        "created_time": "2026-03-02T15:09:42.123456Z"}
ORDER = {"order_id": "o9", "ticker": "KXA-1", "book_side": "ask", "outcome_side": "no",
         "status": "resting", "yes_price_dollars": "0.5500", "initial_count_fp": "8.00",
         "fill_count_fp": "3.00", "remaining_count_fp": "5.00",
         "created_time": "2026-12-01T17:00:00Z"}
POSITION = {"ticker": "KXA-1", "position_fp": "-4.00", "market_exposure_dollars": "1.800000",
            "realized_pnl_dollars": "0.250000", "fees_paid_dollars": "0.070000"}
PLACED = {"order_id": "new", "fill_count": "4.00", "remaining_count": "6.00", "ts_ms": 1}
RESTING_BID = {**ORDER, "order_id": "o8", "book_side": "bid", "initial_count_fp": "4.00",
               "fill_count_fp": "0.00"}
BID = OrderRequest("KXA-1", "bid", 5600, 1000)


@pytest.fixture
def kalshi(mock_client):
    """A live account over a fake Kalshi. `seen` collects its requests; `answer` maps a
    path suffix to a response, JSON body or error, replacing the defaults."""
    seen, answer = [], {}
    defaults = {
        "/portfolio/balance": {"balance": 1000, "balance_dollars": "10.0066"},
        "/portfolio/positions": {"market_positions": [POSITION], "event_positions": []},
        "/portfolio/orders": {"orders": [ORDER], "cursor": ""},
        "/portfolio/fills": {"fills": [], "cursor": ""},
        "/historical/fills": {"fills": [FILL], "cursor": ""},
        "/markets": {"markets": []},
        "/historical/markets": {"markets": [{
            "ticker": "KXA-1", "status": "finalized", "result": "yes",
            "settlement_value_dollars": "1.0000", "settlement_ts": "2026-03-03T01:00:00Z"}]},
        "/portfolio/events/orders": httpx.Response(201, json=PLACED),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "/portfolio/" in request.url.path or request.url.path.endswith("/fills"):
            assert request.headers["KALSHI-ACCESS-KEY"] == "key"  # the account's calls sign
        seen.append(request)
        replies = {**defaults, **answer}
        for suffix in sorted(replies, key=len, reverse=True):  # the most specific path wins
            reply = replies[suffix]
            if request.url.path.endswith(suffix):
                if isinstance(reply, Exception):
                    raise reply
                if isinstance(reply, httpx.Response):
                    return reply
                only = request.url.params.get("ticker")  # Kalshi's ticker filter
                return httpx.Response(200, json={
                    k: [r for r in v if not only or r.get("ticker") == only]
                    if isinstance(v, list) else v for k, v in reply.items()})
        return httpx.Response(404, json={"error": {"code": "not_found"}})

    signer = KalshiSigner("key", ed25519.Ed25519PrivateKey.generate())

    def make(**options) -> LiveAccount:  # over a client that never retries, as the CLI's
        return LiveAccount(mock_client(handler, signer=signer, max_retries=0), **options)

    make.seen, make.answer = seen, answer
    return make


def writes(kalshi) -> list[httpx.Request]:
    return [r for r in kalshi.seen if r.method != "GET"]


def test_reads_parse_kalshis_fixed_point_strings(kalshi):
    live = kalshi()
    assert live.cash() == 10_006_600
    assert live.positions() == [Position("KXA-1", -400, 1_800_000, 250_000, 70_000)]
    resting = live.orders()[0]
    assert (resting.side, resting.price, resting.count, resting.filled, resting.remaining) == (
        "ask", 5500, 800, 300, 500)
    assert resting.created == datetime(2026, 12, 1, 17, tzinfo=UTC)


def test_history_reads_archived_fills_and_settles_from_the_market_result(kalshi):
    fills, settlements = kalshi().history()
    assert [(f.fill_id, f.side, f.price, f.count, f.fee, f.taker) for f in fills] == [
        ("f1", "bid", 4000, 1000, 170_000, True)]
    assert fills[0].time == datetime(2026, 3, 2, 15, 9, 42, 123456, tzinfo=UTC)
    # Kalshi archived the market, so its result comes from /historical/markets
    assert [(s.ticker, s.value) for s in settlements] == [("KXA-1", 10_000)]
    trip = replay(fills, settlements).trips[0]
    assert (trip.pnl, trip.settled) == (6 * MICROS - 170_000, True)


def test_reads_are_cached_and_new_fills_are_fetched_from_the_last_one(kalshi):
    now = [0.0]
    live = kalshi(clock=lambda: now[0])
    live.cash(), live.cash(), live.history(), live.history()
    paths = [r.url.path.rsplit("/v2", 1)[1] for r in kalshi.seen]
    assert paths.count("/portfolio/balance") == 1 and paths.count("/historical/fills") == 1
    now[0] = 10
    kalshi.answer["/portfolio/fills"] = {"fills": [
        {**FILL, "fill_id": "f2", "book_side": "ask", "created_time": "2026-03-02T15:09:42.9Z"}],
        "cursor": ""}
    assert [f.fill_id for f in live.history()[0]] == ["f1", "f2"]
    again = [r for r in kalshi.seen if r.url.path.endswith("/fills")][2:]
    assert [r.url.path.rsplit("/", 2)[1] for r in again] == ["portfolio"]  # archive read once
    assert again[0].url.params["min_ts"] == "1772464182"  # the last fill's second


def test_an_unarmed_account_sends_nothing(kalshi):
    live = kalshi()
    with pytest.raises(Rejected, match="Live orders are off"):
        live.place(BID)
    with pytest.raises(Rejected, match="Live orders are off"):
        live.cancel("o9", "KXA-1")
    assert not kalshi.seen


def test_an_armed_account_sends_a_signed_v2_order_once(kalshi):
    live = kalshi(can_trade=True, max_order=10 * MICROS)
    assert live.place(BID) == {"order_id": "new", "filled": 400, "remaining": 600}
    [sent] = writes(kalshi)
    assert (sent.method, sent.url.path) == ("POST", "/trade-api/v2/portfolio/events/orders")
    assert "KALSHI-ACCESS-SIGNATURE" in sent.headers
    body = json.loads(sent.content)
    assert uuid.UUID(body.pop("client_order_id"))
    assert body == {"ticker": "KXA-1", "side": "bid", "price": "0.5600", "count": "10.00",
                    "time_in_force": "good_till_canceled", "post_only": False,
                    "reduce_only": False, "self_trade_prevention_type": "taker_at_cross"}


def test_the_cost_limit_stops_an_order_before_it_is_sent_but_never_a_close(kalshi):
    live = kalshi(can_trade=True, max_order=5 * MICROS)
    with pytest.raises(Rejected, match=r"could cost \$5.60, over this terminal's \$5.00"):
        live.place(OrderRequest("KXB-2", "bid", 5600, 1000))  # 10 × 56¢
    assert not writes(kalshi)
    # the account is long 4 NO: buying 4 YES closes it and costs nothing new
    live.place(OrderRequest("KXA-1", "bid", 9900, 400))
    with pytest.raises(Rejected, match=r"could cost \$5.94"):
        live.place(OrderRequest("KXA-1", "bid", 9900, 1000))  # 6 beyond the close
    assert len(writes(kalshi)) == 1


def test_the_cost_limit_counts_resting_orders_and_reads_the_account_afresh(kalshi):
    live = kalshi(can_trade=True, max_order=1 * MICROS)
    live.positions(), live.orders()  # cached: long 4 NO, no resting bid
    kalshi.answer["/portfolio/orders"] = {"orders": [ORDER, RESTING_BID], "cursor": ""}
    with pytest.raises(Rejected, match=r"could cost \$3.96"):  # a resting bid closes the 4
        live.place(OrderRequest("KXA-1", "bid", 9900, 400))
    kalshi.answer["/portfolio/positions"] = {"market_positions": []}
    kalshi.answer["/portfolio/orders"] = {"orders": [], "cursor": ""}
    with pytest.raises(Rejected, match=r"could cost \$3.96"):  # the position has gone
        live.place(OrderRequest("KXA-1", "bid", 9900, 400))
    assert not writes(kalshi)


def test_the_cost_limit_does_not_rely_on_kalshis_ticker_filter(kalshi):
    elsewhere = {**POSITION, "ticker": "KXZ-9", "position_fp": "-500.00"}
    kalshi.answer["/portfolio/positions"] = httpx.Response(  # the filter ignored
        200, json={"market_positions": [elsewhere]})
    with pytest.raises(Rejected, match=r"could cost \$495.00"):
        kalshi(can_trade=True, max_order=1 * MICROS).place(
            OrderRequest("KXB-2", "bid", 9900, 50_000))
    assert not writes(kalshi)


def test_an_order_that_cannot_be_checked_is_not_sent(kalshi):
    kalshi.answer["/portfolio/positions"] = httpx.Response(503)
    with pytest.raises(Rejected, match="nothing was sent: couldn't check"):
        kalshi(can_trade=True, max_order=10 * MICROS).place(BID)
    assert not writes(kalshi)


@pytest.mark.parametrize("reply, error, text", [
    (httpx.Response(400, json={"error": {"code": "invalid_order", "message": "invalid order",
                                         "details": "post only cross"}}),
     Rejected, "400 invalid_order: invalid order: post only cross"),
    (httpx.Response(429, json={"error": {"code": "too_many_requests"}}), Rejected, "429"),
    (httpx.Response(403, json={"code": "permission_denied"}), Rejected, "permission_denied"),
    (httpx.Response(503, json={"error": {"code": "service_unavailable"}}),
     OutcomeUnknown, "may have processed it"),
    (httpx.Response(408, json={"error": {"code": "context_canceled"}}),
     OutcomeUnknown, "check your orders"),
    (httpx.Response(524), OutcomeUnknown, "524"),  # a gateway timeout Kalshi doesn't list
    (httpx.ReadTimeout("timed out"), OutcomeUnknown, "ReadTimeout"),
    (httpx.DecodingError("bad gzip"), OutcomeUnknown, "DecodingError"),
    (httpx.Response(201, content=b""), OutcomeUnknown, "may have processed it"),
    (httpx.Response(201, json={"order": {"order_id": "new"}}), OutcomeUnknown, "order_id"),
    (httpx.Response(201, json={**PLACED, "fill_count": 4}), OutcomeUnknown, "decimal string"),
])
def test_a_refusal_is_reported_and_an_unknown_outcome_is_never_resent(kalshi, reply, error, text):
    kalshi.answer["/portfolio/events/orders"] = reply
    live = kalshi(can_trade=True, max_order=10 * MICROS)
    live.cash()
    with pytest.raises(error, match=text):
        live.place(BID)
    assert len(writes(kalshi)) == 1  # one attempt, whatever came back
    live.cash()
    assert sum(r.url.path.endswith("/portfolio/balance") for r in kalshi.seen) == 2  # reread


def test_cancel_routes_by_ticker(kalshi):
    kalshi.answer["/portfolio/events/orders/o9"] = {"order_id": "o9", "reduced_by": "5.00"}
    kalshi(can_trade=True).cancel("o9", "KXA-1")
    [sent] = writes(kalshi)
    assert (sent.method, sent.url.path) == ("DELETE", "/trade-api/v2/portfolio/events/orders/o9")
    assert sent.url.params["market_ticker"] == "KXA-1"


def test_order_requests_parse_kalshis_strings_exactly():
    parsed = OrderRequest.parse({"ticker": " kxa-1 ", "side": "ask", "price": "0.5700",
                                 "count": "3.00", "time_in_force": "immediate_or_cancel",
                                 "reduce_only": True, "account": "paper"})
    assert parsed == OrderRequest("KXA-1", "ask", 5700, 300, "immediate_or_cancel",
                                  reduce_only=True)
    assert parsed.cost() == 43 * 3 * MICROS // 100  # buying NO at 43¢
    assert parsed.cost(position=200) == 43 * MICROS // 100  # 2 of the 3 sell YES held
    assert parsed.cost(position=500, claimed=400) == 2 * 43 * MICROS // 100


@pytest.mark.parametrize("change, why", [
    ({"side": "yes"}, "side must be bid or ask"), ({"price": "1.0000"}, "price must be"),
    ({"price": "0.0000"}, "price must be"), ({"price": 0.57}, "decimal string"),
    ({"price": "0.57001"}, "more than 4 decimals"), ({"count": "0.00"}, "count must be"),
    ({"count": "-1.00"}, "count must be"), ({"ticker": ""}, "no ticker"),
    ({"time_in_force": "day"}, "time_in_force"), ({"post_only": True,
                                                   "time_in_force": "fill_or_kill"}, "post_only"),
    ({"reduce_only": True}, "reduce_only"), ({"count": None}, "decimal string"),
    ({"post_only": "true"}, "must be true or false"), ({"reduce_only": 1}, "must be true or false"),
])
def test_malformed_order_requests_are_refused(change, why):
    body = {"ticker": "KXA-1", "side": "bid", "price": "0.5600", "count": "10.00", **change}
    with pytest.raises(Rejected, match=why):
        OrderRequest.parse(body)
    with pytest.raises(Rejected, match="malformed order"):
        OrderRequest.parse({"ticker": "KXA-1"})
