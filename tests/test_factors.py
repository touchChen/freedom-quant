import pandas as pd
import pytest

from freedomquant.analysis.factors import composite_score


def _cross_section():
    return pd.DataFrame(
        {
            "symbol": ["A", "B", "C", "D"],
            "industry": ["银行", "银行", "白酒", "白酒"],
            "roe": [0.10, 0.20, 0.25, 0.15],
            "pe_ttm": [5.0, 8.0, 30.0, 20.0],
        }
    )


def test_weighted_zscore_ranking():
    result = composite_score(_cross_section(), {"roe": 1.0})
    assert list(result["symbol"]) == ["C", "B", "D", "A"]
    assert list(result["rank"]) == [1, 2, 3, 4]
    assert result["score"].sum() == pytest.approx(0.0)


def test_negative_weight_prefers_small_values():
    result = composite_score(_cross_section(), {"pe_ttm": -1.0})
    assert list(result["symbol"]) == ["A", "B", "D", "C"]


def test_industry_neutralization_removes_industry_effect():
    plain = composite_score(_cross_section(), {"roe": 1.0}).set_index("symbol")
    neutral = composite_score(_cross_section(), {"roe": 1.0}, industry_column="industry")
    neutral = neutral.set_index("symbol")
    # 先取列再按行标签索引:DataFrame.loc[行, 列] 的 stub 返回 Scalar 联合
    # (含 str/complex 等不可比较成员),而 Series[标签] 返回 Any,数值比较可过检查
    plain_scores = plain["score"]
    neutral_scores = neutral["score"]
    assert plain_scores["C"] > plain_scores["B"]
    assert neutral_scores["B"] == pytest.approx(neutral_scores["C"])
    assert neutral_scores["B"] > 0


def test_nan_factor_row_sorts_last():
    source = _cross_section()
    source.loc[0, "roe"] = float("nan")
    result = composite_score(source, {"roe": 1.0})
    assert result.iloc[-1]["symbol"] == "A"
    assert pd.isna(result.iloc[-1]["score"])
    assert pd.isna(result.iloc[-1]["rank"])


def test_constant_factor_scores_zero():
    source = _cross_section()
    source["roe"] = 0.15
    result = composite_score(source, {"roe": 1.0})
    assert (result["score"] == 0).all()


def test_invalid_inputs_raise():
    with pytest.raises(ValueError, match="at least one"):
        composite_score(_cross_section(), {})
    with pytest.raises(ValueError, match="Missing factor columns"):
        composite_score(_cross_section(), {"growth": 1.0})
    with pytest.raises(ValueError, match="industry column"):
        composite_score(_cross_section(), {"roe": 1.0}, industry_column="sector")
