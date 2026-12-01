"""Tier-1 evaluation of one strategy configuration on one window: the steps the runner
(`run.py`) composes, which records every result in the ledger. Nothing here records
anything, so only `run.py` (and tests) may call it.

A decision counts only if it falls in its window less one maximum holding period
(`Strategy.max_hold`) at each end, and its market's as-listed latest expiration is at
most `max_hold` after it (docs/BACKTESTING.md, Research calendar). Fills are Tier 1
(`fills.py`), priced by `settle.py` net of the fee rate at a direct member's precision.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any, NamedTuple

import pandas as pd

from kalshibot.backtest import fills, ledger, settle
from kalshibot.backtest.load import Loader
from kalshibot.kalshi.fees import DIRECT_MEMBER
from kalshibot.strategies.base import INTENT_COLUMNS, Strategy

# Decisions are evaluated a calendar month at a time (a pandas frequency of whole days or
# longer, so parts are cut at UTC midnights)
CHUNK = "MS"


class _Until:
    """What a strategy deciding before `until` sees: the loader's data up to then."""

    def __init__(self, loader: Loader, until: datetime):
        self._loader, self._until = loader, until

    def trades(self, start: datetime, end: datetime):
        return self._loader.trades(start, min(end, self._until))

    def markets(self, as_of: datetime):
        return self._loader.markets(min(as_of, self._until))


def check(strategy: Strategy, loader: Loader) -> None:
    """Refuse before any work: no ledger to record in, a loader for another family, or an
    order that can fill past max_hold (each part's fill tape ends max_hold later)."""
    ledger.ledger_dir()
    if loader.family != strategy.family:
        raise ValueError(f"the loader reads for {loader.family!r}, not {strategy.family!r}")
    for name, config in strategy.configs().items():
        reach = fills.reach(config["horizon"] if config.get("maker") else None)
        if reach > strategy.max_hold:
            raise ValueError(f"{strategy.family} {name!r}: an order can fill {reach} after "
                             "its decision, past max_hold")


class Evaluated(NamedTuple):
    """A configuration's Tier-1 evaluation on a window, read before any outcome."""

    fills: pd.DataFrame  # as `_fill` gives them
    outside_hold: int  # intents the holding rule dropped
    digest: dict  # the intents' `Digest`
    intents: pd.DataFrame | None  # the intents themselves, if asked for


def evaluate(strategy: Strategy, loader: Loader, config: dict[str, Any], start: datetime,
             end: datetime, *, keep: bool = False) -> Evaluated:
    """Tier-1 fills of the configuration's intents decided in [start + max_hold,
    end − max_hold) on markets whose as-listed latest expiration is at most max_hold
    later; how many intents in that span the latter rule dropped.

    A `CHUNK` at a time, cut at UTC midnights, so memory holds one part's intents: the
    strategy decides each part seeing nothing after it (`Strategy.intents` splits there),
    each part's intent ids follow the last part's, and its fills come from the tape up to
    max_hold after it (no fill comes later: `check`)."""
    hold, family = strategy.max_hold, strategy.family
    first, last = start + hold, end - hold
    cuts = [c for c in pd.date_range(pd.Timestamp(first).floor("D"), last, freq=CHUNK)
            if first < c < last]
    digest, filled, kept, outside, offset = Digest(), [], [], 0, 0
    bids = pd.DataFrame(columns=INTENT_COLUMNS)  # each contract's latest bid so far
    for a, b in pairwise([first, *(c.to_pydatetime() for c in cuts), last]):
        intents = _checked(strategy.intents(_Until(loader, b), a, b, config), family, a, b)
        t = intents["decision_time"]
        intents["intent_id"] += offset
        offset = int(intents["intent_id"].max()) + 1 if len(intents) else offset
        if config.get("maker") and len(intents):
            bids = resting(pd.concat([bids, intents]) if len(bids) else intents,
                           config["horizon"], family)
        latest = loader.markets(last).project("ticker, latest_expiration_time").join(
            loader.con.from_df(intents[["ticker"]].drop_duplicates()), "ticker").df(
            ).set_index("ticker")["latest_expiration_time"]
        anchored = (intents["ticker"].map(latest) - t <= hold).to_numpy()
        outside += int((~anchored).sum())
        intents = intents[anchored].reset_index(drop=True)
        digest.add(intents)
        filled.append(_fill(loader, intents, config, a, b + hold))
        if keep:
            kept.append(intents)
    return Evaluated(pd.concat([f for f in filled if len(f)] or filled[:1], ignore_index=True),
                      outside, digest.value(), pd.concat(kept, ignore_index=True) if keep else None)


