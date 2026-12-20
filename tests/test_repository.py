"""DB 优先读服务测试:miss 抓取落库、命中不触网、refresh 强制刷新。"""

from datetime import date

import pandas as pd
import pytest

from freedomquant.data import repository
from freedomquant.data.store import Store


class FakeProvider:
    def __init__(self):
        self.daily_calls = []
        self.financial_calls = []
        self.list_calls = 0
        self.snapshot_calls = 0
        self.earnings_calls = []

    def daily_history(self, symbol, start, end, *, adjust="qfq", sources=None):
        self.daily_calls.append((symbol, start, end, adjust))
        return pd.DataFrame(
            {
                "date": pd.date_range("2024-01-01", periods=5).strftime("%Y-%m-%d"),
                "close": [10.0, 10.1, 10.2, 10.3, 10.4],
                "volume": [1000] * 5,
            }
        )

    def financials(self, symbol, *, yearly=False, limit=8):
        self.financial_calls.append((symbol, yearly, limit))
        return pd.DataFrame(
            {
                "symbol": [symbol] * 2,
                "report_period": ["2024-12-31", "2024-06-30"],
                "report_type": ["年报", "中报"],
                "revenue": [1000.0, 400.0],
                "net_profit": [100.0, 40.0],
                "total_assets": [2000.0, 1900.0],
                "total_equity": [1200.0, 1150.0],
                "total_liabilities": [800.0, 750.0],
            }
        )

    def stock_list(self):
        self.list_calls += 1
        return pd.DataFrame({"symbol": ["600031"], "name": ["三一重工"]})

    def market_snapshot(self):
        self.snapshot_calls += 1
        return pd.DataFrame(
            {"symbol": ["600031"], "name": ["三一重工"], "close": [10.0], "pb": [1.2]}
        )

    def earnings_cross_section(self, period):
        self.earnings_calls.append(period)
        return pd.DataFrame(
            {
                "symbol": ["600031"],
                "name": ["三一重工"],
                "industry": ["工程机械"],
                "roe": [0.08],
                "announcement_date": ["2025-04-20"],
            }
        )


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.db") as opened:
        yield opened


def test_daily_miss_fetches_and_stores_then_hits_db(store):
    provider = FakeProvider()
    frame = repository.daily_history(store, "600031", "20240101", "20240131", provider=provider)
    assert list(frame["close"]) == [10.0, 10.1, 10.2, 10.3, 10.4]
    assert len(provider.daily_calls) == 2  # raw + hfq 双口径落库
    assert len(store.prices(["600031"], adjust="raw")) == 5
    again = repository.daily_history(store, "600031", "20240101", "20240131", provider=provider)
    assert len(provider.daily_calls) == 2  # 命中 DB,不再触网
    assert list(again["close"]) == list(frame["close"])
    repository.daily_history(
        store, "600031", "20240101", "20240131", refresh=True, provider=provider
    )
    assert len(provider.daily_calls) == 4  # refresh 强制重抓


def test_daily_respects_range_and_adjust(store):
    provider = FakeProvider()
    repository.daily_history(store, "600031", "20240101", "20240131", provider=provider)
    part = repository.daily_history(store, "600031", "20240102", "20240103", provider=provider)
    assert list(part["date"]) == ["2024-01-02", "2024-01-03"]
    assert len(provider.daily_calls) == 2  # 子区间命中 DB
    raw = repository.daily_history(
        store, "600031", "20240101", "20240131", adjust="raw", provider=provider
    )
    assert len(raw) == 5


def test_financials_roundtrip_and_yearly(store):
    provider = FakeProvider()
    frame = repository.financials(store, "600031", provider=provider)
    assert list(frame["report_period"]) == ["2024-12-31", "2024-06-30"]
    assert provider.financial_calls == [("600031", False, 8)]
    again = repository.financials(store, "600031", provider=provider)
    assert len(provider.financial_calls) == 1  # 命中 DB
    assert list(again["total_assets"]) == [2000.0, 1900.0]
    yearly = repository.financials(store, "600031", yearly=True, provider=provider)
    assert list(yearly["report_type"]) == ["年报"]
    stored = store._query(
        "SELECT announcement_date, source FROM financial_reports WHERE symbol = '600031'"
    )
    assert (stored["announcement_date"] == date.today().strftime("%Y-%m-%d")).all()
    assert (stored["source"] == "financials").all()


def test_stock_list_miss_then_hit(store):
    provider = FakeProvider()
    frame = repository.stock_list(store, provider=provider)
    assert frame.to_dict("records") == [{"symbol": "600031", "name": "三一重工", "industry": None}]
    assert provider.list_calls == 1
    repository.stock_list(store, provider=provider)
    assert provider.list_calls == 1
    repository.stock_list(store, refresh=True, provider=provider)
    assert provider.list_calls == 2
    # 行业随 symbol_daily_info 最近非空值带出
    store.upsert(
        "symbol_daily_info",
        pd.DataFrame(
            {
                "symbol": ["600031"],
                "effective_date": [date.today().strftime("%Y-%m-%d")],
                "industry_name": ["工程机械"],
            }
        ),
    )
    frame = repository.stock_list(store, provider=provider)
    assert frame["industry"].tolist() == ["工程机械"]
    assert provider.list_calls == 2


