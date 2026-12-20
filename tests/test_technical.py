"""analysis.technical 指标库的单元测试(手工算例对照)."""

import pandas as pd
import pytest

from freedomquant.analysis.technical import (
    add_daily_indicators,
    atr,
    rsi,
    sma,
    volume_ratio,
)


def test_sma_warmup_and_values():
    series = pd.Series([1, 2, 3, 4, 5])
    out = sma(series, 3)
    assert out.isna().tolist() == [True, True, False, False, False]
    assert out.iloc[2] == pytest.approx(2.0)  # mean(1,2,3)
    assert out.iloc[4] == pytest.approx(4.0)  # mean(3,4,5)


def test_rsi_bounds():
    rising = pd.Series(range(40))
    out = rsi(rising, 14)
    assert out.iloc[:14].isna().all()
    assert out.iloc[20] == pytest.approx(100.0)  # 只涨不跌
    falling = pd.Series(range(40, 0, -1))
    assert rsi(falling, 14).iloc[20] == pytest.approx(0.0)


def test_rsi_invalid_window():
    with pytest.raises(ValueError):
        rsi(pd.Series([1, 2, 3]), 1)


def test_atr_matches_manual():
    frame = pd.DataFrame(
        {
            "close": [10.0, 11.0, 12.0],
            "high": [10.5, 11.5, 12.5],
            "low": [9.5, 10.5, 11.5],
        }
    )
    out = atr(frame, 2)
    # TR: row1 = max(1, 1.5, 0.5) = 1.5;row2 = max(1, 1.5, 0.5) = 1.5
    assert pd.isna(out.iloc[0])
    assert out.iloc[1] == pytest.approx(1.25)  # mean(TR0=1, TR1=1.5)
    assert out.iloc[2] == pytest.approx(1.5)


def test_atr_without_high_low_is_nan_column():
    frame = pd.DataFrame({"close": [1.0, 2.0, 3.0]})
    out = atr(frame, 2)
    assert out.isna().all()


def test_volume_ratio_excludes_current_day():
    volume = pd.Series([10.0] * 6 + [30.0])
    out = volume_ratio(volume, 5)
    assert out.iloc[6] == pytest.approx(3.0)  # baseline = mean(v1..v5)
    assert out.iloc[4] != out.iloc[4]  # 预热期不足 window 根为 NaN


def test_add_daily_indicators_columns():
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=30),
            "close": [10.0] * 29 + [11.0],
            "volume": [1000.0] * 29 + [3000.0],
        }
    )
    out = add_daily_indicators(frame, high_window=20, vol_window=5)
    for column in ("ma5", "ma10", "ma20", "prior_high20", "vol_ratio5", "rsi14", "atr14"):
        assert column in out.columns
    assert out["atr14"].isna().all()  # 缺 high/low → NaN,而不是静默替代
    assert out["prior_high20"].iloc[-1] == pytest.approx(10.0)
