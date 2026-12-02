"""The paper account's fill model, money rules and persistence, on hand-built books."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kalshibot.kalshi.fee_history import FeeTerms
from kalshibot.kalshi.models import MICROS, OrderBook
from kalshibot.terminal.account import OrderRequest, Rejected
from kalshibot.terminal.paper import PaperAccount

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
CENT = MICROS // 100
FREE = FeeTerms.from_series("quadratic", "0", "balance")
TAKER = FeeTerms.from_series("quadratic", "1", "balance")
MAKER = FeeTerms.from_series("quadratic_with_maker_fees", "1", "balance")
MARKET = {"ticker": "T", "status": "active",
          "price_ranges": [{"start": "0.0000", "end": "1.0000", "step": "0.0100"}]}


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def book(bids=(), asks=()) -> OrderBook:
    """A book from YES bids and YES asks in (cents, contracts); an ask is a NO bid."""
    return OrderBook("T", [(c * 100, n * 100) for c, n in bids],
                     [(10_000 - c * 100, n * 100) for c, n in asks])


def order(side, cents, contracts, **more) -> OrderRequest:
    return OrderRequest("T", side, cents * 100, contracts * 100, **more)


def tape(seconds, taker, cents, contracts, trade_id=None, **more) -> dict:
    return {"ticker": "T", "trade_id": trade_id or f"t{seconds}", "taker_book_side": taker,
            "yes_price_dollars": f"0.{cents:02d}00", "count_fp": f"{contracts}.00",
            "created_time": at(seconds).isoformat(), **more}


@pytest.fixture
def paper(tmp_path):
    account = PaperAccount(tmp_path / "paper.sqlite", 100 * MICROS)
    yield account
    account.close()


def place(paper, request, on=None, terms=FREE, now=T0, market=MARKET):
    return paper.place(request, market=market, book=on or book(), terms=terms, now=now)


def fills(paper):
    return [(f.side, f.price // 100, f.count // 100, f.taker) for f in paper.history()[0]]


# ---- taking ---------------------------------------------------------------------------

def test_taking_walks_the_book_and_pays_the_fee(paper):
    shown = book(bids=[(39, 50)], asks=[(41, 5), (42, 10), (45, 100)])
    done = place(paper, order("bid", 42, 8), shown, TAKER)
    assert (done.status, done.filled, done.remaining) == ("executed", 800, 0)
    assert fills(paper) == [("bid", 41, 5, True), ("bid", 42, 3, True)]
    # fees: 0.07 × 5 × .41 × .59 = $0.084665 and 0.07 × 3 × .42 × .58 = $0.051156, each
    # rounded so the balance moves in whole $0.0001
    assert [f.fee for f in paper.history()[0]] == [84_700, 51_200]
    assert paper.cash() == 100 * MICROS - 205 * CENT - 126 * CENT - 135_900
    assert paper.positions()[0].count == 800


def test_a_sell_walks_the_bids_highest_first(paper):
    place(paper, order("bid", 50, 10), book(asks=[(50, 10)]))
    place(paper, order("ask", 44, 10, time_in_force="immediate_or_cancel"),
          book(bids=[(45, 4), (44, 3), (43, 9)]))
    assert fills(paper)[1:] == [("ask", 45, 4, True), ("ask", 44, 3, True)]
    assert paper.positions()[0].count == 300 and not paper.orders()


def test_displayed_size_is_spent_once_until_the_level_shows_less(paper):
    shown = book(asks=[(42, 10)])
    first = place(paper, order("bid", 42, 15), shown)
    assert (first.filled, first.status) == (1000, "resting")
    paper.on_book(shown, FREE, at(2))  # the same 10 are still displayed: already taken
    assert place(paper, order("bid", 42, 5, time_in_force="immediate_or_cancel"), shown,
                 now=at(3)).filled == 0
    paper.on_book(book(asks=[(42, 4)]), FREE, at(4))  # the level lost 6: still nothing new
    assert paper.orders()[0].filled == 1000
    paper.on_book(book(asks=[(42, 7)]), FREE, at(5))  # 3 more than its low: new liquidity
    assert paper.orders()[0].filled == 1300
    assert fills(paper)[-1] == ("bid", 42, 3, False)  # at the resting limit, as a maker


def test_fractional_displayed_size_fills_whole_contracts(paper):
    partial = OrderBook("T", [], [(5800, 250)])  # 2.5 contracts offered at 42¢
    assert place(paper, order("bid", 42, 5), partial).filled == 200


@pytest.mark.parametrize("tif, filled, status", [
    ("immediate_or_cancel", 1000, "canceled"), ("good_till_canceled", 1000, "resting")])
def test_what_is_left_rests_or_is_dropped(paper, tif, filled, status):
    done = place(paper, order("bid", 42, 15, time_in_force=tif), book(asks=[(42, 10)]))
    assert (done.filled, done.status) == (filled, status)
    assert len(paper.orders()) == (status == "resting")


def test_fill_or_kill_trades_all_or_nothing(paper):
    shown = book(asks=[(41, 5), (42, 5)])
    with pytest.raises(Rejected, match="fill_or_kill_insufficient"):
        place(paper, order("bid", 42, 11, time_in_force="fill_or_kill"), shown)
    assert not paper.history()[0]
    assert place(paper, order("bid", 42, 10, time_in_force="fill_or_kill"), shown).filled == 1000


def test_post_only_never_takes(paper):
    shown = book(bids=[(40, 5)], asks=[(42, 10)])
    with pytest.raises(Rejected, match="post only cross"):
        place(paper, order("bid", 42, 1, post_only=True), shown)
    rested = place(paper, order("bid", 41, 1, post_only=True), shown)
    assert (rested.filled, rested.status) == (0, "resting")


@pytest.mark.parametrize("request_, market, why", [
    (order("bid", 42, 1), {**MARKET, "status": "closed"}, "market_inactive"),
    (OrderRequest("T", "bid", 4250, 100), MARKET, "invalid_price"),
    (OrderRequest("T", "bid", 4200, 150), MARKET, "invalid_order_size"),
])
def test_orders_kalshi_would_refuse_are_refused(paper, request_, market, why):
    with pytest.raises(Rejected, match=why):
        place(paper, request_, book(asks=[(42, 10)]), market=market)
    assert not paper.history()[0] and not paper.orders()


# ---- money ----------------------------------------------------------------------------

def test_buying_must_be_covered_by_cash_but_selling_what_is_held_is_free(paper):
    paper.reset(5 * MICROS)
    shown = book(bids=[(47, 20)], asks=[(49, 20)])
    with pytest.raises(Rejected, match=r"insufficient_balance: needs \$5.39, \$5.00"):
        place(paper, order("bid", 49, 11), shown)
    place(paper, order("bid", 49, 10), shown)
    assert paper.cash() == 10 * CENT
    with pytest.raises(Rejected, match="insufficient_balance"):  # 15 > the 10 held: 5 buy NO
        place(paper, order("ask", 47, 15, time_in_force="immediate_or_cancel"), shown)
    place(paper, order("ask", 47, 10, time_in_force="immediate_or_cancel"), shown)
    assert paper.cash() == 480 * CENT and not paper.positions()


def test_a_close_pays_its_fee_from_the_proceeds_even_with_no_cash_left(paper):
    paper.reset(5 * MICROS)
    shown = book(bids=[(47, 20)], asks=[(48, 20)])
    place(paper, order("bid", 48, 10), shown, TAKER)
    assert paper.cash() == 5 * MICROS - 480 * CENT - 174_800  # $0.0252 left
    done = place(paper, order("ask", 47, 10, reduce_only=True,
                              time_in_force="immediate_or_cancel"), shown, TAKER, now=at(1))
    assert done.filled == 1000 and not paper.positions()
    assert paper.cash() == 25_200 + 470 * CENT - 174_400
    place(paper, order("bid", 30, 10), shown, TAKER, now=at(2))  # rests: $3 and its fee held
    assert paper.available() == paper.cash() - 300 * CENT - 147_000


def test_resting_orders_hold_back_cash_and_claim_the_position_in_turn(paper):
    shown = book(bids=[(30, 1)], asks=[(70, 100)])
    place(paper, order("bid", 60, 100), shown, TAKER)  # rests: holds $60 and a fee
    hold = 100 * 60 * CENT + round(0.07 * 100 * 0.6 * 0.4 * MICROS)
    assert paper.cash() == 100 * MICROS and paper.available() == 100 * MICROS - hold
    with pytest.raises(Rejected, match="insufficient_balance"):
        place(paper, order("bid", 50, 80), shown, TAKER)
    paper.cancel(paper.orders()[0].order_id)
    assert paper.available() == 100 * MICROS
    place(paper, order("bid", 70, 10), shown)  # now long 10 YES
    place(paper, order("ask", 80, 10), shown, TAKER)  # rests against the 10 held: holds nothing
    assert paper.available() == paper.cash()
    place(paper, order("ask", 90, 10), shown, TAKER)  # the 10 are spoken for: this one buys NO
    assert paper.available() == paper.cash() - 10 * 10 * CENT - round(0.07 * 10 * 0.09 * MICROS)


def test_reduce_only_is_capped_by_the_position(paper):
    shown = book(bids=[(47, 20)], asks=[(49, 20)])
    with pytest.raises(Rejected, match="no position to reduce"):
        place(paper, order("ask", 47, 5, reduce_only=True,
                           time_in_force="immediate_or_cancel"), shown)
    place(paper, order("bid", 49, 3), shown)
    done = place(paper, order("ask", 47, 5, reduce_only=True,
                              time_in_force="immediate_or_cancel"), shown)
    assert (done.count, done.filled) == (300, 300) and not paper.positions()


levels = st.lists(st.tuples(st.integers(1, 99), st.integers(1, 30)), max_size=4)
steps = st.lists(st.tuples(
    st.sampled_from(["bid", "ask"]), st.integers(1, 99), st.integers(1, 40),
    st.sampled_from(["good_till_canceled", "immediate_or_cancel", "fill_or_kill"]),
    levels, levels, st.sampled_from([TAKER, MAKER])), max_size=12)


@given(steps)
@settings(max_examples=60, deadline=None)
def test_no_sequence_of_orders_spends_cash_the_account_lacks(tmp_path_factory, rows):
    paper = PaperAccount(tmp_path_factory.mktemp("fuzz") / "paper.sqlite", 20 * MICROS)
    for i, (side, cents, contracts, tif, bids, asks, terms) in enumerate(rows):
        low = [(c, n) for c, n in bids if c < min((a for a, _ in asks), default=100)]
        shown = book(low, asks)  # an uncrossed book
        try:
            place(paper, order(side, cents, contracts, time_in_force=tif), shown, terms, at(i))
        except Rejected:
            pass
        paper.on_book(shown, terms, at(i + 0.5))
        paper.on_tape("T", [tape(i + 0.7, "ask" if i % 2 else "bid", cents, contracts)], terms)
        assert paper.cash() >= 0 and paper.available() >= 0
        assert all(0 <= o.filled <= o.count for o in paper.orders())
    was = (paper.cash(), paper.available(), paper.positions(), paper.orders(), paper.history())
    paper.close()
    again = PaperAccount(paper.path, 1)
    assert (again.cash(), again.available(), again.positions(), again.orders(),
            again.history()) == was
    again.close()


# ---- resting orders: the tape, the book, the market's status --------------------------

def test_a_print_through_the_limit_fills_and_one_at_it_waits_for_the_queue(paper):
    place(paper, order("bid", 40, 10), book(bids=[(40, 3)], asks=[(45, 10)]), MAKER)
    assert paper.tape_since("T") == T0
    paper.on_tape("T", [
        tape(-5, "ask", 38, 50),            # before the order existed
        tape(1, "bid", 45, 50),             # a taker bought: bids aren't hit
        tape(2, "ask", 41, 50),             # above the bid: a better bid was hit
        tape(3, "ask", 40, 5),              # at the limit: 3 were ahead, 2 reach the order
        tape(4, "ask", 39, 4),              # through it: all 4
        tape(5, "ask", 39, 9, is_block_trade=True),
    ], MAKER)
    assert fills(paper) == [("bid", 40, 2, False), ("bid", 40, 4, False)]
    assert [f.time for f in paper.history()[0]] == [at(3), at(4)]
    # makers pay a quarter of the taker fee here: 0.07/4 × 2 × .4 × .6 = $0.0084
    assert paper.history()[0][0].fee == 8_400
    assert paper.orders()[0].remaining == 400


def test_prints_are_matched_once_even_when_reread_or_listed_late(paper):
    place(paper, order("bid", 40, 10), book())
    prints = [tape(3, "ask", 39, 2, "a"), tape(8, "ask", 39, 1, "b")]
    paper.on_tape("T", prints, FREE)
    paper.on_tape("T", [*prints, tape(6, "ask", 39, 3, "late")], FREE)  # inside the overlap
    assert [f.count for f in paper.history()[0]] == [200, 100, 300]
    assert paper.tape_since("T") == T0  # 10 s before the last print, not before the order
    paper.on_tape("T", [tape(30, "ask", 39, 1, "c")], FREE)
    assert paper.tape_since("T") == at(20)
    paper.on_tape("T", [tape(4, "ask", 39, 1, "too old")], FREE)  # outside it: ignored
    assert sum(f.count for f in paper.history()[0]) == 700


def test_a_print_fills_resting_orders_in_price_priority(paper):
    place(paper, order("ask", 60, 5), book())
    place(paper, order("ask", 55, 5), book(), now=at(1))
    paper.on_tape("T", [tape(2, "bid", 70, 7)], FREE)
    assert fills(paper) == [("ask", 55, 5, False), ("ask", 60, 2, False)]


def test_liquidity_displayed_through_a_resting_order_fills_it_at_its_limit(paper):
    place(paper, order("bid", 40, 10), book(asks=[(45, 10)]))
    paper.on_book(book(asks=[(38, 4), (45, 10)]), FREE, at(2))
    assert fills(paper) == [("bid", 40, 4, False)]


def test_a_stopped_market_cancels_orders_and_a_finalized_one_pays(paper):
    place(paper, order("bid", 60, 10), book(asks=[(60, 4)]))  # 4 filled, 6 resting
    paper.on_market({**MARKET, "status": "inactive"})
    assert len(paper.orders()) == 1  # a pause: orders stay
    paper.on_market({**MARKET, "status": "closed", "result": ""})
    assert not paper.orders() and paper.positions()[0].count == 400
    paper.on_market({**MARKET, "status": "finalized", "result": "yes",
                     "settlement_value_dollars": "1.0000",
                     "settlement_ts": at(600).isoformat(), "close_time": at(60).isoformat()})
    assert not paper.positions()
    assert paper.cash() == 100 * MICROS + 4 * 40 * CENT
    assert paper.history()[1][0].time == at(600)
    paper.on_market({**MARKET, "status": "finalized", "result": "yes"})  # again: no double pay
    assert paper.cash() == 100 * MICROS + 4 * 40 * CENT


# ---- the file -------------------------------------------------------------------------

def test_the_account_survives_a_restart(paper):
    shown = book(bids=[(42, 7)], asks=[(42, 10)])
    place(paper, order("bid", 42, 15), shown, TAKER)
    paper.on_tape("T", [tape(3, "ask", 42, 9)], TAKER)  # 7 ahead in the queue, 2 fill
    was = (paper.cash(), paper.available(), paper.positions(), paper.history(), paper.orders())
    with pytest.raises(RuntimeError, match="another terminal"):
        PaperAccount(paper.path, 100 * MICROS)  # one terminal at a time
    paper.close()
    again = PaperAccount(paper.path, 999 * MICROS)  # the starting cash is the file's
    assert again.start_cash == 100 * MICROS
    assert (again.cash(), again.available(), again.positions(), again.history(),
            again.orders()) == was
    again.on_tape("T", [tape(3, "ask", 42, 9), tape(4, "ask", 42, 1)], TAKER)
    assert again.orders()[0].remaining == 200  # the old print is known, the queue is spent
    again.on_book(shown, TAKER, at(9))  # and so are the 10 displayed that it already took
    assert again.orders()[0].remaining == 200
    again.close()


def test_a_failed_save_changes_nothing(paper, monkeypatch):
    shown = book(asks=[(42, 9)])
    place(paper, order("bid", 42, 5), shown)
    before = (paper.cash(), paper.positions(), paper.orders(), paper.history())
    monkeypatch.setattr(PaperAccount, "_save", lambda self, order: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        place(paper, order("bid", 42, 4), shown, now=at(1))
    monkeypatch.undo()
    assert (paper.cash(), paper.positions(), paper.orders(), paper.history()) == before
    # the 4 it failed to take are still on offer, in memory and in the file
    assert place(paper, order("bid", 42, 9), shown, now=at(2)).filled == 400
    paper.close()
    assert len(PaperAccount(paper.path, 1).history()[0]) == 2


def test_reset_starts_over_and_keeps_the_old_file(paper):
    place(paper, order("bid", 42, 5), book(asks=[(42, 5)]))
    old = paper.reset(250 * MICROS, now=T0)
    assert old.name == "paper-20261201T120000000000Z.sqlite" and old.exists()
    assert (paper.cash(), paper.positions(), paper.history()) == (250 * MICROS, [], ([], []))
    assert len(PaperAccount(old, 1).history()[0]) == 1
    with pytest.raises(Rejected):
        paper.reset(0)


def test_cancel_only_reaches_resting_orders(paper):
    done = place(paper, order("bid", 42, 5), book(asks=[(42, 5)]))
    with pytest.raises(Rejected, match="not_found"):
        paper.cancel(done.order_id)
    with pytest.raises(Rejected, match="not_found"):
        paper.cancel("nope")
