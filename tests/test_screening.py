import pandas as pd
import pytest

from freedomquant.analysis.screening import screen_stocks


def make_frame():
    return pd.DataFrame(
        {
            "report_period": ["2024-12-31", "2025-06-30", "2025-12-31"],
            "roe_simple": [0.08, 0.12, 0.20],
            "debt_to_assets": [0.55, 0.40, 0.70],
            "revenue_growth": [0.30, pd.NA, 0.05],
        }
    )


def test_single_filter():
    result = screen_stocks(make_frame(), min_roe=0.1)
    assert list(result["report_period"]) == ["2025-06-30", "2025-12-31"]


def test_combined_filters():
    # roe>=0.1 且负债率<=0.5 → 仅剩 2025-06-30
    result = screen_stocks(make_frame(), min_roe=0.1, max_debt_to_assets=0.5)
    assert list(result["report_period"]) == ["2025-06-30"]


def test_nan_never_passes():
    # revenue_growth 为 NaN 的行在增速过滤下必然出局
    result = screen_stocks(make_frame(), min_revenue_growth=0.0)
    assert list(result["report_period"]) == ["2024-12-31", "2025-12-31"]


def test_missing_column_raises():
    with pytest.raises(ValueError, match="Missing column 'roe_simple' required by min_roe"):
        screen_stocks(pd.DataFrame({"revenue": [1]}), min_roe=0.1)


def test_no_threshold_returns_copy():
    frame = make_frame()
    result = screen_stocks(frame)
    pd.testing.assert_frame_equal(result, frame.reset_index(drop=True))
