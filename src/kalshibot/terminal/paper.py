"""The paper account: orders matched against Kalshi's real books and tape without anything
being sent to the exchange. State lives in one SQLite file, so it survives restarts.

Fill model (prices are YES prices; every fill is whole contracts and pays the market's
fee, `kalshi.fees`, at direct-member precision):

- **Taking.** A new order walks the displayed book at that instant: a bid takes each ask
  at or under its limit, cheapest first, at the ask's price and for no more than the
  size shown. `fill_or_kill` trades all or nothing, `immediate_or_cancel` drops what is
  left, `post_only` is refused if it would take.
- **Resting.** What is left of a `good_till_canceled` order rests at its limit and fills
  as a maker, at its limit, from two sources:
  - the tape: a later print in which a taker traded *through* the limit (sold YES below a
    bid, bought above an ask) fills it up to the print's size, since that taker would
    have met the better price first. A print *at* the limit first works off the queue
    that was displayed ahead of the order when it was placed; only the rest of the print
    fills it. Cancels ahead in the queue are unknown and never shorten it.
  - the book: liquidity later displayed at or through the limit fills it, as it would
    have on arrival.
- **Displayed size is spent once.** What paper fills take from a price level stays taken
  until the level shows less than that (then only what it lost counts). A level that is
  refilled to the same size looks unchanged, so the model errs toward no fill.
- **Limits.** Paper orders don't move the real market, don't trade with each other, and
  rest only while a terminal is running to watch them: on the next start the tape since
  the last check is replayed, the books in between are not. Kalshi's price-time queue
  is approximated as above; block trades are ignored. An order's time is this machine's
  clock and a print's is Kalshi's: a slow clock here lets a print from just before the
  order fill it.

Money: buying must be covered by cash. Each resting order holds back the cost of the
contracts that would add to the position at its limit, plus a taker fee on them at that
price. Selling what is held needs no cash: its fee comes out of the proceeds. Settlement
pays when Kalshi finalizes the market. One terminal at a time may use an account's file.
"""

from __future__ import annotations

import fcntl
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kalshibot.kalshi.fee_history import FeeTerms
from kalshibot.kalshi.fees import DIRECT_MEMBER, fee
from kalshibot.kalshi.models import (
    MICROS,
    PRICE_SCALE,
    SIZE_SCALE,
    OrderBook,
    on_tick,
    price_units,
    size_units,
)
from kalshibot.terminal.account import Order, OrderRequest, Rejected
from kalshibot.terminal.portfolio import Fill, Position, Replayed, Settlement, replay, settled

