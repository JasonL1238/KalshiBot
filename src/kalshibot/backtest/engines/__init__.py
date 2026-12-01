"""Tier 2: third-party engines fill the same taker intents their own way (model
uncertainty). Each returns (fills as `fills.FILL_COLUMNS`, the engine's own PnL)."""

from __future__ import annotations

import pandas as pd

from kalshibot.backtest.fills import FILL_COLUMNS


def no_fills() -> tuple[pd.DataFrame, pd.DataFrame]:
    """What a Tier-2 engine returns when nothing can fill: (fills, engine PnL), empty."""
    return pd.DataFrame(columns=FILL_COLUMNS), pd.DataFrame(columns=["ticker", "pnl"])


def tape_order(trades: pd.DataFrame) -> pd.DataFrame:
    """`trades` in the order the Tier-2 engines read them (docs/BACKTESTING.md, Fill models)."""
    return trades.sort_values(["created_time", "trade_id"])
