import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from freedomquant.analysis.valuation import valuation_percentiles
from freedomquant.data.akshare_provider import AkShareProvider


def _indicators():
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4).strftime("%Y-%m-%d"),
            "pe_ttm": [10.0, 20.0, 30.0, 40.0],
            "pb": [4.0, 3.0, 2.0, 1.0],
            "dv_ttm": [1.0, 2.0, 3.0, 4.0],
        }
    )


def test_percentile_of_latest_value():
    result = valuation_percentiles(_indicators()).set_index("metric")
    assert result.loc["pe_ttm", "percentile"] == pytest.approx(0.75)
    assert result.loc["pb", "percentile"] == pytest.approx(0.0)
    assert result.loc["dv_ttm", "current"] == pytest.approx(4.0)
    assert result.loc["pe_ttm", "samples"] == 4


def test_min_date_limits_window():
    result = valuation_percentiles(_indicators(), min_date="2024-01-03").set_index("metric")
    assert result.loc["pe_ttm", "samples"] == 2
    assert result.loc["pe_ttm", "percentile"] == pytest.approx(0.5)
    assert result.loc["pe_ttm", "start"] == "2024-01-03"


def test_missing_columns_raise():
    with pytest.raises(ValueError, match="date"):
        valuation_percentiles(pd.DataFrame({"pe_ttm": [1.0]}))
    with pytest.raises(ValueError, match="metric column"):
        valuation_percentiles(pd.DataFrame({"date": ["2024-01-01"]}))


def test_nan_samples_are_skipped():
    source = _indicators()
    source.loc[1, "pe_ttm"] = float("nan")
    result = valuation_percentiles(source).set_index("metric")
    assert result.loc["pe_ttm", "samples"] == 3


def _fake_value_em(symbol):
    # 东财估值分析原始形态:中文列名、日期乱序、PE 为字符串(测 to_numeric)
    return pd.DataFrame(
        {
            "数据日期": ["2024-01-03", "2024-01-01", "2024-01-02"],
            "PE(TTM)": ["10", "20", "30"],
            "市净率": [1.5, 1.2, 1.3],
            "总市值": [100.0, 90.0, 95.0],  # 干扰列,不应进入输出
        }
    )


def _fake_baidu(symbol, indicator, period):
    dates = pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"])
    if indicator == "市盈率(TTM)":
        values = [20.0, 30.0, 10.0]
    elif indicator == "市净率":
        values = [1.2, 1.3, 1.5]
    else:
        return pd.DataFrame(columns=["date", "value"])
    return pd.DataFrame({"date": dates, "value": values})


@pytest.fixture()
def provider(monkeypatch):
    fake_ak = SimpleNamespace(
        stock_value_em=_fake_value_em, stock_zh_valuation_baidu=_fake_baidu
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    return AkShareProvider()


def test_provider_normalizes_and_sorts(provider):
    result = provider.valuation_indicators("600519")
    # 东财没有股息率,dv_ttm 列自动省略
    assert list(result.columns) == ["date", "pe_ttm", "pb"]
    assert list(result["date"]) == ["2024-01-01", "2024-01-02", "2024-01-03"]
    assert pd.api.types.is_numeric_dtype(result["pe_ttm"])
    assert result["pe_ttm"].tolist() == [20.0, 30.0, 10.0]


def test_provider_falls_back_to_baidu(monkeypatch):
    """东财失败时按指标请求百度,两个序列按日期外连接合并。"""
    calls = []

    def boom(symbol):
        raise RuntimeError("东财限流")

    def baidu(symbol, indicator, period):
        calls.append((indicator, period))
        return _fake_baidu(symbol, indicator, period)

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_value_em=boom, stock_zh_valuation_baidu=baidu),
    )
    result = AkShareProvider().valuation_indicators("600519")
    assert [name for name, _ in calls] == ["市盈率(TTM)", "市净率"]
    assert result["pe_ttm"].tolist() == [20.0, 30.0, 10.0]
    assert result["pb"].tolist() == [1.2, 1.3, 1.5]


def test_provider_baidu_partial_indicator(monkeypatch):
    """百度只有市盈率可用(市净率请求返回空)时,仍输出单指标序列。"""

    def boom(symbol):
        raise RuntimeError("东财限流")

    def partial_baidu(symbol, indicator, period):
        if indicator == "市盈率(TTM)":
            return _fake_baidu(symbol, indicator, period)
        return pd.DataFrame(columns=["date", "value"])

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_value_em=boom, stock_zh_valuation_baidu=partial_baidu),
    )
    result = AkShareProvider().valuation_indicators("600519")
    assert list(result.columns) == ["date", "pe_ttm"]
    assert len(result) == 3


