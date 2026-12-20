"""日线技术指标库:纯函数,输入输出都是 pandas 对象.

列口径与 ``data/akshare_provider._DAILY_COLUMNS`` 一致:change_pct /
turnover_rate 为百分数(5.2 表示 +5.2%),volume 为手。
缺 high/low 时 ATR 返回 NaN 列(新浪/腾讯部分序列只有收盘),由调用方
决定降级策略,本模块不做静默替代。

所有滚动窗口都要求凑满样本(min_periods = window),预热期为 NaN,
避免用不足量数据生成"假信号"。
"""

from __future__ import annotations

import pandas as pd


def sma(series: pd.Series, window: int) -> pd.Series:
    """简单移动平均(收盘口径)。"""
    if window < 1:
        raise ValueError("window must be >= 1")
    return series.rolling(window, min_periods=window).mean()


def rsi(series: pd.Series, window: int = 14) -> pd.Series:
    """Wilder 平滑的 RSI(0~100)。

    全涨无跌时取 100;样本不足 window+1 根为 NaN。
    """
    if window < 2:
        raise ValueError("window must be >= 2")
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    # Wilder RSI:alpha = 1/window 的指数加权(递推式,adjust=False)
    avg_gain = gain.ewm(alpha=1 / window, min_periods=window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / window, min_periods=window, adjust=False).mean()
    out = 100 - 100 / (1 + avg_gain / avg_loss)
    # 期间只涨不跌(avg_loss=0)→ RSI 定义为 100;只跌不涨 → 0 已由公式保证
    return out.where(avg_loss != 0, 100.0)


def atr(prices: pd.DataFrame, window: int = 14) -> pd.Series:
    """平均真实波幅(Average True Range),用于止损距离。

    需要 high/low/close 三列;缺 high 或 low 时整列返回 NaN,
    调用方应改用固定持有期退出而不是臆造止损。
    """
    if window < 1:
        raise ValueError("window must be >= 1")
    if "high" not in prices.columns or "low" not in prices.columns:
        return pd.Series(float("nan"), index=prices.index)
    close = pd.to_numeric(prices["close"], errors="coerce")
    high = pd.to_numeric(prices["high"], errors="coerce")
    low = pd.to_numeric(prices["low"], errors="coerce")
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return true_range.rolling(window, min_periods=window).mean()


def volume_ratio(volume: pd.Series, window: int = 5) -> pd.Series:
    """量比:当日成交量 / 前 window 日平均量(基准不含当日)。"""
    if window < 1:
        raise ValueError("window must be >= 1")
    baseline = volume.shift(1).rolling(window, min_periods=window).mean()
    return volume / baseline


def add_daily_indicators(
    prices: pd.DataFrame,
    *,
    ma_windows: tuple[int, ...] = (5, 10, 20),
    high_window: int = 20,
    vol_window: int = 5,
    rsi_window: int = 14,
    atr_window: int = 14,
) -> pd.DataFrame:
    """一次性补齐突破策略所需指标列,返回副本.

    追加列:ma{N}(每个窗口)、prior_high{high_window}(不含当日的前高,
    收盘上穿即为突破)、vol_ratio{vol_window}(缺 volume 列为 NaN)、
    rsi{rsi_window}、atr{atr_window}(缺 high/low 时为 NaN 列)。
    """
    if high_window < 2:
        raise ValueError("high_window must be >= 2")
    frame = prices.copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    for window in ma_windows:
        frame[f"ma{window}"] = sma(close, window)
    frame[f"prior_high{high_window}"] = close.shift(1).rolling(
        high_window, min_periods=high_window
    ).max()
    volume = (
        pd.to_numeric(frame["volume"], errors="coerce")
        if "volume" in frame.columns
        else pd.Series(float("nan"), index=frame.index)
    )
    frame[f"vol_ratio{vol_window}"] = volume_ratio(volume, vol_window)
    frame[f"rsi{rsi_window}"] = rsi(close, rsi_window)
    frame[f"atr{atr_window}"] = atr(frame, atr_window)
    return frame