def test_stock_quotes_snapshot_preferred_daily_fallback(store):
    """现价/市值优先最近收盘快照;快照缺票回退各自最新不复权日线,总市值留空。"""
    store.ensure_symbols({"600031": "三一重工", "000001": "平安银行"})
    store.upsert(
        "daily_prices",
        pd.DataFrame(
            {
                "symbol": ["600031", "600031", "000001"],
                "date": ["2026-12-14", "2026-12-15", "2026-12-12"],
                "adjust": ["", "", ""],
                "close": [18.0, 19.5, 11.0],
                "fetched_at": ["2026-12-15 17:00:00"] * 3,
            }
        ),
    )
    store.upsert(
        "snapshots",
        pd.DataFrame(
            {
                "symbol": ["600031"],
                "date": ["2026-12-15"],
                "snapshot_type": ["close"],
                "close": [20.0],
                "total_mv": [3.2e10],
                "fetched_at": ["2026-12-15 17:00:00"],
            }
        ),
    )
    quotes = repository.stock_quotes(store, ["600031", "000001", "600000"]).set_index("symbol")
    assert quotes.loc["600031", "close"] == 20.0  # 同日快照优先于日线
    assert quotes.loc["600031", "total_mv"] == 3.2e10
    assert quotes.loc["600031", "quote_date"] == "2026-12-15"
    assert quotes.loc["000001", "close"] == 11.0
    assert quotes.loc["000001", "quote_date"] == "2026-12-12"
    assert pd.isna(quotes.loc["000001", "total_mv"])
    assert "600000" not in quotes.index
    assert repository.stock_quotes(store, []).empty


def test_market_snapshot_miss_then_hit(store):
    provider = FakeProvider()
    frame = repository.market_snapshot(store, provider=provider)
    assert "pb" in frame.columns  # 迁移 002 后 PB 不再丢失
    assert provider.snapshot_calls == 1
    repository.market_snapshot(store, provider=provider)
    assert provider.snapshot_calls == 1


def test_cross_section_miss_then_hit(store):
    provider = FakeProvider()
    frame = repository.cross_section(store, "20241231", provider=provider)
    assert frame.iloc[0]["symbol"] == "600031"
    assert frame.iloc[0]["roe"] == 0.08
    assert frame.iloc[0]["industry"] == "工程机械"
    assert provider.earnings_calls == ["20241231"]
    repository.cross_section(store, "20241231", provider=provider)
    assert provider.earnings_calls == ["20241231"]  # 命中 DB


def test_latest_report_period_and_latest_closes(store):
    assert repository.latest_report_period(store) is None
    assert repository.latest_closes(store, []).empty
    provider = FakeProvider()
    repository.financials(store, "600031", provider=provider)
    assert repository.latest_report_period(store) == "2024-12-31"
    repository.daily_history(store, "600031", "20240101", "20240131", provider=provider)
    closes = repository.latest_closes(store, ["600031", "999999"])
    assert closes.to_dict("records") == [{"symbol": "600031", "close": 10.4}]


def test_plan_quotes_daily_fallback_then_snapshot_priority(store):
    provider = FakeProvider()
    repository.daily_history(store, "600031", "20240101", "20240131", provider=provider)
    quotes = repository.plan_quotes(store, provider=provider)
    assert quotes.to_dict("records") == [{"symbol": "600031", "close": 10.4}]
    assert provider.snapshot_calls == 0  # 日线兜底,不触网
    repository.market_snapshot(store, provider=provider)
    quotes = repository.plan_quotes(store, provider=provider)
    assert "pb" in quotes.columns  # 有快照后优先快照


def test_cross_section_industry_falls_back_to_last_known(store):
    """采集器每日写入的属性行不带行业,横截面行业不应因此丢失。"""
    store.ensure_symbols({"600031": "三一重工"})
    store.append_reports(
        pd.DataFrame(
            {
                "symbol": ["600031"],
                "report_period": ["2024-12-31"],
                "announcement_date": ["2025-04-20"],
                "available_at": ["2025-04-20 18:00:00"],
                "roe": [0.08],
            }
        )
    )
    store.upsert(
        "symbol_daily_info",
        pd.DataFrame(
            {
                "symbol": ["600031", "600031"],
                "effective_date": ["2020-01-01", date.today().strftime("%Y-%m-%d")],
                "name": ["三一重工", "三一重工"],
                "industry_name": ["工程机械", None],
                "is_st": [0, 0],
                "is_listed": [1, 1],
            }
        ),
    )
    frame = repository.cross_section(store, "20241231", provider=FakeProvider())
    assert frame.iloc[0]["industry"] == "工程机械"
