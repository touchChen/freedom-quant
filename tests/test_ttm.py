import pandas as pd
import pytest

from freedomquant.analysis.ttm import add_ttm, add_yoy_qoq, single_quarter


def _cumulative(symbol="600031"):
    periods = [
        "2023-03-31",
        "2023-06-30",
        "2023-09-30",
        "2023-12-31",
        "2024-03-31",
        "2024-06-30",
        "2024-09-30",
        "2024-12-31",
    ]
    revenue = [80.0, 200.0, 400.0, 600.0, 100.0, 250.0, 450.0, 700.0]
    return pd.DataFrame(
        {"symbol": symbol, "report_period": periods, "revenue": revenue, "net_profit": revenue}
    )


def test_single_quarter_splits_cumulative():
    result = single_quarter(_cumulative())
    assert list(result["revenue_single"]) == pytest.approx([80, 120, 200, 200, 100, 150, 200, 250])


def test_single_quarter_missing_predecessor_is_nan():
    source = _cumulative().drop(index=[0, 4])
    result = single_quarter(source)
    half_year = result[result["report_period"].str.endswith("06-30")]
    assert half_year["revenue_single"].isna().all()


def test_ttm_formula():
    result = add_ttm(_cumulative()).set_index("report_period")
    assert result.loc["2024-03-31", "revenue_ttm"] == pytest.approx(620)
    assert result.loc["2024-06-30", "revenue_ttm"] == pytest.approx(650)
    assert result.loc["2024-12-31", "revenue_ttm"] == pytest.approx(700)
    assert pd.isna(result.loc["2023-03-31", "revenue_ttm"])


def test_yoy_and_qoq():
    result = add_yoy_qoq(_cumulative()).set_index("report_period")
    assert result.loc["2024-03-31", "revenue_yoy"] == pytest.approx(0.25)
    assert result.loc["2024-12-31", "revenue_yoy"] == pytest.approx(700 / 600 - 1)
    assert result.loc["2024-03-31", "revenue_qoq"] == pytest.approx(-0.5)
    assert result.loc["2024-06-30", "revenue_qoq"] == pytest.approx(0.5)
    assert result.loc["2024-12-31", "revenue_qoq"] == pytest.approx(0.25)
    assert pd.isna(result.loc["2023-03-31", "revenue_yoy"])


def test_groups_by_symbol():
    source = pd.concat([_cumulative("600031"), _cumulative("000651")], ignore_index=True)
    result = add_ttm(source)
    assert len(result) == 16
    latest = result[result["report_period"] == "2024-12-31"]
    assert list(latest["revenue_ttm"]) == pytest.approx([700, 700])


def test_unsorted_input_is_sorted():
    source = _cumulative().iloc[::-1]
    result = single_quarter(source)
    assert list(result["report_period"]) == sorted(result["report_period"])


def test_missing_column_raises():
    with pytest.raises(ValueError, match="Missing required columns"):
        add_ttm(pd.DataFrame({"report_period": ["2024-12-31"]}))
