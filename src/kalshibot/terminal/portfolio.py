"""Accounting for a fill history: positions, realised P&L, round trips and their statistics.

One market has one net position. Kalshi's V2 orders trade a single YES book, so a fill
either bought YES (`bid`) or sold it (`ask`), and selling YES you don't hold is buying NO
at 1 − price. A position is a signed count: positive is long YES, negative long NO.

    cost      what the open contracts cost, fees aside: price × count for YES,
              (1 − price) × count for NO
    realized  locked in by closing fills and settlement, before fees. A closing fill
              releases its share of the cost at the position's average price.
    fees      every fee paid in the market
    cash      the account's net cash flow: −cost to open, +proceeds to close or settle,
              −fees

A round trip (`Trip`) is a market's position from flat back to flat, by trading out or by
settlement; its P&L is net of the fees paid inside it. A fill that flips the position
closes one trip and opens the next, its fee split by count.

Prices, sizes and money are the integers of `kalshi.models`: price × size is micro-dollars.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from kalshibot.kalshi.models import PRICE_SCALE, price_units

SIDES = ("bid", "ask")


@dataclass(frozen=True)
class Fill:
    fill_id: str
    order_id: str
    ticker: str
    side: str  # "bid" | "ask"
    price: int  # the YES price
    count: int
    fee: int  # micro-dollars
    taker: bool
    time: datetime


@dataclass(frozen=True)
class Settlement:
    ticker: str
    value: int  # what one YES contract paid, in price units; NO paid the rest of the dollar
    time: datetime


def payout(market: dict) -> int | None:
    """What one YES contract of this market pays, from Kalshi's market object: the exact
    settlement value, else the result. None while neither is recorded."""
    if market.get("settlement_value_dollars"):
        return price_units(market["settlement_value_dollars"])
    return {"yes": PRICE_SCALE, "no": 0}.get(market.get("result"))


def settled(market: dict) -> Settlement | None:
    """The settlement of a market Kalshi has finalized, or None before that. Kalshi
    archives an account's own settlement records with the market, so both accounts read
    the public result instead."""
    value = payout(market) if market.get("status") == "finalized" else None
    if value is None:
        return None
    return Settlement(market["ticker"], value, datetime.fromisoformat(
        market.get("settlement_ts") or market["close_time"]))


@dataclass
class Position:
    ticker: str
    count: int = 0  # > 0 long YES, < 0 long NO
    cost: int = 0
    realized: int = 0
    fees: int = 0


@dataclass(frozen=True)
class Trip:
    ticker: str
    side: str  # the contract held: "yes" or "no"
    opened: datetime
    closed: datetime
    count: int  # contracts bought over the trip
    cost: int  # what they cost
    pnl: int  # realized − fees
    fees: int
    settled: bool  # closed by settlement rather than by trading out


@dataclass
class _Open:
    side: str
    opened: datetime
    count: int = 0
    cost: int = 0
    realized: int = 0
    fees: int = 0


@dataclass
class Replayed:
    """What `replay` returns: each market's position (flat ones too), the finished round
    trips in closing order, and the net cash flow."""

    positions: dict[str, Position] = field(default_factory=dict)
    trips: list[Trip] = field(default_factory=list)
    cash: int = 0


def held_price(count: int, yes_price: int) -> int:
    """The price of the contract a position of `count` holds, given the YES price."""
    return yes_price if count > 0 else PRICE_SCALE - yes_price


def replay(fills: list[Fill], settlements: list[Settlement]) -> Replayed:
    """Apply fills and settlements in time order (a settlement after fills of its instant)."""
    book = Replayed()
    trips: dict[str, _Open] = {}

    def close(ticker: str, when: datetime, settled: bool) -> None:
        trip = trips.pop(ticker)
        book.trips.append(Trip(ticker, trip.side, trip.opened, when, trip.count, trip.cost,
                               trip.realized - trip.fees, trip.fees, settled))

    events = sorted([*fills, *settlements], key=lambda e: (e.time, isinstance(e, Settlement)))
    for event in events:
        pos = book.positions.setdefault(event.ticker, Position(event.ticker))
        if isinstance(event, Settlement):
            if pos.count:
                proceeds = held_price(pos.count, event.value) * abs(pos.count)
                gain = proceeds - pos.cost
                pos.realized += gain
                trips[event.ticker].realized += gain
                book.cash += proceeds
                pos.count = pos.cost = 0
                close(event.ticker, event.time, True)
            continue
        if event.side not in SIDES or event.count <= 0:
            raise ValueError(f"not a fill: {event}")
        direction = 1 if event.side == "bid" else -1
        closing = min(event.count, abs(pos.count)) if pos.count * direction < 0 else 0
        closing_fee = event.fee * closing // event.count
        if closing:
            proceeds = held_price(pos.count, event.price) * closing
            released = pos.cost * closing // abs(pos.count)  # all of it on a full close
            pos.cost -= released
            pos.count += direction * closing
            pos.realized += proceeds - released
            trip = trips[event.ticker]
            trip.realized += proceeds - released
            trip.fees += closing_fee
            book.cash += proceeds
            if not pos.count:
                close(event.ticker, event.time, False)
        if opening := event.count - closing:
            paid = held_price(direction, event.price) * opening
            pos.cost += paid
            pos.count += direction * opening
            trip = trips.setdefault(
                event.ticker, _Open("yes" if direction > 0 else "no", event.time))
            trip.count += opening
            trip.cost += paid
            trip.fees += event.fee - closing_fee
            book.cash -= paid
        pos.fees += event.fee
        book.cash -= event.fee
    return book


def performance(trips: list[Trip]) -> dict:
    """Statistics over finished round trips (money in micro-dollars, ratios as floats, None
    where undefined). `curve` is cumulative P&L after each trip, from zero when the first
    opened; `days` sums P&L by the local date a trip closed on; `drawdown` is the curve's
    largest fall from a peak."""
    wins = [t.pnl for t in trips if t.pnl > 0]
    losses = [t.pnl for t in trips if t.pnl < 0]
    total, peak, drawdown = 0, 0, 0
    curve = [(min(t.opened for t in trips).isoformat(), 0)] if trips else []
    days: dict[str, int] = defaultdict(int)
    series: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for trip in trips:
        total += trip.pnl
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
        curve.append((trip.closed.isoformat(), total))
        days[trip.closed.astimezone().date().isoformat()] += trip.pnl
        name = series[trip.ticker.split("-", 1)[0]]
        name[0] += trip.pnl
        name[1] += 1
    cost = sum(t.cost for t in trips)
    return {
        "trips": len(trips), "wins": len(wins), "losses": len(losses),
        "win_rate": len(wins) / len(trips) if trips else None,
        "pnl": total,
        "avg_win": sum(wins) / len(wins) if wins else None,
        "avg_loss": sum(losses) / len(losses) if losses else None,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "expectancy": total / len(trips) if trips else None,
        "best": max((t.pnl for t in trips), default=None),
        "worst": min((t.pnl for t in trips), default=None),
        "return_on_cost": total / cost if cost else None,
        "drawdown": drawdown, "curve": curve, "days": sorted(days.items()),
        "series": sorted(([k, *v] for k, v in series.items()), key=lambda r: -abs(r[1])),
    }
