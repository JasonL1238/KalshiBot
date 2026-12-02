"""Order types both accounts share, and the live account: the user's Kalshi account
behind a signed client.

Reads are cached for a few seconds so a polling page stays far inside the read budget.
Orders are sent only when the account was armed at launch (`kalshibot terminal`), each
with a fresh `client_order_id`, and exactly once, after its cost is checked against the
limit with the position and resting orders read at that moment.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from kalshibot.kalshi.client import KalshiClient, error_detail
from kalshibot.kalshi.models import (
    MICROS,
    PRICE_SCALE,
    money_units,
    price_text,
    price_units,
    size_text,
    size_units,
)
from kalshibot.terminal.portfolio import (
    SIDES,
    Fill,
    Position,
    Replayed,
    Settlement,
    held_price,
    replay,
    settled,
)

TIFS = ("good_till_canceled", "immediate_or_cancel", "fill_or_kill")
ORDERS_OFF = ("Live orders are off: start the terminal with a trading key to send them "
              "(README, Terminal).")
QUICK = 2  # seconds the balance, positions and resting orders stay cached
FILLS_AGE = 5
SETTLED_AGE = 60  # seconds between looks at the results of markets still held


class Rejected(ValueError):
    """An order or cancel that was refused; the message says why."""


class OutcomeUnknown(RuntimeError):
    """A live order or cancel whose result never came back. It may have taken effect."""


@dataclass(frozen=True)
class OrderRequest:
    """A limit order on a market's YES book, as Kalshi's V2 API takes it."""

    ticker: str
    side: str  # "bid" | "ask"
    price: int  # the YES price
    count: int
    time_in_force: str = "good_till_canceled"
    post_only: bool = False
    reduce_only: bool = False

    def __post_init__(self) -> None:
        if not self.ticker:
            raise Rejected("no ticker")
        if self.side not in SIDES:
            raise Rejected(f"side must be bid or ask, not {self.side!r}")
        if not 0 < self.price < PRICE_SCALE:
            raise Rejected("price must be above $0 and below $1")
        if self.count <= 0:
            raise Rejected("count must be positive")
        if self.time_in_force not in TIFS:
            raise Rejected(f"time_in_force must be one of {', '.join(TIFS)}")
        if not (isinstance(self.post_only, bool) and isinstance(self.reduce_only, bool)):
            raise Rejected("post_only and reduce_only must be true or false")
        if self.post_only and self.time_in_force != "good_till_canceled":
            raise Rejected("post_only orders must be good_till_canceled")
        if self.reduce_only and self.time_in_force != "immediate_or_cancel":
            raise Rejected("reduce_only orders must be immediate_or_cancel")

    @classmethod
    def parse(cls, body: dict) -> OrderRequest:
        """From a JSON body with Kalshi's field names and decimal strings."""
        try:
            return cls(
                ticker=str(body["ticker"]).strip().upper(), side=body["side"],
                price=price_units(body["price"]), count=size_units(body["count"]),
                time_in_force=body.get("time_in_force", "good_till_canceled"),
                post_only=body.get("post_only", False),
                reduce_only=body.get("reduce_only", False))
        except (KeyError, TypeError) as e:
            raise Rejected(f"malformed order: {e!r}") from e
        except ValueError as e:
            raise Rejected(str(e)) from e

    def opening(self, position: int = 0, claimed: int = 0) -> int:
        """How much of the order adds to the position instead of closing part of it.
        `position` is the market's signed count; `claimed` is what earlier resting orders
        on the same side would already close."""
        closable = max((position if self.side == "ask" else -position) - claimed, 0)
        return max(self.count - closable, 0)

    def cost(self, position: int = 0, claimed: int = 0) -> int:
        """The most the order can cost before fees, in micro-dollars: the limit price of
        the contract it buys, for every contract that opens."""
        return held_price(1 if self.side == "bid" else -1, self.price) * self.opening(
            position, claimed)

    def payload(self) -> dict:
        return {
            "ticker": self.ticker, "side": self.side, "price": price_text(self.price),
            "count": size_text(self.count), "time_in_force": self.time_in_force,
            "post_only": self.post_only, "reduce_only": self.reduce_only,
            "self_trade_prevention_type": "taker_at_cross",
            "client_order_id": str(uuid.uuid4()),
        }


