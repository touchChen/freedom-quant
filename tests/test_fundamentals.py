import pandas as pd
import pytest

from freedomquant.analysis.fundamentals import calculate_ratios


def test_calculate_ratios():
    source = pd.DataFrame({
        "revenue": [100.0], "net_profit": [15.0], "total_assets": [200.0],
        "total_equity": [100.0], "total_liabilities": [100.0],
    })
    result = calculate_ratios(source)
    assert result.loc[0, "net_margin"] == pytest.approx(0.15)
    assert result.loc[0, "roe_simple"] == pytest.approx(0.15)
    assert result.loc[0, "debt_to_assets"] == pytest.approx(0.5)


def test_missing_column_raises():
    with pytest.raises(ValueError, match="Missing required columns"):
        calculate_ratios(pd.DataFrame({"revenue": [1]}))
