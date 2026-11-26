from __future__ import annotations

import pandas as pd


def run_moving_average_backtest(
    prices: pd.DataFrame, *, fast_window: int = 20, slow_window: int = 60
) -> pd.DataFrame:
    """Illustrative long/cash moving-average backtest.

    Requires date and close columns. Signals are shifted one day to avoid
    same-close look-ahead. Fees, slippage, suspensions, price limits and
    corporate actions are not modeled.
    """
    if fast_window < 1 or slow_window < 2 or fast_window >= slow_window:
        raise ValueError("Require 1 <= fast_window < slow_window")
    missing = {"date", "close"} - set(prices.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")

    result = prices[["date", "close"]].copy()
    result["date"] = pd.to_datetime(result["date"])
    result["close"] = pd.to_numeric(result["close"], errors="coerce")
    result = result.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
    result["fast_ma"] = result["close"].rolling(fast_window, min_periods=fast_window).mean()
    result["slow_ma"] = result["close"].rolling(slow_window, min_periods=slow_window).mean()
    result["signal"] = (result["fast_ma"] > result["slow_ma"]).astype(float)
    result["position"] = result["signal"].shift(1).fillna(0.0)
    result["daily_return"] = result["close"].pct_change().fillna(0.0)
    result["strategy_return"] = result["position"] * result["daily_return"]
    result["benchmark_equity"] = (1 + result["daily_return"]).cumprod()
    result["strategy_equity"] = (1 + result["strategy_return"]).cumprod()
    return result
