"""strategy.breakout 两段漏斗与持仓/退出规则的单元测试(全部离线合成数据)."""

import numpy as np
import pandas as pd
import pytest

from freedomquant.strategy.breakout import (
    coarse_filter,
    entry_flags,
    generate_signals,
    price_limit_pct,
    scan_candidates,
)


def _snapshot():
    """10 只合成快照:仅 600001(主板)与 300007(创业板)应通过默认粗筛."""
    return pd.DataFrame(
        {
            "symbol": ["600001", "600002", "600003", "600004", "600005",
                       "600006", "300007", "830008", "600009", "600010"],
            "name": ["甲", "乙", "ST丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"],
            "close": [12, 12, 12, 12, 12, 1.5, 20, 12, 12, 12],
            "change_pct": [5, 9, 5, 5, 5, 5, 5, 5, np.nan, 1],
            "turnover_rate": [8, 8, 8, 20, 8, 8, 8, 8, 8, 8],
            "total_mv": [100e8, 100e8, 100e8, 100e8, 10e8, 100e8, 100e8, 100e8, 100e8, 100e8],
            "amount": [9e8, 8e8, 7e8, 6e8, 5e8, 4e8, 3e8, 9.5e8, 2e8, 1e8],
        }
    )


def _breakout_daily(rows_before_break=20, spike_index=None, close_after=None, with_hl=False):
    """平盘 N 天后最后一根放量突破的合成日线(spike 日收盘 +5%,量 3 倍)."""
    n = rows_before_break + 1
    spike = n - 1 if spike_index is None else spike_index
    close = [10.0] * n
    if spike < n - 1 and close_after is None:
        close_after = 10.0
    if close_after is not None:
        for i in range(spike + 1, n):
            close[i] = close_after
    close[spike] = 10.5
    volume = [1000.0] * n
    volume[spike] = 3000.0
    change = [0.0] * n
    change[spike] = 5.0
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=n),
            "close": close,
            "volume": volume,
            "change_pct": change,
        }
    )
    if with_hl:
        frame["high"] = frame["close"] + 0.1
        frame["low"] = frame["close"] - 0.1
    return frame


# ---------------------------------------------------------------- 板块限价 --
def test_price_limit_pct_by_board():
    assert price_limit_pct("600031") == 10.0
    assert price_limit_pct("000001") == 10.0
    assert price_limit_pct("300750") == 20.0
    assert price_limit_pct("688981") == 20.0
    assert price_limit_pct("830799") == 30.0
    assert price_limit_pct("920819") == 30.0


# ---------------------------------------------------------------- 第一段粗筛 --
def test_coarse_default_rules():
    kept = coarse_filter(_snapshot())
    assert kept["symbol"].tolist() == ["600001", "300007"]  # amount 降序恰好保持此顺序
    # NaN 行(600009)在任何数值比较下都不通过;ST/北交所/价格/市值/换手/涨幅各自生效


def test_coarse_threshold_overrides():
    kept = coarse_filter(
        _snapshot(),
        min_change_pct=0.5,
        max_change_pct=99.0,
        min_turnover=1.0,
        max_turnover=99.0,
        min_total_mv=1e8,
        exclude_st=False,
        exclude_bse=False,
    )
    assert "600002" in set(kept["symbol"])  # 涨幅上限放宽后通过
    assert "600009" not in set(kept["symbol"])  # NaN 依旧被拒


def test_coarse_missing_columns_skipped():
    slim = _snapshot().drop(columns=["total_mv", "amount"])
    kept = coarse_filter(slim)
    # 缺 total_mv → 市值条件跳过,600005(10亿,原本被拒)这次通过;缺 amount → 不排序
    assert set(kept["symbol"]) == {"600001", "600005", "300007"}


# ---------------------------------------------------------------- 第二段精筛 --
def test_entry_flags_trigger_on_breakout():
    frame = _breakout_daily()
    out = entry_flags(frame, max_change_pct=7.0)
    assert bool(out["entry"].iloc[-1]) is True
    assert not out["entry"].iloc[:-1].any()


def test_entry_flags_alignment_and_change_caps():
    frame = _breakout_daily()
    # 涨幅超上限(回放口径 12%)被拒绝
    frame12 = frame.copy()
    frame12.loc[frame12.index[-1], "change_pct"] = 12.0
    assert not entry_flags(frame12, max_change_pct=7.0)["entry"].iloc[-1]
    # 关闭涨幅约束后可通过
    assert entry_flags(frame12, max_change_pct=None)["entry"].iloc[-1]
    # 无放量则量比不达标
    dry = _breakout_daily()
    dry.loc[dry.index[-1], "volume"] = 1000.0
    assert not entry_flags(dry)["entry"].iloc[-1]


# ---------------------------------------------------------------- 持仓退出 --
def test_generate_signals_time_exit():
    frame = _breakout_daily(rows_before_break=25, spike_index=20, close_after=10.5)
    out = generate_signals(frame, hold_days=5, atr_mult=0)
    signal = out["signal"].tolist()
    assert signal[20:25] == [1.0] * 5
    assert signal[25] == 0.0
    assert sum(signal) == 5  # 平盘期内无二次入场


def test_generate_signals_atr_stop_exit():
    frame = _breakout_daily(rows_before_break=30, spike_index=20, close_after=10.5, with_hl=True)
    # 止损日:入场后首次收盘 <= 10.5 - 2*ATR(ATR≈0.2 → 止损线≈10.1)
    frame.loc[22, "close"] = 9.9
    frame.loc[23:, "close"] = 9.9
    out = generate_signals(frame, hold_days=5, atr_mult=2.0)
    assert out["signal"].iloc[20:22].tolist() == [1.0, 1.0]
    assert out["signal"].iloc[22] == 0.0


def test_generate_signals_invalid_params():
    with pytest.raises(ValueError):
        generate_signals(_breakout_daily(), hold_days=0)
    with pytest.raises(ValueError):
        generate_signals(_breakout_daily(), atr_mult=-1)


# ---------------------------------------------------------------- 漏斗编排 --
def test_scan_candidates_end_to_end():
    snapshot = _snapshot()  # 粗筛剩 600001 / 300007
    good = _breakout_daily(rows_before_break=34)  # 最后一根即入场,历史 ≥30
    def load(symbol):
        if symbol == "600001":
            return good
        raise ConnectionError("限流")

    report, skipped = scan_candidates(snapshot, load, min_history=30)
    assert skipped == 1  # 300007 取数失败被跳过且不中断
    assert report["symbol"].tolist() == ["600001"]
    assert report["vol_ratio"].iloc[0] == pytest.approx(3.0)
    assert not np.isnan(report["prior_high"].iloc[0])


def test_scan_no_candidates_returns_empty():
    def load(symbol):
        return _breakout_daily(rows_before_break=34)  # 历史足够,但快照没有可粗筛的行
    empty_snapshot = _snapshot().iloc[0:0]
    report, skipped = scan_candidates(empty_snapshot, load)
    assert report.empty and skipped == 0
