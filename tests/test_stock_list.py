import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from freedomquant.data.akshare_provider import AkShareProvider


def _official_list():
    return pd.DataFrame(
        {
            "code": ["600519", "000651", "920001", "abc"],
            "name": ["贵州茅台", "格力电器", "北交所样例", "脏数据"],
        }
    )


def _em_spot():
    return pd.DataFrame(
        {"代码": ["600031", "000001"], "名称": ["三一重工", "平安银行"], "最新价": [1, 2]}
    )


def test_official_source_normalized(monkeypatch):
    fake_ak = SimpleNamespace(stock_info_a_code_name=_official_list)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().stock_list()
    assert list(result.columns) == ["symbol", "name"]
    assert list(result["symbol"]) == ["000651", "600519", "920001"]


def test_fallback_to_em(monkeypatch):
    def broken():
        raise RuntimeError("限流")

    fake_ak = SimpleNamespace(stock_info_a_code_name=broken, stock_zh_a_spot_em=_em_spot)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    result = AkShareProvider().stock_list()
    assert list(result["symbol"]) == ["000001", "600031"]


def test_all_sources_fail(monkeypatch):
    def broken():
        raise RuntimeError("断连")

    fake_ak = SimpleNamespace(stock_info_a_code_name=broken, stock_zh_a_spot_em=broken)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    with pytest.raises(RuntimeError, match="所有股票列表数据源均失败"):
        AkShareProvider().stock_list()