def test_provider_empty_returns_empty_frame(monkeypatch):
    fake_ak = SimpleNamespace(
        stock_value_em=lambda symbol: pd.DataFrame(),
        stock_zh_valuation_baidu=lambda symbol, indicator, period: pd.DataFrame(),
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().valuation_indicators("600519")
    assert result.empty
    assert list(result.columns) == ["date", "pe_ttm", "pb", "dv_ttm"]


def test_provider_all_sources_fail_aggregates(monkeypatch):
    def raiser(message):
        def boom(*args, **kwargs):
            raise RuntimeError(message)

        return boom

    fake_ak = SimpleNamespace(
        stock_value_em=raiser("东财限流"),
        stock_zh_valuation_baidu=raiser("百度断连"),
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    with pytest.raises(RuntimeError, match="所有估值数据源均失败"):
        AkShareProvider().valuation_indicators("600519")


# --------------------------------------------------------------------------- --
# dv_ttm 推导:分红明细 × 不复权收盘价
# --------------------------------------------------------------------------- --
def _fake_fhps_em(symbol):
    """东财分红送配详情:每 10 股派 X 元;未实施预案没有除权除息日。"""
    return pd.DataFrame(
        {
            "报告期": ["2023-12-31", "2022-12-31", "2024-12-31"],
            "除权除息日": ["2023-12-20", "2022-12-25", None],
            "现金分红-现金分红比例": [10.0, 20.0, 30.0],
        }
    )


def _fake_raw_daily(symbol, period, start_date, end_date, adjust):
    """日线链的路由替身:股息率必须请求不复权(adjust="")收盘价。"""
    assert adjust == ""
    return pd.DataFrame(
        {
            "日期": ["2024-01-01", "2024-01-02", "2024-01-03"],
            "收盘": [20.0, 25.0, 50.0],
        }
    )


def test_provider_dv_ttm_derivation(monkeypatch):
    """TTM 每股分红(元)=比例/10,窗口为除权日在 (date-365d, date] 的派息之和。

    2023-12-20 派 1.0 元、2022-12-25 派 2.0 元:
    对 2024-01-01 而言 lag=2023-01-02,2.0 元那笔刚滚出窗口,TTM=1.0;
    未实施预案(除权日为空)不进窗口。
    """
    fake_ak = SimpleNamespace(
        stock_value_em=_fake_value_em,
        stock_fhps_detail_em=_fake_fhps_em,
        stock_zh_a_hist_em=_fake_raw_daily,
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().valuation_indicators("600519")
    assert list(result.columns) == ["date", "pe_ttm", "pb", "dv_ttm"]
    # 1.0/20, 1.0/25, 1.0/50 -> 百分数
    assert result["dv_ttm"].tolist() == pytest.approx([5.0, 4.0, 2.0])


def test_provider_dividends_sina_fallback(monkeypatch):
    """东财分红接口失败时切新浪:派息同为每 10 股口径,除权日是 date 对象。"""

    def boom(symbol):
        raise RuntimeError("东财限流")

    def fake_sina(symbol, indicator):
        assert indicator == "分红"
        return pd.DataFrame(
            {
                "除权除息日": [
                    pd.Timestamp("2023-12-20").date(),
                    pd.Timestamp("2024-01-02").date(),
                ],
                "派息": [10.0, 5.0],
            }
        )

    fake_ak = SimpleNamespace(
        stock_value_em=_fake_value_em,
        stock_fhps_detail_em=boom,
        stock_history_dividend_detail=fake_sina,
        stock_zh_a_hist_em=_fake_raw_daily,
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().valuation_indicators("600519")
    # 01-02 起窗口含 1.0+0.5 两笔
    assert result["dv_ttm"].tolist() == pytest.approx([5.0, 6.0, 3.0])


def test_provider_dv_enrich_failure_omits_column(monkeypatch):
    """分红与日线全挂时静默降级:PE/PB 照常返回,只是没有 dv_ttm 列。"""

    def raiser(*args, **kwargs):
        raise RuntimeError("接口限流")

    fake_ak = SimpleNamespace(
        stock_value_em=_fake_value_em,
        stock_fhps_detail_em=raiser,
        stock_history_dividend_detail=raiser,
        stock_zh_a_hist_em=raiser,
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().valuation_indicators("600519")
    assert list(result.columns) == ["date", "pe_ttm", "pb"]
    assert len(result) == 3


def test_provider_dividend_events_null_result(monkeypatch):
    """无分红记录股票:东财 result=null → akshare 抛 TypeError,应视为空表而非崩溃。"""

    def raiser(symbol):
        raise TypeError("'NoneType' object is not subscriptable")

    fake_ak = SimpleNamespace(stock_fhps_detail_em=raiser)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    assert AkShareProvider().dividend_events("001239").empty