# Prints this recent are re-read and matched by id, in case the tape lists one late.
TAPE_OVERLAP = timedelta(seconds=10)
STOPPED = ("closed", "determined", "disputed", "amended", "finalized")  # no longer trading
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, side TEXT NOT NULL,
    price INTEGER NOT NULL, count INTEGER NOT NULL, filled INTEGER NOT NULL,
    status TEXT NOT NULL, created TEXT NOT NULL,
    queue INTEGER NOT NULL, fee_hold INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, ticker TEXT NOT NULL,
    side TEXT NOT NULL, price INTEGER NOT NULL, count INTEGER NOT NULL,
    fee INTEGER NOT NULL, taker INTEGER NOT NULL, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settlements (
    ticker TEXT PRIMARY KEY, value INTEGER NOT NULL, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tape (   -- per market, the recent prints already matched
    ticker TEXT PRIMARY KEY, seen TEXT NOT NULL);  -- JSON {trade_id: time}
CREATE TABLE IF NOT EXISTS taken (  -- displayed size paper fills have spent, per level
    ticker TEXT NOT NULL, side TEXT NOT NULL, price INTEGER NOT NULL, size INTEGER NOT NULL,
    PRIMARY KEY (ticker, side, price));  -- side and price: the book side's own bids
"""


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="microseconds")


def _whole(size: int) -> int:
    return size // SIZE_SCALE * SIZE_SCALE


@dataclass
class _Resting(Order):
    queue: int = 0  # size displayed ahead of it at its limit, not yet traded
    fee_hold: int = 0  # a taker fee on the whole order at its limit; held for what opens


class PaperAccount:
    def __init__(self, path: Path, start_cash: int):
        """Open the account in `path`, creating it with `start_cash` if it is new. Raises
        RuntimeError if another terminal has it open: two would each keep their own
        picture of it."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._guard = self.path.with_suffix(".lock").open("w")
        try:
            fcntl.flock(self._guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._guard.close()
            raise RuntimeError(f"another terminal is using the paper account {self.path}") \
                from None
        self._open(start_cash)

    def _open(self, start_cash: int) -> None:
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.executescript(SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta VALUES ('start_cash', ?)",
                         (str(start_cash),))
        self._load()

    def close(self) -> None:
        with self._lock:
            self._db.close()
            self._guard.close()

    def _load(self) -> None:
        when = datetime.fromisoformat
        self.start_cash = int(self._db.execute(
            "SELECT value FROM meta WHERE key = 'start_cash'").fetchone()[0])
        self._orders = {row[0]: _Resting(*row[:7], when(row[7]), *row[8:]) for row in
                        self._db.execute("SELECT * FROM orders ORDER BY created")}
        self._fills = [Fill(*row[:7], bool(row[7]), when(row[8])) for row in
                       self._db.execute("SELECT * FROM fills ORDER BY time, rowid")]
        self._settlements = [Settlement(t, v, when(w)) for t, v, w in
                             self._db.execute("SELECT * FROM settlements ORDER BY time")]
        self._tape = {t: {i: when(w) for i, w in json.loads(seen).items()}
                      for t, seen in self._db.execute("SELECT * FROM tape")}
        self._taken = {tuple(row[:3]): row[3] for row in self._db.execute("SELECT * FROM taken")}
        self._replay: Replayed | None = None

    @contextmanager
    def _saving(self):
        """One atomic change to the file and to memory: on an error neither keeps it."""
        with self._lock:
            self._db.execute("BEGIN")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                self._load()
                raise

    def reset(self, start_cash: int, now: datetime | None = None) -> Path:
        """Start over with `start_cash`. The old account's file is kept beside the new
        one under a dated name, which is returned."""
        if start_cash <= 0:
            raise Rejected("starting cash must be positive")
        with self._lock:
            self._db.close()
            stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
            old = self.path.with_name(f"{self.path.stem}-{stamp}{self.path.suffix}")
            self.path.rename(old)
            self._open(start_cash)
            return old

    # ---- reads ----------------------------------------------------------------------

    def replayed(self) -> Replayed:
        """The fills and settlements replayed, once per change. Read it, don't change it."""
        with self._lock:
            if self._replay is None:
                self._replay = replay(self._fills, self._settlements)
            return self._replay

    def cash(self) -> int:
        return self.start_cash + self.replayed().cash

    def positions(self) -> list[Position]:
        return [replace(p) for p in self.replayed().positions.values() if p.count]

    def orders(self) -> list[Order]:
        with self._lock:
            return [replace(o) for o in self._orders.values() if o.status == "resting"]

    def history(self) -> tuple[list[Fill], list[Settlement]]:
        with self._lock:
            return list(self._fills), list(self._settlements)

    def available(self) -> int:
        """Cash not held back by resting orders."""
        with self._lock:
            return self.cash() - self._held()

    def _position(self, ticker: str) -> int:
        pos = self.replayed().positions.get(ticker)
        return pos.count if pos else 0

    def _resting(self, ticker: str, side: str | None = None) -> list[_Resting]:
        """A market's resting orders in fill priority: best price, then oldest."""
        found = [o for o in self._orders.values() if o.status == "resting"
                 and o.ticker == ticker and side in (None, o.side)]
        return sorted(found, key=lambda o: (o.price if o.side == "ask" else -o.price,
                                            o.created))

    def _held(self) -> int:
        """What resting orders hold back: for each, the cost of the contracts that would
        add to the position (older orders close it first) and the fee held for them."""
        held = 0
        claimed: dict[tuple[str, str], int] = {}
        for order in sorted(self._orders.values(), key=lambda o: o.created):
            if order.status != "resting":
                continue
            key = (order.ticker, order.side)
            rest = OrderRequest(order.ticker, order.side, order.price, order.remaining)
            spoken = self._position(order.ticker), claimed.get(key, 0)
            held += rest.cost(*spoken) + order.fee_hold * rest.opening(*spoken) // order.count
            claimed[key] = claimed.get(key, 0) + order.remaining
        return held

    def watched(self) -> tuple[set[str], set[str]]:
        """Markets with resting orders (their tape and books must be followed), and
        markets with a position or resting order (their status must be)."""
        with self._lock:
            resting = {o.ticker for o in self._orders.values() if o.status == "resting"}
            return resting, resting | {p.ticker for p in self.positions()}

    def tape_since(self, ticker: str) -> datetime | None:
        """Where to read a market's tape from: a little before the last print matched, or
        the oldest resting order if that is later. None without resting orders."""
        with self._lock:
            resting = self._resting(ticker)
            if not resting:
                return None
            oldest = min(o.created for o in resting)
            seen = self._tape.get(ticker)
            return max(max(seen.values()) - TAPE_OVERLAP, oldest) if seen else oldest

    # ---- writes ---------------------------------------------------------------------

    def _save(self, order: _Resting) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order.order_id, order.ticker, order.side, order.price, order.count,
             order.filled, order.status, _iso(order.created), order.queue, order.fee_hold))

    def _fill(self, order: _Resting, price: int, count: int, terms: FeeTerms, *,
              taker: bool, when: datetime) -> None:
        cost = fee(price, count, buy=order.side == "bid", terms=terms,
                   precision=DIRECT_MEMBER, maker=not taker)
        item = Fill(str(uuid.uuid4()), order.order_id, order.ticker, order.side, price,
                    count, cost, taker, when)
        order.filled += count
        if order.filled == order.count:
            order.status = "executed"
        self._db.execute("INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            item.fill_id, item.order_id, item.ticker, item.side, item.price, item.count,
            item.fee, int(item.taker), _iso(item.time)))
        self._save(order)
        self._fills.append(item)
        self._replay = None

    def _takeable(self, book: OrderBook, side: str, limit: int) -> list[tuple[int, str, int, int]]:
        """Displayed liquidity an order on `side` could take at or through `limit`, best
        first, as (YES price, book side, that side's bid price, whole size not yet taken
        by paper fills). Also forgets taken size the book no longer shows."""
        name, bids = ("no", book.no) if side == "bid" else ("yes", book.yes)
        for key in [k for k in self._taken if k[:2] == (book.ticker, name)]:
            self._taken[key] = min(self._taken[key], bids.size_at(key[2]))
            if not self._taken[key]:
                del self._taken[key]
        levels = []
        for bid, size in bids.levels():
            yes_price = PRICE_SCALE - bid if side == "bid" else bid
            if (yes_price > limit) if side == "bid" else (yes_price < limit):
                break
            left = _whole(size - self._taken.get((book.ticker, name, bid), 0))
            if left > 0:
                levels.append((yes_price, name, bid, left))
        return levels

    def _take(self, order: _Resting, book: OrderBook, terms: FeeTerms, *, taker: bool,
              when: datetime) -> None:
        """Fill `order` from the displayed book: at each level's price as a taker, at the
        order's own limit as a maker."""
        before = len(self._fills)
        for yes_price, name, bid, left in self._takeable(book, order.side, order.price):
            count = min(left, _whole(order.count - order.filled))
            if count <= 0:
                break
            key = (book.ticker, name, bid)
            self._taken[key] = self._taken.get(key, 0) + count
            self._fill(order, yes_price if taker else order.price, count, terms,
                       taker=taker, when=when)
        if len(self._fills) > before:  # save what this market's levels have now spent
            self._db.execute("DELETE FROM taken WHERE ticker = ?", (book.ticker,))
            self._db.executemany("INSERT INTO taken VALUES (?, ?, ?, ?)", [
                (*key, size) for key, size in self._taken.items() if key[0] == book.ticker])

    def place(self, request: OrderRequest, *, market: dict, book: OrderBook,
              terms: FeeTerms, now: datetime | None = None) -> Order:
        """Match `request` against `book` and rest what is left. `market` is Kalshi's
        market object (status and tick grid); `terms` its fees."""
        now = now or datetime.now(UTC)
        if market["status"] != "active":
            raise Rejected(f"market_inactive: {request.ticker} is {market['status']}")
        if not on_tick(request.price, market["price_ranges"]):
            raise Rejected("invalid_price: not on this market's price grid")
        if request.count % SIZE_SCALE:
            raise Rejected("invalid_order_size: paper orders are whole contracts")
        with self._lock:
            position = self._position(request.ticker)
            if request.reduce_only:
                closing = request.count - request.opening(position)
                if not closing:
                    raise Rejected("reduce_only: no position to reduce")
                request = replace(request, count=closing)
            shown = sum(level[3] for level in self._takeable(book, request.side, request.price))
            if request.post_only and shown:
                raise Rejected("invalid_order: post only cross")
            if request.time_in_force == "fill_or_kill" and shown < request.count:
                raise Rejected("fill_or_kill_insufficient_resting_volume")
            hold = fee(request.price, request.count, buy=request.side == "bid", terms=terms,
                       precision=DIRECT_MEMBER)
            spoken = position, sum(
                o.remaining for o in self._resting(request.ticker, request.side))
            needed = request.cost(*spoken) + hold * request.opening(*spoken) // request.count
            if needed > (free := self.available()):
                raise Rejected(f"insufficient_balance: needs ${needed / MICROS:,.2f}, "
                               f"${free / MICROS:,.2f} available")
            own = book.yes if request.side == "bid" else book.no
            queue = own.size_at(
                request.price if request.side == "bid" else PRICE_SCALE - request.price)
            order = _Resting(str(uuid.uuid4()), request.ticker, request.side, request.price,
                             request.count, 0, "resting", now, queue, hold)
            with self._saving():
                self._orders[order.order_id] = order
                self._take(order, book, terms, taker=True, when=now)
                if order.status == "resting" and request.time_in_force != "good_till_canceled":
                    order.status = "canceled"
                self._save(order)
            return replace(order)

    def cancel(self, order_id: str, ticker: str | None = None) -> Order:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or order.status != "resting":
                raise Rejected("not_found: no such resting paper order")
            with self._saving():
                order.status = "canceled"
                self._save(order)
            return replace(order)

    def on_tape(self, ticker: str, trades: list[dict], terms: FeeTerms) -> None:
        """Match a market's resting orders against public prints (Kalshi's trade objects,
        in any order). A print already matched is skipped by its id."""
        prints = sorted(
            ((datetime.fromisoformat(t["created_time"]), t) for t in trades
             if t["ticker"] == ticker and not t.get("is_block_trade")),
            key=lambda p: p[0])
        if not prints:
            return
        with self._saving():
            seen = self._tape.setdefault(ticker, {})
            horizon = max(seen.values()) - TAPE_OVERLAP if seen else None
            for when, trade in prints:
                if trade["trade_id"] in seen or (horizon and when < horizon):
                    continue
                seen[trade["trade_id"]] = when
                # a taker who sold YES ("ask") hit bids; one who bought YES hit asks
                if trade.get("taker_book_side") not in ("bid", "ask"):
                    continue
                side = "bid" if trade["taker_book_side"] == "ask" else "ask"
                price, left = price_units(trade["yes_price_dollars"]), size_units(trade["count_fp"])
                for order in self._resting(ticker, side):
                    through = price < order.price if side == "bid" else price > order.price
                    if order.created >= when or not (through or price == order.price):
                        continue
                    ahead = 0 if through else min(order.queue, left)
                    order.queue -= ahead
                    count = _whole(min(order.count - order.filled, left - ahead))
                    if count > 0:
                        left -= count
                        self._fill(order, order.price, count, terms, taker=False, when=when)
                    elif ahead:
                        self._save(order)
            latest = max(seen.values())
            for trade_id in [i for i, w in seen.items() if w < latest - TAPE_OVERLAP]:
                del seen[trade_id]
            self._db.execute("INSERT OR REPLACE INTO tape VALUES (?, ?)", (
                ticker, json.dumps({i: _iso(w) for i, w in seen.items()})))

    def on_book(self, book: OrderBook, terms: FeeTerms, now: datetime | None = None) -> None:
        """Fill a market's resting orders from liquidity displayed at or through them."""
        with self._lock:
            if resting := self._resting(book.ticker):
                with self._saving():
                    for order in resting:
                        self._take(order, book, terms, taker=False,
                                   when=now or datetime.now(UTC))

    def on_market(self, market: dict) -> None:
        """Follow a market's status: cancel resting orders once it stops trading, and
        settle the position once Kalshi has finalized it."""
        ticker = market["ticker"]
        if market["status"] not in STOPPED:
            return
        with self._lock:
            resting = self._resting(ticker)
            paid = settled(market) if self._position(ticker) else None
            if not (resting or paid):
                return
            with self._saving():
                for order in resting:
                    order.status = "canceled"
                    self._save(order)
                if paid:
                    self._db.execute("INSERT OR REPLACE INTO settlements VALUES (?, ?, ?)",
                                     (ticker, paid.value, _iso(paid.time)))
                    self._settlements.append(paid)
                    self._replay = None
