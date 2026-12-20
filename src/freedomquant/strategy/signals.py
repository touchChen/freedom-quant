"""短线信号日志的落盘与事后跟踪(paper tracking).

工作流:`quant scan --record` 把每日榜单追加进信号日志(一行一个信号),
`quant track` 读取日志,用与 scan 完全相同的退出规则(strategy.exit_index)
推算每个信号的离场日,再用后续日线补全实现收益,按月汇总胜率。

口径说明(有意简化,这是"信号质量跟踪"而非撮合回测):

- 以信号日收盘价入场,单笔净收益 = 毛收益 - 固定费率合计
  (双边佣金+滑点、卖出印花税),不复现停牌/涨跌停的成交阻断——
  真实成交只会更差不会更好,精确口径请用 quant replay;
- 信号状态:completed(离场日已到)/ holding(仍在持有期)/
  missing_data(取数失败或日线中找不到信号日,常见于信号日停牌);
- 同一标的多日重复入选按独立信号计,样本会相关,月度胜率只是体检指标。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from freedomquant.analysis.technical import add_daily_indicators
from freedomquant.backtest.engine import prepare_prices
from freedomquant.strategy.breakout import exit_index


def append_signals(log_path, report: pd.DataFrame, scan_date: str) -> pd.DataFrame:
    """把当日榜单追加进日志 CSV;同日重跑覆盖当日记录(榜单以最新一次为准)."""
    entry = report.copy()
    entry.insert(0, "scan_date", scan_date)
    entry["symbol"] = entry["symbol"].astype(str)
    combined = entry
    if log_path.exists():
        try:
            existing = pd.read_csv(log_path, dtype={"symbol": str})
        except Exception:
            existing = None
        if existing is not None and not existing.empty:
            existing = existing[existing["scan_date"].astype(str) != scan_date]
            combined = pd.concat([existing, entry], ignore_index=True)
    combined = combined.sort_values(["scan_date", "symbol"], ignore_index=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    combined.to_csv(log_path, index=False, encoding="utf-8-sig")
    return combined


def evaluate_signals(
    log: pd.DataFrame,
    load_daily,
    *,
    hold_days: int = 5,
    atr_mult: float = 2.0,
    fee_load: float = 0.0,
    max_symbols: int = 0,
) -> pd.DataFrame:
    """逐信号推算离场并给出实现收益;``load_daily(symbol) -> 日线DataFrame``.

    每个标的只调用一次取数(整段区间一次拉全),max_symbols>0 时按日志
    首次出现顺序截断标的数,便于限流环境下分批跟踪。
    """
    if {"scan_date", "symbol"} - set(log.columns):
        raise ValueError("signal log must contain scan_date and symbol columns")
    symbols = list(dict.fromkeys(log["symbol"].astype(str)))
    if max_symbols > 0:
        symbols = symbols[:max_symbols]
    rows: list[dict] = []
    for symbol in symbols:
        signals = log[log["symbol"].astype(str) == symbol]
        try:
            frame = prepare_prices(load_daily(symbol))
        except Exception:
            frame = pd.DataFrame()
        if frame.empty:
            for signal in signals.itertuples(index=False):
                rows.append(
                    {
                        "scan_date": signal.scan_date,
                        "symbol": symbol,
                        "status": "missing_data",
                    }
                )
            continue
        frame = add_daily_indicators(frame)
        date_keys = frame["date"].dt.strftime("%Y-%m-%d").tolist()
        positions = {key: index for index, key in enumerate(date_keys)}
        close = frame["close"].to_numpy()
        atr_values = frame["atr14"].to_numpy()
        n = len(frame)
        for signal in signals.itertuples(index=False):
            scan_key = str(signal.scan_date)[:10]
            record = {
                "scan_date": scan_key,
                "symbol": symbol,
                "name": getattr(signal, "name", ""),
            }
            entry = positions.get(scan_key)
            if entry is None:
                record["status"] = "missing_data"
                rows.append(record)
                continue
            exit_day = exit_index(
                close, atr_values, entry, hold_days=hold_days, atr_mult=atr_mult, n=n
            )
            entry_close = float(close[entry])
            record["entry_close"] = entry_close
            record["stop_hit"] = bool(exit_day < entry + hold_days)
            if exit_day >= n:
                record["status"] = "holding"
                record["holding_days"] = n - 1 - entry
                record["unrealized_return"] = (
                    float(close[n - 1]) / entry_close - 1 if entry_close else np.nan
                )
            else:
                record["status"] = "completed"
                record["exit_date"] = date_keys[exit_day]
                record["holding_days"] = exit_day - entry
                gross = float(close[exit_day]) / entry_close - 1 if entry_close else np.nan
                record["gross_return"] = gross
                record["net_return"] = gross - fee_load if pd.notna(gross) else np.nan
            rows.append(record)
    return pd.DataFrame(rows)


def summarize(results: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """返回(按信号月份聚合的体检表, 总体指标 dict).

    只统计 completed 样本;holding/missing_data 计入总体计数以便发现数据缺口。
    """
    overall = {
        "total": len(results),
        "completed": 0,
        "holding": 0,
        "missing_data": 0,
    }
    if not results.empty:
        counts = results["status"].value_counts()
        for key in ("completed", "holding", "missing_data"):
            overall[key] = int(counts.get(key, 0))
    done = results[results["status"] == "completed"].copy() if not results.empty else results
    if done.empty or "net_return" not in done.columns:
        overall.update(win_rate=np.nan, avg_net=np.nan, median_net=np.nan, avg_holding=np.nan)
        return pd.DataFrame(), overall
    done["month"] = done["scan_date"].astype(str).str.slice(0, 7)
    grouped = (
        done.groupby("month")
        .agg(
            n=("net_return", "size"),
            win_rate=("net_return", lambda s: float((s > 0).mean())),
            avg_net=("net_return", "mean"),
            avg_gross=("gross_return", "mean"),
            avg_holding=("holding_days", "mean"),
        )
        .reset_index()
    )
    overall.update(
        win_rate=float((done["net_return"] > 0).mean()),
        avg_net=float(done["net_return"].mean()),
        median_net=float(done["net_return"].median()),
        avg_holding=float(done["holding_days"].mean()),
    )
    return grouped, overall
