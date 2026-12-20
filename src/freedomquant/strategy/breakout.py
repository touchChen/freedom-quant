"""短线动量突破策略:两段漏斗,当日榜单与历史回放共用同一套规则.

设计动机(免费日线接口 + 限流现实):

- 第一段 ``coarse_filter``:对东财全市场现货快照(单次请求,约 5000 只)
  做流动性/涨幅/市值条件粗筛,把候选池收缩到几十只;
- 第二段 ``generate_signals``:逐只拉近约 80 个交易日日线,确认
  "20 日新高突破 + 放量 + 均线多头"三个条件;
- 退出规则:固定持有 ``hold_days`` 天,或跌破"入场收盘 - atr_mult × ATR"止损
  先触发者离场;生成的 0/1 目标仓位序列可直接喂
  ``backtest.engine.simulate``,继承 T+1/成本/涨跌停/停牌约束。

单位口径:快照与日线的 change_pct / turnover_rate 均为百分数,
total_mv 为元。参数默认值即研究用基准配置,不建议未做样本外验证就调整。

已知局限:快照只反映"当前"交易日,盘中运行时日线最后一根可能未完成,
信号按最新收盘确认;ST 风险、退市整理、北交所(默认剔除)另议。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from freedomquant.analysis.technical import add_daily_indicators
from freedomquant.backtest.engine import prepare_prices

# 各板块日内涨跌幅限制(百分数):用于回放时推断涨跌停阈值
_MAIN_BOARD_PCT = 10.0
_REGISTRATION_BOARD_PCT = 20.0  # 创业板 30 / 科创板 68
_BSE_PCT = 30.0  # 北交所 4/8/9 开头


def price_limit_pct(symbol: str) -> float:
    """按 6 位代码推断涨跌停幅度:主板 10% / 创业·科创 20% / 北交所 30%。"""
    if symbol.startswith(("30", "68")):
        return _REGISTRATION_BOARD_PCT
    if symbol.startswith(("4", "8", "9")):
        return _BSE_PCT
    return _MAIN_BOARD_PCT


def coarse_filter(
    snapshot: pd.DataFrame,
    *,
    min_change_pct: float = 2.0,
    max_change_pct: float = 7.0,
    min_turnover: float = 3.0,
    max_turnover: float = 15.0,
    min_total_mv: float = 50e8,
    min_price: float = 2.0,
    exclude_st: bool = True,
    exclude_bse: bool = True,
) -> pd.DataFrame:
    """第一段:行情快照粗筛(条件之间取交集).

    规则含义:涨幅 2~7% —— 有动量但没追到板(板买不进);换手 3~15% ——
    有资金关注但非爆炒;市值 ≥50 亿、价格 ≥2 元 —— 流动性与仙股过滤。
    阈值列在快照中缺列时跳过该条件(不同接口列名子集不同),NaN 行
    在任何数值比较下都不通过。返回按成交额降序的副本。
    """
    result = snapshot.copy()
    if exclude_st and "name" in result.columns:
        result = result[~result["name"].astype(str).str.upper().str.contains("ST", na=True)]
    if exclude_bse and "symbol" in result.columns:
        result = result[~result["symbol"].astype(str).str.startswith(("4", "8", "9"))]
    numeric_bounds = [
        ("change_pct", ">", min_change_pct),
        ("change_pct", "<", max_change_pct),
        ("turnover_rate", ">", min_turnover),
        ("turnover_rate", "<", max_turnover),
        ("total_mv", ">", min_total_mv),
        ("close", ">", min_price),
    ]
    for column, op, threshold in numeric_bounds:
        if column not in result.columns:
            continue
        values = pd.to_numeric(result[column], errors="coerce")
        keep = values > threshold if op == ">" else values < threshold
        result = result[keep]
    if "amount" in result.columns:
        result = result.sort_values("amount", ascending=False)
    return result.reset_index(drop=True)


def entry_flags(
    daily: pd.DataFrame,
    *,
    high_window: int = 20,
    vol_window: int = 5,
    min_vol_ratio: float = 2.0,
    require_alignment: bool = True,
    max_change_pct: float | None = None,
) -> pd.DataFrame:
    """第二段:在日线上计算突破入场标志(列 ``entry`` 为 True 即当日触发).

    条件:收盘上穿前 high_window 日高点(不含当日)、量比 ≥ min_vol_ratio、
    可选均线多头排列(ma5>ma10>ma窗口,窗口取 high_window),以及可选的
    当日涨幅上限(与粗筛口径一致,避免历史回放时追板)。
    指标预热期(NaN)一律不触发。返回带指标列的副本。
    """
    frame = add_daily_indicators(
        prepare_prices(daily),
        ma_windows=(5, 10, high_window),
        high_window=high_window,
        vol_window=vol_window,
    )
    close = frame["close"]
    mask = close > frame[f"prior_high{high_window}"]
    mask &= frame[f"vol_ratio{vol_window}"] >= min_vol_ratio
    if require_alignment:
        mask &= (frame["ma5"] > frame["ma10"]) & (frame["ma10"] > frame[f"ma{high_window}"])
    if max_change_pct is not None and "change_pct" in frame.columns:
        mask &= pd.to_numeric(frame["change_pct"], errors="coerce") <= max_change_pct
    frame["entry"] = mask.fillna(False)
    return frame


def exit_index(
    close: np.ndarray,
    atr_values: np.ndarray,
    entry: int,
    *,
    hold_days: int,
    atr_mult: float,
    n: int,
) -> int:
    """从入场日推算离场日(目标仓位归 0、引擎在该日收盘卖出).

    离场日 = "入场后首次收盘 <= 入场收盘 - atr_mult × ATR" 与"入场日 +
    hold_days"取先到者;ATR 缺失时只剩时间退出。返回可能 >= n(数据末端
    仍持仓),调用方负责截断。generate_signals 与 signals.evaluate 共用,
    保证榜单的事前规则与事后统计口径一致。
    """
    stop = (
        close[entry] - atr_mult * atr_values[entry]
        if np.isfinite(atr_values[entry]) and atr_mult > 0
        else -np.inf
    )
    result = entry + hold_days
    for day in range(entry + 1, min(result, n)):
        if close[day] <= stop:
            return day
    return result


def generate_signals(
    daily: pd.DataFrame,
    *,
    hold_days: int = 5,
    atr_mult: float = 2.0,
    **entry_kwargs,
) -> pd.DataFrame:
    """把入场标志展开成 0/1 目标仓位序列(列 ``signal``),供 engine.simulate 使用.

    持有规则:入场日收盘建仓,持有 ``hold_days`` 个交易日后离场,或期间
    收盘跌破 ``entry_close - atr_mult × ATR14`` 当日离场,先到先执行;
    ATR 缺失(如日线无 high/low)时退化为纯持有期退出。区间内不叠加
    新信号。数据末端仍持仓的,signal 保持 1(净值含未平仓头寸)。
    """
    if hold_days < 1:
        raise ValueError("hold_days must be >= 1")
    if atr_mult < 0:
        raise ValueError("atr_mult must be non-negative")
    frame = entry_flags(daily, **entry_kwargs)
    flags = frame["entry"].to_numpy()
    close = frame["close"].to_numpy()
    atr_values = frame["atr14"].to_numpy()
    n = len(frame)
    signal = np.zeros(n)
    index = 0
    while index < n:
        if not flags[index]:
            index += 1
            continue
        # 信号只在 [入场日, 离场日) 为 1;离场日目标仓位 0(引擎当日收盘卖出)
        exit_day = exit_index(
            close, atr_values, index, hold_days=hold_days, atr_mult=atr_mult, n=n
        )
        signal[index : min(exit_day, n)] = 1.0
        # 离场日不再考虑同日反手;数据截断(仍持仓)则扫描结束
        index = exit_day + 1 if exit_day < n else n
    frame["signal"] = signal
    return frame


def scan_candidates(
    snapshot: pd.DataFrame,
    load_daily,
    *,
    max_candidates: int = 30,
    min_history: int = 30,
    hold_days: int = 5,
    atr_mult: float = 2.0,
    coarse: dict | None = None,
    entry: dict | None = None,
) -> tuple[pd.DataFrame, int]:
    """执行完整两段漏斗,返回(榜单, 跳过数).

    ``load_daily`` 是 ``symbol -> 日线DataFrame`` 的可调用对象(CLI 注入
    provider.daily_history,测试注入内存帧);单只取数失败或历史不足
    ``min_history`` 根时跳过并计入返回的第二个元素,不打断整轮扫描
    ——限流环境下部分失败是常态。榜单按量比降序。
    """
    pool = coarse_filter(snapshot, **(coarse or {})).head(max_candidates)
    entry_kwargs = entry or {}
    high_window = entry_kwargs.get("high_window", 20)
    vol_window = entry_kwargs.get("vol_window", 5)
    rows: list[dict] = []
    skipped = 0
    for candidate in pool.itertuples(index=False):
        symbol = str(candidate.symbol)
        try:
            daily = load_daily(symbol)
        except Exception:
            skipped += 1
            continue
        if daily is None or len(daily) < min_history:
            skipped += 1
            continue
        frame = generate_signals(
            daily,
            hold_days=hold_days,
            atr_mult=atr_mult,
            **entry_kwargs,
        )
        last = frame.iloc[-1]
        if not bool(last["entry"]):
            continue
        atr_value = last.get("atr14")
        rows.append(
            {
                "symbol": symbol,
                "name": getattr(candidate, "name", ""),
                "close": last["close"],
                "signal_change_pct": last.get("change_pct"),
                "snapshot_change_pct": getattr(candidate, "change_pct", None),
                "turnover_rate": getattr(candidate, "turnover_rate", None),
                "total_mv": getattr(candidate, "total_mv", None),
                "vol_ratio": last.get(f"vol_ratio{vol_window}"),
                "prior_high": last.get(f"prior_high{high_window}"),
                "atr_stop_hint": (
                    last["close"] - atr_mult * atr_value
                    if atr_value is not None and np.isfinite(atr_value)
                    else np.nan
                ),
            }
        )
    report = pd.DataFrame(rows)
    if not report.empty:
        report = report.sort_values("vol_ratio", ascending=False, na_position="last")
        report = report.reset_index(drop=True)
    return report, skipped
