"""每日决策计划:基于台账与最新价格,给出卖出建议与买入候选.

卖出规则:止损/止盈(按浮盈亏比例),以及可选的"评分偏弱"卖出——持仓在
候选横截面中按同一套因子权重打分,排名落入后 quality_sell_pct 比例时提示
换仓;均受 T+1 约束。买入建议:候选横截面经 composite_score 打分排序,
剔除已持有,按剩余仓位槽位与现金预算向下取整到整手。
产出是建议而非自动下单,实际成交由用户手动录入台账。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from freedomquant.analysis.factors import composite_score
from freedomquant.portfolio.ledger import Ledger, estimate_fee
from freedomquant.portfolio.tracker import portfolio_snapshot


def generate_plan(
    ledger: Ledger,
    prices: pd.DataFrame,
    candidates: pd.DataFrame | None = None,
    *,
    weights: dict[str, float] | None = None,
    max_positions: int = 5,
    stop_loss: float = 0.08,
    take_profit: float = 0.20,
    industry_column: str = "industry",
    neutralize: bool = True,
    plan_day: str | None = None,
    quality_sell_pct: float | None = None,
) -> dict:
    plan_day = plan_day or date.today().isoformat()
    holdings = pd.DataFrame(ledger.positions, columns=["symbol", "shares", "cost_price"])
    snapshot = portfolio_snapshot(holdings, prices) if not holdings.empty else pd.DataFrame()

    sells = []
    proceeds = 0.0
    for row in snapshot.to_dict(orient="records"):
        symbol = row["symbol"]
        pnl_pct = row["pnl_pct"]
        reason = None
        if pd.notna(pnl_pct) and pnl_pct <= -stop_loss:
            reason = f"止损(浮亏 {pnl_pct:.1%} <= -{stop_loss:.0%})"
        elif pd.notna(pnl_pct) and pnl_pct >= take_profit:
            reason = f"止盈(浮盈 {pnl_pct:.1%} >= {take_profit:.0%})"
        if reason is None:
            continue
        available = ledger.available_shares(symbol, plan_day)
        if available <= 0:
            sells.append({"symbol": symbol, "shares": 0, "reason": reason + ",T+1 锁定暂不可卖"})
            continue
        amount = available * row["close"]
        proceeds += amount - estimate_fee(amount, "sell")
        sells.append(
            {"symbol": symbol, "shares": available, "price": row["close"], "reason": reason}
        )

    # 评分偏弱卖出:持仓与全市场候选用同一套权重打分,排名靠后提示换仓。
    # 持仓不在横截面内或因子缺失(score 为 NaN)时无法评判,不做评分卖出。
    if quality_sell_pct is not None and candidates is not None and weights:
        if not 0 < quality_sell_pct <= 1:
            raise ValueError("quality_sell_pct 需在 (0, 1] 区间,如 0.5 表示排名后 50% 提示卖出")
        ranked = composite_score(
            candidates, weights, industry_column=industry_column if neutralize else None
        )
        total = len(ranked)
        by_symbol = {row["symbol"]: row for row in ranked.to_dict(orient="records")}
        flagged = {item["symbol"] for item in sells}
        for row in snapshot.to_dict(orient="records"):
            symbol = row["symbol"]
            if symbol in flagged:
                continue
            info = by_symbol.get(symbol)
            if info is None or pd.isna(info.get("score")):
                continue
            rank = int(info["rank"])
            if rank / total <= 1 - quality_sell_pct:
                continue
            reason = f"策略评分偏弱(排名 {rank}/{total},处于后 {quality_sell_pct:.0%})"
            available = ledger.available_shares(symbol, plan_day)
            if available <= 0:
                sells.append(
                    {"symbol": symbol, "shares": 0, "reason": reason + ",T+1 锁定暂不可卖"}
                )
                continue
            amount = available * row["close"]
            proceeds += amount - estimate_fee(amount, "sell")
            sells.append(
                {"symbol": symbol, "shares": available, "price": row["close"], "reason": reason}
            )

    buys = []
    held = {p["symbol"] for p in ledger.positions}
    exiting = {s["symbol"] for s in sells if s["shares"] > 0}
    slots = max_positions - (len(ledger.positions) - len(exiting))
    if candidates is not None and weights and slots > 0:
        if "close" not in candidates.columns:
            raise ValueError("候选横截面需包含 close 列用于整手预算计算")
        pool = candidates[~candidates["symbol"].isin(held - exiting)].copy()
        scored = composite_score(
            pool, weights, industry_column=industry_column if neutralize else None
        )
        budget = (ledger.cash + proceeds) / slots
        for row in scored.to_dict(orient="records"):
            if len(buys) >= slots:
                break
            if pd.isna(row.get("score")):
                continue
            price = row.get("close")
            if pd.isna(price) or price <= 0 or price * 100 > budget:
                continue
            shares = int(budget // (price * 100)) * 100
            if shares <= 0:
                continue
            amount = shares * price
            buys.append(
                {
                    "symbol": row["symbol"],
                    "shares": shares,
                    "price": price,
                    "est_cost": round(amount + estimate_fee(amount, "buy"), 2),
                    "score": row.get("score"),
                }
            )

    spend = sum(b["est_cost"] for b in buys)
    return {
        "plan_day": plan_day,
        "snapshot": snapshot,
        "sells": sells,
        "buys": buys,
        "cash_before": round(ledger.cash, 2),
        "cash_after_estimate": round(ledger.cash + proceeds - spend, 2),
        "slots": max(slots, 0),
    }
