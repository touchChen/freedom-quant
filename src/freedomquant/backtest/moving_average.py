"""双均线策略:信号生成薄封装,交易约束统一走 backtest.engine.

执行语义(T+1、成本、涨跌停/停牌)见 engine 模块文档;本文件只保留
均线信号本身,确保策略逻辑与撮合逻辑解耦、可被其他策略复用同一引擎。
"""

from __future__ import annotations

import pandas as pd

from freedomquant.backtest.engine import prepare_prices, simulate


def run_moving_average_backtest(
    prices: pd.DataFrame,
    *,
    fast_window: int = 20,
    slow_window: int = 60,
    commission_rate: float = 0.0,
    stamp_duty_rate: float = 0.0,
    slippage_rate: float = 0.0,
    price_limit_pct: float | None = None,
) -> pd.DataFrame:
    """Long/cash moving-average backtest with optional A-share trading frictions.

    Requires date and close; the position derived from the MA cross executes the
    same day at close but only starts earning the next day (no same-close
    look-ahead). Suspension, price-limit and cost semantics are documented in
    ``backtest.engine.simulate``; defaults (zero costs, no limit) reproduce the
    frictionless model. Delisting and survivorship bias are still not modeled.
    """
    if fast_window < 1 or slow_window < 2 or fast_window >= slow_window:
        raise ValueError("Require 1 <= fast_window < slow_window")

    frame = prepare_prices(prices)
    frame["fast_ma"] = frame["close"].rolling(fast_window, min_periods=fast_window).mean()
    frame["slow_ma"] = frame["close"].rolling(slow_window, min_periods=slow_window).mean()
    signal = (frame["fast_ma"] > frame["slow_ma"]).astype(float)

    result = simulate(
        frame,
        signal,
        commission_rate=commission_rate,
        stamp_duty_rate=stamp_duty_rate,
        slippage_rate=slippage_rate,
        price_limit_pct=price_limit_pct,
    )
    ordered = [
        "date",
        "close",
        "fast_ma",
        "slow_ma",
        "signal",
        "trade",
        "cost",
        "position",
        "daily_return",
        "strategy_return",
        "benchmark_equity",
        "strategy_equity",
    ]
    return result[ordered]