def _checked(intents: pd.DataFrame, family: str, start: datetime, end: datetime
             ) -> pd.DataFrame:
    """A strategy's intents for [start, end), cast to the intent schema's types; refused
    unless they keep its contract (`Strategy.intents`)."""
    if list(intents.columns) != INTENT_COLUMNS:
        raise ValueError(f"{family} intents need columns {INTENT_COLUMNS}")
    ids = pd.to_numeric(intents["intent_id"], errors="coerce")
    if ids.isna().any() or (ids < 0).any() or (ids % 1 != 0).any() or ids.duplicated().any():
        raise ValueError(f"{family} intents need unique, non-negative integer intent ids")
    intents = intents.astype({"intent_id": "int64", "ticker": str, "side": str,
                              "count": "int64", "limit": "float64",
                              "decision_time": "datetime64[ns, UTC]"})
    t = intents["decision_time"]
    if not ((t >= start) & (t < end)).all():
        raise ValueError(f"{family} intents decided outside the window [{start}, {end})")
    return intents


def resting(intents: pd.DataFrame, horizon: timedelta, family: str) -> pd.DataFrame:
    """Refuse maker intents Tier 1 can't fill as one trader's: a bid without a limit, or
    two bids for one contract within `horizon` (each would take its share of the same
    sweep). Returns each contract's latest bid."""
    ordered = intents.sort_values("decision_time")
    gaps = ordered.groupby(["ticker", "side"])["decision_time"]
    if intents["limit"].isna().any() or (gaps.diff() < horizon).any():
        raise ValueError(f"{family} maker intents need a limit, and at most one bid per "
                         "contract resting at a time")
    return ordered.groupby(["ticker", "side"]).tail(1)


def _fill(loader: Loader, intents: pd.DataFrame, config: dict[str, Any], start: datetime,
          end: datetime) -> pd.DataFrame:
    """Tier-1 fills of `intents`, each with the time the null prices it at (`priced_at`):
    a taker's decision, a maker's fill (BACKTESTING, Prices). The fill rules run in the
    loader's DuckDB, on the tape of the markets traded only, in [start, end)."""
    con = loader.con
    con.register("run_intents", intents)
    loader.trades(start, end).join(con.from_df(intents[["ticker"]].drop_duplicates()),
                                   "ticker").create_view("run_trades", replace=True)
    if config.get("maker"):
        out = fills.maker_fills(con, "run_intents", "run_trades",
                                horizon=config["horizon"]).df()
        priced_at = out["fill_time"]
    else:
        out = fills.taker_fills(con, "run_intents", "run_trades").df()
        priced_at = out["intent_id"].map(intents.set_index("intent_id")["decision_time"])
    return out.assign(priced_at=priced_at).sort_values(["intent_id", "fill_time"],
                                                       ignore_index=True)


def known_markets(loader: Loader, tickers: pd.Series, end: datetime,
                  outcomes: bool = True) -> pd.DataFrame:
    """ticker, series_ticker, category and outcome columns of `tickers` as known at `end`.
    Without `outcomes`, every market reads as unsettled."""
    known = ("result, settlement_value, settlement_ts" if outcomes else
             "NULL::VARCHAR AS result, NULL::BIGINT AS settlement_value, "
             "NULL::TIMESTAMPTZ AS settlement_ts")
    return loader.markets(end).project(f"ticker, series_ticker, category, {known}").join(
        loader.con.from_df(pd.DataFrame({"ticker": pd.unique(tickers)})), "ticker").df()


def priced(filled: pd.DataFrame, markets: pd.DataFrame, schedule, end: datetime
           ) -> pd.DataFrame:
    """`settle.settle` of fills net of the fee rate itself; `pnl_cent_rounded` is the PnL
    with each fill's fee rounded up to a cent as the regime may have (order size decides
    which a trader pays, and tiny fills pay the cent)."""
    series = markets.set_index("ticker")["series_ticker"].get
    out = settle.settle(filled, markets, series, schedule, end, DIRECT_MEMBER,
                        rounding="balance")
    rounded = settle.settle(filled, markets, series, schedule, end, DIRECT_MEMBER)
    return out.assign(pnl_cent_rounded=rounded["pnl"].to_numpy())


def positions(loader: Loader, filled: pd.DataFrame, end: datetime,
              outcomes: bool = True) -> pd.DataFrame:
    """`priced` fills in a window ending at `end`, as known then. Without `outcomes`, a
    dry run that reads no result."""
    return priced(filled, known_markets(loader, filled["ticker"], end, outcomes),
                  loader.fee_schedule(), end)


class Digest:
    """What identifies a set of intents: how many, and a SHA-256 of their rows as one
    JSON array in intent-id order, fed in parts (the bytes of the whole set at once)."""

    def __init__(self) -> None:
        self._sha, self._count = hashlib.sha256(b"["), 0

    def add(self, intents: pd.DataFrame) -> None:
        """Intents whose ids all follow those added before."""
        if len(intents):
            rows = intents.sort_values("intent_id").to_json(
                orient="values", date_format="iso", date_unit="ns")[1:-1]
            self._sha.update((("," if self._count else "") + rows).encode())
            self._count += len(intents)

    def value(self) -> dict:
        sha = self._sha.copy()
        sha.update(b"]")
        return {"count": self._count, "sha256": sha.hexdigest()}

