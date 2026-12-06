import pandas as pd
import pytest

from freedomquant.analysis.fundamentals import add_revenue_growth, calculate_ratios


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


def test_add_revenue_growth_sorts_by_period():
    # 故意按"新→旧"排列,验证函数内部先升序再算环比
    source = pd.DataFrame({
        "symbol": ["600031"] * 3,
        "report_period": ["2025-12-31", "2024-12-31", "2023-12-31"],
        "revenue": [1200.0, 1000.0, 800.0],
    })
    result = add_revenue_growth(source)
    assert result["revenue_growth"].isna().sum() == 1  # 最早一期无对比基数
    # 升序后 800→1000→1200:增速 0.25、0.20,且按时间正序计算而非源文件的倒序
    assert list(result["revenue_growth"].dropna()) == pytest.approx([0.25, 0.20])


def test_add_revenue_growth_groups_by_symbol():
    # 多标的混排时,增速只能纵向比各自序列,不能跨 symbol
    source = pd.DataFrame({
        "symbol": ["A", "A", "B", "B"],
        "report_period": ["2024-12-31", "2025-12-31", "2024-12-31", "2025-12-31"],
        "revenue": [100.0, 150.0, 100.0, 110.0],
    })
    result = add_revenue_growth(source)
    growth = result.set_index("symbol")["revenue_growth"].dropna()
    assert growth.loc["A"] == pytest.approx(0.5)
    assert growth.loc["B"] == pytest.approx(0.1)


def test_add_revenue_growth_requires_revenue():
    with pytest.raises(ValueError, match="Missing required column 'revenue'"):
        add_revenue_growth(pd.DataFrame({"net_profit": [1]}))
