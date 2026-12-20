"""因子排名策略:财务横截面多因子加权打分,买前 N、卖评分偏弱的持仓.

与实盘计划同源(composite_score + 评分偏弱规则),参数即研究变量:
weights 因子权重(负权重越小越好)、top 买入名额、neutralize 行业中性化、
quality_sell_pct 持仓排名后 X 比例提示换仓(None 关闭)。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from freedomquant.analysis.factors import composite_score
from freedomquant.strategy.base import Advice, register, validate_advice
from freedomquant.strategy.context import Context


@register
class FactorRankStrategy:
    name = "factor_rank"

    def __init__(
        self,
        weights: dict[str, float] | None = None,
        top: int = 5,
        neutralize: bool = True,
        quality_sell_pct: float | None = 0.5,
    ):
        self.params: dict[str, Any] = {
            "weights": weights or {"roe": 0.6, "revenue_yoy": 0.4},
            "top": top,
            "neutralize": neutralize,
            "quality_sell_pct": quality_sell_pct,
        }

    def evaluate(self, ctx: Context) -> Advice:
        frame = ctx.cross_section()
        advice = Advice(day=ctx.day, meta={"strategy": self.name, "params": self.params})
        if frame.empty or "close" not in frame.columns:
            advice.meta["error"] = "横截面为空或缺少收盘价"
            return advice
        weights = self.params["weights"]
        missing = set(weights) - set(frame.columns)
        if missing:
            advice.meta["error"] = f"缺少因子列: {sorted(missing)}"
            return advice
        industry_column = "industry" if self.params["neutralize"] else None
        if industry_column and industry_column not in frame.columns:
            industry_column = None
        scored = composite_score(frame, weights, industry_column=industry_column)
        held = set(ctx.holdings)
        entries = []
        for row in scored.to_dict(orient="records"):
            if len(entries) >= self.params["top"]:
                break
            if row["symbol"] in held or pd.isna(row.get("score")) or pd.isna(row.get("close")):
                continue
            entries.append(
                {
                    "symbol": row["symbol"],
                    "score": float(row["score"]),
                    "reason": f"因子排名第 {int(row['rank'])}",
                }
            )
        exits = []
        pct = self.params["quality_sell_pct"]
        if pct is not None and held:
            total = len(scored)
            for row in scored.to_dict(orient="records"):
                if row["symbol"] not in held or pd.isna(row.get("score")):
                    continue
                rank = int(row["rank"])
                if rank / total > 1 - pct:
                    exits.append(
                        {
                            "symbol": row["symbol"],
                            "reason": f"策略评分偏弱(排名 {rank}/{total},处于后 {pct:.0%})",
                        }
                    )
        advice.entries = entries
        advice.exits = exits
        return validate_advice(advice)
