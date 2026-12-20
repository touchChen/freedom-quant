"""组合历史回放:策略 Advice → T+1 次日开盘撮合 → 净值与统一指标.

执行语义(与实盘计划对齐,杜绝"收盘看到信号按收盘成交"的前视):

- T 日收盘后基于 ≤T 数据生成 Advice,订单在 **T+1 开盘价** 撮合;
- 停牌(volume=0)或缺开盘价 → 订单作废;买入遇开盘涨停(开盘价较
  昨收涨幅 ≥ 板块阈值-0.1)放弃;卖出遇开盘跌停放弃(近似,日线口径);
- 整手 100 股、费用复用 portfolio.ledger.estimate_fee(最低 5 元+印花税);
- T+1 自然满足:当日开盘买入的仓位,最早次日开盘才能卖;
- 槽位不变式:只有实际成交的清仓才释放槽位,排队中的退出不预分槽位;
- 止损/止盈每日检查(风控层),策略按 rebalance_days 调仓(默认周频);
- 分红除权(dividends=True 时):除权日持有者按每股税前派息入账现金,
  送转扩股并摊薄成本;红利税差异化(≤1 月 20%、1 月~1 年 10%、>1 年免),
  卖出时按持股天数补扣,已实现盈亏含分红净额。期末仍持有的仓位红利税
  递延不扣(与真实账户一致)。

已知局限(与 DESIGN 一致):股票池用期末 universe_asof 近似,存在幸存者
偏差;开盘涨跌停用开盘缺口近似;未建模盘中滑点分布(滑点并入费率)。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd

from freedomquant.backtest.metrics import nav_metrics
from freedomquant.data.store import Store
from freedomquant.portfolio.ledger import estimate_fee
from freedomquant.strategy.base import Strategy
from freedomquant.strategy.breakout import price_limit_pct
from freedomquant.strategy.context import Context

_RAW_COLUMNS = ["date", "open", "close", "volume", "change_pct"]


def dividend_tax_rate(hold_days: int) -> float:
    """A 股差异化红利税:持股 ≤1 月 20%、1 月~1 年 10%、>1 年免征。"""
    if hold_days <= 30:
        return 0.20
    if hold_days <= 365:
        return 0.10
    return 0.0


def _dividend_events(
    store: Store, symbols: list[str], start: str, end: str
) -> dict[str, list[dict]]:
    """区间内已实施分红事件,按代码分组(除权日落在 [start, end])。"""
    frame = store.dividends_asof(end)
    if frame.empty:
        return {}
    frame = frame[frame["symbol"].isin(symbols) & (frame["ex_date"] >= start)]
    events: dict[str, list[dict]] = {}
    for row in frame.to_dict(orient="records"):
        events.setdefault(row["symbol"], []).append(row)
    return events


def _panel(store: Store, symbols: list[str], start: str, end: str, adjust: str) -> dict:
    if not symbols:
        return {}
    frame = store.prices(symbols, start, end, adjust=adjust)
    if frame.empty:
        return {}
    present = ["symbol"] + [column for column in _RAW_COLUMNS if column in frame.columns]
    frame = frame[present]
    return {symbol: part.reset_index(drop=True) for symbol, part in frame.groupby("symbol")}


def _row_at(frame: pd.DataFrame | None, day: str) -> dict | None:
    if frame is None:
        return None
    visible = frame[frame["date"] <= day]
    if visible.empty:
        return None
    row = visible.iloc[-1]
    if row["date"] != day:
        return None
    return row.to_dict()


def _last_close(frame: pd.DataFrame | None, day: str, fallback: float) -> float:
    if frame is None:
        return fallback
    visible = frame[frame["date"] <= day]
    if visible.empty:
        return fallback
    return float(visible.iloc[-1]["close"])


def replay(
    store: Store,
    strategy: Strategy,
    *,
    start: str,
    end: str,
    cash: float = 100000.0,
    max_positions: int = 5,
    stop_loss: float = 0.08,
    take_profit: float = 0.20,
    rebalance_days: int = 5,
    universe: list[str] | None = None,
    benchmark: str | None = None,
    dividends: bool = True,
    progress: Any = None,
) -> dict[str, Any]:
    """回放区间 [start, end] 的交易日,返回净值/回合/指标/配置留痕。"""
    days = store.trading_days(start, end)
    if not days:
        raise ValueError("交易日历为空或区间无交易日,请先 quant ingest calendar")
    if rebalance_days < 1:
        raise ValueError("rebalance_days 必须 ≥ 1")
    if universe is None:
        if strategy.name == "ma_cross":
            universe = [strategy.params["symbol"]]
        else:
            universe = store.universe_asof(end)
    symbols = sorted(set(universe) | ({benchmark} if benchmark else set()))
    buffer_start = (date.fromisoformat(start) - timedelta(days=400)).isoformat()
    raw_panel = _panel(store, symbols, start, end, "raw")
    hfq_panel = _panel(store, symbols, buffer_start, end, "hfq")
    dividend_events = _dividend_events(store, symbols, start, end) if dividends else {}

    cash_left = float(cash)
    positions: dict[str, dict] = {}
    pending: list[dict] = []
    round_trips: list[dict] = []
    nav_rows: list[dict] = []
    dividend_rows: list[dict] = []
    dividend_income = 0.0
    dividend_tax_total = 0.0
    buy_amount_total = 0.0
    advice_count = 0

    for index, day in enumerate(days):
        # 0) 除权除息:登记日收盘持有者享分红,先于开盘撮合入账;
        #    当日开盘卖出的仓位仍享分红,当日开盘买入的不享
        for symbol, position in positions.items():
            for event in dividend_events.get(symbol, []):
                if event["ex_date"] != day:
                    continue
                dps = float(event.get("cash_dividend_per_share") or 0.0)
                gross = position["shares"] * dps
                if gross > 0:
                    cash_left += gross
                    position["dividend_gross"] += gross
                    dividend_income += gross
                ratio = float(event.get("bonus_shares") or 0.0) + float(
                    event.get("transfer_shares") or 0.0
                )
                if ratio > 0:
                    new_shares = int(round(position["shares"] * (1 + ratio)))
                    position["cost_price"] = (
                        position["cost_price"] * position["shares"] / new_shares
                    )
                    position["shares"] = new_shares
                dividend_rows.append(
                    {
                        "date": day,
                        "symbol": symbol,
                        "shares": position["shares"],
                        "dps": dps,
                        "cash": round(gross, 2),
                        "bonus_transfer_ratio": ratio,
                    }
                )

        # 1) 次日开盘撮合昨日订单
        still_pending: list[dict] = []
        for order in pending:
            symbol = order["symbol"]
            row = _row_at(raw_panel.get(symbol), day)
            if row is None or row.get("volume") == 0 or pd.isna(row.get("open")):
                continue
            open_price = float(row["open"])
            prev = _last_close(raw_panel.get(symbol), days[index - 1] if index else day, open_price)
            gap = open_price / prev - 1 if prev > 0 else 0.0
            limit = price_limit_pct(symbol) / 100
            if order["side"] == "buy":
                if gap >= limit - 0.001:
                    continue
                slots = max_positions - len(positions)
                if slots <= 0 or symbol in positions:
                    continue
                budget = cash_left / slots
                shares = int(budget // (open_price * 100)) * 100
                if shares <= 0:
                    continue
                amount = shares * open_price
                fee = estimate_fee(amount, "buy")
                if amount + fee > cash_left:
                    continue
                cash_left -= amount + fee
                buy_amount_total += amount
                positions[symbol] = {
                    "shares": shares,
                    "cost_price": open_price,
                    "buy_day": day,
                    "buy_fee": fee,
                    "dividend_gross": 0.0,
                }
            else:
                position = positions.get(symbol)
                if position is None or position["buy_day"] == day:
                    continue
                if gap <= -(limit - 0.001):
                    still_pending.append(order)
                    continue
                amount = position["shares"] * open_price
                fee = estimate_fee(amount, "sell")
                hold_days = (
                    date.fromisoformat(day) - date.fromisoformat(position["buy_day"])
                ).days
                div_tax = round(position["dividend_gross"] * dividend_tax_rate(hold_days), 2)
                cash_left += amount - fee - div_tax
                dividend_tax_total += div_tax
                pnl = (
                    amount - fee - position["shares"] * position["cost_price"] - position["buy_fee"]
                    + position["dividend_gross"] - div_tax
                )
                round_trips.append(
                    {
                        "symbol": symbol,
                        "buy_day": position["buy_day"],
                        "sell_day": day,
                        "shares": position["shares"],
                        "buy_price": position["cost_price"],
                        "sell_price": open_price,
                        "pnl": round(pnl, 2),
                        "dividend": round(position["dividend_gross"], 2),
                        "dividend_tax": div_tax,
                        "hold_days": index - days.index(position["buy_day"]),
                    }
                )
                del positions[symbol]
        pending = still_pending

        # 2) 收盘估值 + 风控退出排队
        market_value = 0.0
        for symbol, position in positions.items():
            close = _last_close(raw_panel.get(symbol), day, position["cost_price"])
            market_value += position["shares"] * close
            pnl_pct = close / position["cost_price"] - 1
            queued = any(item["symbol"] == symbol and item["side"] == "sell" for item in pending)
            if not queued and (pnl_pct <= -stop_loss or pnl_pct >= take_profit):
                reason = "止损" if pnl_pct <= -stop_loss else "止盈"
                pending.append({"side": "sell", "symbol": symbol, "reason": reason})

        # 3) 策略调仓(周频默认),Advice → 次日订单
        if index % rebalance_days == 0:
            ctx = Context(
                store, day, holdings=tuple(positions), hfq_panel=hfq_panel, raw_panel=raw_panel
            )
            advice = strategy.evaluate(ctx)
            advice_count += 1
            held = set(positions)
            for item in advice.exits:
                if item["symbol"] in held and not any(
                    order["symbol"] == item["symbol"] and order["side"] == "sell"
                    for order in pending
                ):
                    pending.append(
                        {"side": "sell", "symbol": item["symbol"], "reason": item["reason"]}
                    )
            slots = max_positions - len(positions)
            for item in advice.entries:
                if slots <= 0:
                    break
                symbol = item["symbol"]
                if symbol in held or any(
                    order["symbol"] == symbol and order["side"] == "buy" for order in pending
                ):
                    continue
                pending.append({"side": "buy", "symbol": symbol, "reason": item.get("reason", "")})
                slots -= 1

        nav_rows.append(
            {
                "date": day,
                "nav": round(cash_left + market_value, 2),
                "cash": round(cash_left, 2),
                "positions": len(positions),
            }
        )
        if progress is not None:
            progress(index + 1, len(days))

    nav_frame = pd.DataFrame(nav_rows)
    nav = nav_frame["nav"]
    metrics = nav_metrics(nav)
    trades = pd.DataFrame(round_trips)
    if not trades.empty:
        metrics["win_rate"] = float((trades["pnl"] > 0).mean())
        metrics["avg_hold_days"] = float(trades["hold_days"].mean())
    else:
        metrics["win_rate"] = float("nan")
        metrics["avg_hold_days"] = float("nan")
    metrics["round_trips"] = len(trades)
    metrics["dividend_income"] = round(dividend_income, 2)
    metrics["dividend_tax"] = round(dividend_tax_total, 2)
    years = len(days) / 252
    metrics["turnover"] = (
        float(buy_amount_total / nav.mean() / years) if years > 0 else float("nan")
    )
    if benchmark:
        bench_frame = raw_panel.get(benchmark)
        if bench_frame is not None and not bench_frame.empty:
            bench = bench_frame.set_index("date")["close"].reindex(days).ffill().bfill()
            bench_nav = bench / bench.iloc[0]
            metrics["benchmark_return"] = float(bench_nav.iloc[-1] - 1)
            metrics["excess_return"] = metrics["total_return"] - metrics["benchmark_return"]
            nav_frame["benchmark_nav"] = (bench_nav * cash).round(2).to_numpy()
    return {
        "strategy": strategy.name,
        "params": strategy.params,
        "start": start,
        "end": end,
        "universe_size": len(symbols),
        "advice_count": advice_count,
        "nav": nav_frame,
        "trades": trades,
        "dividends": pd.DataFrame(dividend_rows),
        "metrics": metrics,
    }
