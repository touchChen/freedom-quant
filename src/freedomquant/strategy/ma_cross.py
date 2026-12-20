"""双均线趋势策略(单标的时序):快线上穿慢线持有、下穿空仓.

信号薄封装,撮合约束统一走回放引擎;evaluate 对 params['symbol']
输出当日多空意图,供单票历史评估与组合回放混用。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from freedomquant.strategy.base import Advice, register, validate_advice
from freedomquant.strategy.context import Context


@register
class MaCrossStrategy:
    name = "ma_cross"

    def __init__(self, symbol: str = "600031", fast_window: int = 20, slow_window: int = 60):
        if fast_window < 1 or slow_window < 2 or fast_window >= slow_window:
            raise ValueError("Require 1 <= fast_window < slow_window")
        self.params: dict[str, Any] = {
            "symbol": symbol,
            "fast_window": fast_window,
            "slow_window": slow_window,
        }

    def evaluate(self, ctx: Context) -> Advice:
        advice = Advice(day=ctx.day, meta={"strategy": self.name, "params": self.params})
        symbol = self.params["symbol"]
        history = ctx.history(symbol)
        slow = self.params["slow_window"]
        if len(history) < slow:
            advice.meta["error"] = f"{symbol} 历史不足 {slow} 天"
            return advice
        closes = history["close"]
        fast_ma = closes.rolling(self.params["fast_window"]).mean().iloc[-1]
        slow_ma = closes.rolling(slow).mean().iloc[-1]
        if fast_ma > slow_ma:
            if symbol not in ctx.holdings:
                advice.entries = [
                    {
                        "symbol": symbol,
                        "score": float(fast_ma / slow_ma - 1),
                        "reason": "快线在慢线上方",
                    }
                ]
        elif symbol in ctx.holdings:
            advice.exits = [{"symbol": symbol, "reason": "快线下穿慢线"}]
        return validate_advice(advice)

    def scan(self, ctx: Context, symbols: list[str], top: int = 10) -> list[dict]:
        """全市场扫描:挑出当前快线在慢线上方(多头趋势)的股票,按强度排序。"""
        slow = self.params["slow_window"]
        rows = []
        for symbol in symbols:
            history = ctx.history(symbol)
            if len(history) < slow:
                continue
            closes = history["close"]
            fast_ma = closes.rolling(self.params["fast_window"]).mean().iloc[-1]
            slow_ma = closes.rolling(slow).mean().iloc[-1]
            if pd.isna(fast_ma) or pd.isna(slow_ma) or slow_ma <= 0:
                continue
            if fast_ma > slow_ma:
                rows.append(
                    {
                        "symbol": symbol,
                        "score": float(fast_ma / slow_ma - 1),
                        "reason": f"快线高于慢线 {fast_ma / slow_ma - 1:.1%}",
                    }
                )
        rows.sort(key=lambda item: item["score"], reverse=True)
        return rows[:top]