@dataclass
class Order:
    order_id: str
    ticker: str
    side: str
    price: int
    count: int  # as placed
    filled: int
    status: str  # resting | executed | canceled
    created: datetime

    @property
    def remaining(self) -> int:
        return self.count - self.filled if self.status == "resting" else 0


def fill_from_api(row: dict) -> Fill:
    return Fill(
        fill_id=row["fill_id"], order_id=row["order_id"], ticker=row["ticker"],
        side=row["book_side"], price=price_units(row["yes_price_dollars"]),
        count=size_units(row["count_fp"]), fee=money_units(row["fee_cost"]),
        taker=row["is_taker"], time=datetime.fromisoformat(row["created_time"]))


def order_from_api(row: dict) -> Order:
    return Order(
        order_id=row["order_id"], ticker=row["ticker"], side=row["book_side"],
        price=price_units(row["yes_price_dollars"]), count=size_units(row["initial_count_fp"]),
        filled=size_units(row["fill_count_fp"]), status=row["status"],
        created=(datetime.fromisoformat(row["created_time"]) if row.get("created_time")
                 else datetime.now(UTC)))


def position_from_api(row: dict) -> Position:
    return Position(
        ticker=row["ticker"], count=size_units(row["position_fp"]),
        cost=money_units(row["market_exposure_dollars"]),
        realized=money_units(row["realized_pnl_dollars"]),
        fees=money_units(row["fees_paid_dollars"]))


