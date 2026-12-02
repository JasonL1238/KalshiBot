"""Accounting known answers: positions, realised P&L, round trips, statistics."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kalshibot.kalshi.models import MICROS, PRICE_SCALE
from kalshibot.terminal.portfolio import (
    Fill,
    Position,
    Settlement,
    Trip,
    performance,
    replay,
    settled,
)

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
CENT = MICROS // 100


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def fill(minute, side, cents, contracts, fee=0, ticker="A") -> Fill:
    return Fill(f"f{minute}", "o", ticker, side, cents * 100, contracts * 100, fee, True,
                at(minute))


def test_buying_selling_and_settling_yes():
    book = replay([fill(0, "bid", 40, 10, fee=7 * CENT), fill(1, "ask", 50, 4, fee=2 * CENT)],
                  [Settlement("A", PRICE_SCALE, at(9))])
    # 4 sold at +10¢, 6 paid out at +60¢; both fees
    assert book.positions["A"] == Position("A", 0, 0, 400 * CENT, 9 * CENT)
    assert book.cash == (-400 + 200 + 600 - 9) * CENT
    assert book.trips == [Trip("A", "yes", at(0), at(9), 1000, 400 * CENT, 391 * CENT, 9 * CENT,
                               settled=True)]


def test_selling_yes_you_do_not_hold_buys_no():
    opened = replay([fill(0, "ask", 30, 10)], [])
    assert opened.positions["A"] == Position("A", -1000, 700 * CENT)  # NO at 70¢
    assert opened.cash == -700 * CENT
    closed = replay([fill(0, "ask", 30, 10), fill(1, "bid", 20, 10)], [])  # NO sold at 80¢
    assert closed.positions["A"] == Position("A", 0, 0, 100 * CENT)
    assert [(t.side, t.pnl, t.settled) for t in closed.trips] == [("no", 100 * CENT, False)]


@pytest.mark.parametrize("value, pnl", [(0, 300), (PRICE_SCALE, -700), (2500, 50)])
def test_no_is_paid_the_rest_of_the_dollar(value, pnl):
    book = replay([fill(0, "ask", 30, 10)], [Settlement("A", value, at(5))])
    assert book.trips[0].pnl == pnl * CENT and book.cash == pnl * CENT


def test_a_partial_close_releases_cost_at_the_average_price():
    book = replay([fill(0, "bid", 40, 10), fill(1, "bid", 60, 10), fill(2, "ask", 55, 10)], [])
    assert book.positions["A"] == Position("A", 1000, 500 * CENT, 50 * CENT)
    assert book.trips == []  # still open


def test_a_fill_through_flat_closes_one_trip_and_opens_the_next():
    book = replay([fill(0, "bid", 40, 5), fill(1, "ask", 50, 8, fee=8 * CENT)], [])
    assert book.positions["A"] == Position("A", -300, 150 * CENT, 50 * CENT, 8 * CENT)
    assert book.trips == [Trip("A", "yes", at(0), at(1), 500, 200 * CENT, 45 * CENT, 5 * CENT,
                               settled=False)]  # 5 of the 8 contracts' fee is this trip's
    later = replay([fill(0, "bid", 40, 5), fill(1, "ask", 50, 8, fee=8 * CENT)],
                   [Settlement("A", 0, at(3))])
    assert later.trips[1] == Trip("A", "no", at(1), at(3), 300, 150 * CENT, 147 * CENT, 3 * CENT,
                                  settled=True)


def test_a_settlement_follows_the_fills_of_its_instant_and_ignores_flat_markets():
    book = replay([fill(5, "bid", 40, 1)], [Settlement("A", PRICE_SCALE, at(5)),
                                            Settlement("B", PRICE_SCALE, at(6))])
    assert book.positions["A"].count == 0 and book.cash == 60 * CENT
    assert not book.positions["B"].realized and len(book.trips) == 1


def test_a_malformed_fill_is_refused():
    with pytest.raises(ValueError):
        replay([fill(0, "yes", 40, 1)], [])
    with pytest.raises(ValueError):
        replay([fill(0, "bid", 40, 0)], [])


fills = st.lists(st.tuples(st.sampled_from(["bid", "ask"]), st.integers(1, 99),
                           st.integers(1, 50), st.integers(0, 500), st.sampled_from("AB")),
                 max_size=30)


@given(fills, st.integers(0, PRICE_SCALE))
def test_cash_and_trips_account_for_every_micro_dollar(rows, value):
    history = [Fill(f"f{i}", "o", ticker, side, cents * 100, contracts * 100, fee, True, at(i))
               for i, (side, cents, contracts, fee, ticker) in enumerate(rows)]
    book = replay(history, [])
    assert book.cash == sum(p.realized - p.fees - p.cost for p in book.positions.values())
    assert all((p.count == 0) == (p.cost == 0) and p.cost >= 0 for p in book.positions.values())
    done = replay(history, [Settlement(t, value, at(99)) for t in "AB"])
    assert all(p.count == 0 for p in done.positions.values())
    assert sum(t.pnl for t in done.trips) == done.cash  # flat: every dollar is in a trip
    assert sum(t.fees for t in done.trips) == sum(f.fee for f in history)


def test_performance_statistics():
    def trip(minute, pnl, ticker="KXA-1"):
        return Trip(ticker, "yes", at(minute - 1), at(minute), 100, 10 * CENT, pnl * CENT,
                    CENT, False)
    stats = performance([trip(1, 200), trip(2, -100), trip(3, -50, "KXB-2"), trip(4, 300)])
    assert (stats["trips"], stats["wins"], stats["losses"]) == (4, 2, 2)
    assert stats["win_rate"] == 0.5 and stats["pnl"] == 350 * CENT
    assert stats["profit_factor"] == pytest.approx(500 / 150)
    assert (stats["avg_win"], stats["avg_loss"]) == (250 * CENT, -75 * CENT)
    assert (stats["best"], stats["worst"]) == (300 * CENT, -100 * CENT)
    assert stats["drawdown"] == 150 * CENT  # 200 -> 50
    assert stats["return_on_cost"] == pytest.approx(350 / 40)
    assert stats["curve"] == [(at(0).isoformat(), 0), (at(1).isoformat(), 200 * CENT),
                              (at(2).isoformat(), 100 * CENT), (at(3).isoformat(), 50 * CENT),
                              (at(4).isoformat(), 350 * CENT)]
    assert stats["days"] == [(at(0).astimezone().date().isoformat(), 350 * CENT)]
    assert stats["series"] == [["KXA", 400 * CENT, 3], ["KXB", -50 * CENT, 1]]


def test_performance_of_nothing_is_undefined_not_zero_division():
    stats = performance([])
    assert stats["trips"] == 0 and stats["win_rate"] is None and stats["curve"] == []
    assert stats["profit_factor"] is None and stats["best"] is None


@pytest.mark.parametrize("market, value", [
    ({"status": "finalized", "result": "no", "settlement_value_dollars": "0.0000"}, 0),
    ({"status": "finalized", "result": "yes"}, PRICE_SCALE),
    ({"status": "finalized", "result": "scalar", "settlement_value_dollars": "0.3725"}, 3725),
    ({"status": "determined", "result": "yes", "settlement_value_dollars": "1.0000"}, None),
    ({"status": "finalized", "result": ""}, None),
    ({"status": "active", "result": ""}, None),
])
def test_a_market_is_settled_once_kalshi_finalizes_it(market, value):
    got = settled({"ticker": "A", "close_time": "2026-12-01T06:00:00Z",
                   "settlement_ts": "2026-12-01T12:12:05.863573Z", **market})
    assert (got and got.value) == value
    if got:
        assert got.time == datetime(2026, 12, 1, 12, 12, 5, 863573, tzinfo=UTC)
