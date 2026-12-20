"""动量策略:过去 lookback 个交易日后复权收益排名,买前 N(趋势跟随).

收益用后复权口径(含分红送转),逐股 history 经 Context 预载面板切片,
回放全市场时只查一次库。exclude_recent 跳过最近 N 天(短期反转效应)。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from freedomquant.strategy.base import Advice, register, validate_advice
from freedomquant.strategy.context import Context


@register
class MomentumStrategy:
    name = "momentum"

    def __init__(self, lookback: int = 120, top: int = 5, exclude_recent: int = 20):
        if lookback <= exclude_recent:
            raise ValueError("lookback 必须大于 exclude_recent")
        self.params: dict[str, Any] = {
            "lookback": lookback,
            "top": top,
            "exclude_recent": exclude_recent,
        }

    def evaluate(self, ctx: Context) -> Advice:
        advice = Advice(day=ctx.day, meta={"strategy": self.name, "params": self.params})
        lookback = self.params["lookback"]
        skip = self.params["exclude_recent"]
        held = set(ctx.holdings)
        rows = []
        for symbol in ctx.cross_section()["symbol"].tolist():
            if symbol in held:
                continue
            history = ctx.history(symbol)
            if len(history) < lookback + 1:
                continue
            closes = history["close"]
            end = closes.iloc[-1 - skip]
            start = closes.iloc[-lookback - 1]
            if pd.isna(end) or pd.isna(start) or start <= 0:
                continue
            rows.append({"symbol": symbol, "score": float(end / start - 1)})
        if not rows:
            advice.meta["error"] = "无足够历史的候选"
            return advice
        ranked = pd.DataFrame(rows).sort_values("score", ascending=False)
        advice.entries = [
            {
                "symbol": row.symbol,
                "score": row.score,
                "reason": f"{lookback} 日动量 {row.score:.1%}",
            }
            for row in ranked.head(self.params["top"]).itertuples()
        ]
        return validate_advice(advice)