class LiveAccount:
    """The Kalshi account `client` signs for. `can_trade` arms orders; `max_order` caps
    one order's cost in micro-dollars. Give it a client that doesn't retry and times out
    soon: a poll that fails is repeated anyway, and an order must not wait behind one."""

    def __init__(self, client: KalshiClient, *, can_trade: bool = False,
                 max_order: int = 0, clock=time.monotonic):
        self.can_trade = can_trade
        self.max_order = max_order
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()  # guards the caches, never held across a request
        self._placing = threading.Lock()  # one order's check and send at a time
        self._cached: dict[str, tuple[float, object]] = {}
        self._cleared = 0  # times the cache was emptied: a read begun before isn't kept
        self._fills: dict[str, Fill] = {}
        self._settlements: dict[str, Settlement] = {}
        self._replayed: tuple[tuple[int, int], Replayed] | None = None

    def _fresh(self, key: str, ttl: float, fetch):
        with self._lock:
            hit, cleared = self._cached.get(key), self._cleared
        if hit is None or self._clock() - hit[0] >= ttl:
            hit = (self._clock(), fetch())
            with self._lock:
                if cleared == self._cleared:
                    self._cached[key] = hit
        return hit[1]

    # ---- reads ----------------------------------------------------------------------

    def cash(self) -> int:
        return self._fresh("cash", QUICK, lambda: money_units(
            self._client.get_balance()["balance_dollars"]))

    available = cash  # Kalshi's balance is already net of what resting orders hold

    def positions(self) -> list[Position]:
        return self._fresh("positions", QUICK, lambda: [
            position_from_api(r) for r in self._client.iter_positions()])

    def orders(self) -> list[Order]:
        return self._fresh("orders", QUICK, lambda: [
            order_from_api(r) for r in self._client.iter_orders(status="resting")])

    def history(self) -> tuple[list[Fill], list[Settlement]]:
        """Every fill, archived ones included, and the settlement of each market the
        fills leave a position in once Kalshi has finalized it. Later calls fetch only
        what is new."""
        return self._fresh("fills", FILLS_AGE, self._load_fills), self._fresh(
            "settlements", SETTLED_AGE, self._load_settlements)

    def replayed(self) -> Replayed:
        """`history()` replayed, once per change."""
        fills, settlements = self.history()
        key = (len(fills), len(settlements))
        with self._lock:
            if self._replayed is None or self._replayed[0] != key:
                self._replayed = (key, replay(fills, settlements))
            return self._replayed[1]

    def _load_fills(self) -> list[Fill]:
        with self._lock:
            last = max((f.time for f in self._fills.values()), default=None)
        if last is None:
            rows = [*self._client.iter_fills(historical=True), *self._client.iter_fills()]
        else:  # min_ts is in whole seconds: refetch the last second, keyed by fill_id
            rows = list(self._client.iter_fills(min_ts=int(last.timestamp())))
        with self._lock:
            self._fills.update((row["fill_id"], fill_from_api(row)) for row in rows)
            return sorted(self._fills.values(), key=lambda f: f.time)

    def _load_settlements(self) -> list[Settlement]:
        with self._lock:
            fills, known = list(self._fills.values()), list(self._settlements.values())
        pending = [t for t, p in replay(fills, known).positions.items() if p.count]
        found = [s for m in (self._client.get_markets(pending) if pending else [])
                 if (s := settled(m))]
        with self._lock:
            self._settlements.update((s.ticker, s) for s in found)
            return sorted(self._settlements.values(), key=lambda s: s.time)

    # ---- orders ---------------------------------------------------------------------

    def _armed(self) -> None:
        if not self.can_trade:
            raise Rejected(ORDERS_OFF)

    def _send(self, what: str, call):
        """Make one order request. A 4xx is a refusal. Anything else that goes wrong once
        the request has left (no answer, a 408 or 5xx, an answer we can't read) may have
        taken effect, and is reported as that (docs/RESEARCH.md §1, Orders)."""
        self._armed()
        try:
            return call()
        except Exception as e:
            status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
            if status is not None and status != 408 and status < 500:
                raise Rejected(error_detail(e)) from e
            raise OutcomeUnknown(f"{what}: {error_detail(e)}. Kalshi may have processed it: "
                                 "check your orders before sending again.") from e
        finally:
            with self._lock:  # whatever happened, show Kalshi's view on the next read
                self._cached.clear()
                self._cleared += 1

    def _cost_now(self, request: OrderRequest) -> int:
        """What the order could cost given the position and the resting orders on its
        side, both read from Kalshi now rather than from the cache. The rows are checked
        against the ticker here too, not left to Kalshi's filter."""
        held = sum(p.count for p in map(position_from_api, self._client.iter_positions(
            ticker=request.ticker)) if p.ticker == request.ticker)
        claimed = sum(o.remaining for o in map(order_from_api, self._client.iter_orders(
            status="resting", ticker=request.ticker))
            if (o.ticker, o.side) == (request.ticker, request.side))
        return request.cost(held, claimed)

    def place(self, request: OrderRequest) -> dict:
        """Send the order; returns its id and the sizes filled and left. The cost limit
        counts only contracts that add to the position, so closing one is never blocked."""
        def send() -> dict:
            placed = self._client.create_order(request.payload())
            return {"order_id": placed["order_id"], "filled": size_units(placed["fill_count"]),
                    "remaining": size_units(placed["remaining_count"])}

        self._armed()
        with self._placing:  # so two orders can't both count as closing the same position
            try:
                cost = self._cost_now(request)
            except Exception as e:
                raise Rejected("nothing was sent: couldn't check the order against the cost "
                               f"limit ({error_detail(e)})") from e
            if cost > self.max_order:
                raise Rejected(
                    f"order could cost ${cost / MICROS:,.2f}, over this terminal's "
                    f"${self.max_order / MICROS:,.2f} limit per order (--max-order)")
            return self._send("order", send)

    def cancel(self, order_id: str, ticker: str) -> None:
        self._send("cancel", lambda: self._client.cancel_order(order_id, ticker))
