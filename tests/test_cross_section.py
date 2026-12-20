"""全市场横截面(业绩报表 / 实时快照)的归一化测试,mock akshare 不触网。"""

import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from freedomquant.data.akshare_provider import AkShareProvider


def _fake_yjbb(date):
    return pd.DataFrame(
        {
            "股票代码": ["600519", "000651"],
            "股票简称": ["贵州茅台", "格力电器"],
            "所处行业": ["白酒", "家电"],
            "每股收益": [2.0, 0.5],
            "营业总收入-营业总收入": [1000.0, 500.0],
            "营业总收入-同比增长": ["15.0", "10.0"],
            "营业总收入-季度环比增长": [5.0, 3.0],
            "净利润-净利润": [200.0, 50.0],
            "净利润-同比增长": [20.0, 8.0],
            "净利润-季度环比增长": [4.0, 2.0],
            "每股净资产": [10.0, 5.0],
            "净资产收益率": [25.0, 12.0],
            "每股经营现金流量": [3.0, 1.0],
            "销售毛利率": [90.0, 30.0],
            "最新公告日期": ["2025-10-30", "2025-10-29"],
        }
    )


def _fake_spot():
    return pd.DataFrame(
        {
            "代码": ["600519", "000651"],
            "名称": ["贵州茅台", "格力电器"],
            "最新价": ["1500", "-"],
            "涨跌幅": [1.5, 0.0],
            "成交量": [100, 0],
            "成交额": [1e8, 0.0],
            "换手率": [0.5, 0.0],
            "市盈率-动态": ["25", "-"],
            "市净率": [8.0, 2.0],
            "总市值": [1e12, 1e10],
            "流通市值": [1e12, 1e10],
        }
    )


@pytest.fixture()
def provider(monkeypatch):
    fake_ak = SimpleNamespace(stock_yjbb_em=_fake_yjbb, stock_zh_a_spot_em=_fake_spot)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    return AkShareProvider()


def test_earnings_percent_to_decimal(provider):
    result = provider.earnings_cross_section("20250930").set_index("symbol")
    assert result.loc["600519", "roe"] == pytest.approx(0.25)
    assert result.loc["600519", "revenue_yoy"] == pytest.approx(0.15)
    assert result.loc["000651", "gross_margin"] == pytest.approx(0.30)
    assert result.loc["600519", "revenue"] == pytest.approx(1000.0)
    assert "industry" in result.columns
    assert "announcement_date" in result.columns


def test_earnings_sorted_and_symbol_string(provider):
    result = provider.earnings_cross_section("20250930")
    assert list(result["symbol"]) == ["000651", "600519"]
    assert result["symbol"].map(lambda value: isinstance(value, str)).all()


def test_earnings_invalid_period_raises(provider):
    with pytest.raises(ValueError, match="YYYYMMDD"):
        provider.earnings_cross_section("2025-09-30")


def test_earnings_empty_returns_columns(monkeypatch):
    fake_ak = SimpleNamespace(stock_yjbb_em=lambda date: pd.DataFrame())
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().earnings_cross_section("20250930")
    assert result.empty
    assert "roe" in result.columns


def test_snapshot_coerces_and_keeps_nan(provider):
    result = provider.market_snapshot().set_index("symbol")
    assert result.loc["600519", "close"] == pytest.approx(1500.0)
    assert pd.isna(result.loc["000651", "close"])
    assert pd.isna(result.loc["000651", "pe_dynamic"])
    assert result.loc["600519", "pb"] == pytest.approx(8.0)
