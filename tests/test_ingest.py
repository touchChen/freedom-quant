"""入库编排层测试:FakeProvider 替代 AkShare,验证标准化/增量/幂等/留痕。"""

import pandas as pd
import pytest

from freedomquant.data.ingest import (
    ingest_calendar,
    ingest_daily,
    ingest_dividends,
    ingest_earnings,
    ingest_snapshot,
    ingest_stocks,
    quarter_periods,
    sync_ledger,
)
from freedomquant.data.store import Store
from freedomquant.portfolio.ledger import Ledger


class FakeProvider:
    """记录调用参数的假数据源;fail_symbols 中的股票首次调用抛错。"""

    def __init__(self, fail_symbols=(), always_fail=()):
        self.calls = []
        self.fail_symbols = set(fail_symbols)
        self.always_fail = set(always_fail)

    def stock_list(self):
        return pd.DataFrame({"symbol": ["600031", "000001"], "name": ["三一重工", "平安银行"]})

    def trading_calendar(self):
        return pd.DataFrame(
            {
                "date": pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"),
                "is_trading_day": 1,
            }
        )

    def earnings_cross_section(self, period):
        return pd.DataFrame(
            {
                "symbol": ["600031"],
                "name": ["三一重工"],
                "industry": ["工程机械"],
                "eps": [0.5],
                "revenue": [8e10],
                "net_profit": [1e9],
                "roe": [0.08],
                "announcement_date": ["2025-04-20"],
            }
        )

    def market_snapshot(self):
        return pd.DataFrame(
            {
                "symbol": ["600031", "000001"],
                "name": ["三一重工", "平安银行"],
                "close": [10.0, None],
                "pe_dynamic": [12.0, 5.0],
                "pb": [1.2, 0.5],
                "total_mv": [8e10, 2e11],
            }
        )

    def daily_history(self, symbol, start, end, *, adjust="qfq"):
        self.calls.append((symbol, start, end, adjust))
        if symbol in self.always_fail:
            raise RuntimeError("所有日线数据源均失败")
        if symbol in self.fail_symbols:
            self.fail_symbols.discard(symbol)
            raise RuntimeError("限流")
        days = pd.date_range(f"{start[:4]}-{start[4:6]}-{start[6:]}", periods=3)
        return pd.DataFrame(
            {
                "date": days.strftime("%Y-%m-%d"),
                "open": [10.0] * 3,
                "close": [10.0, 10.1, 10.2],
                "volume": [1000] * 3,
            }
        )


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "processed" / "test.db") as store:
        yield store


def test_quarter_periods():
    assert quarter_periods([2024]) == ["20240331", "20240630", "20240930", "20241231"]


def test_ingest_stocks_archive(store):
    summary = ingest_stocks(store, FakeProvider(), archive=True, day="2026-12-11")
    assert summary["total"] == 2 and summary["new_symbols"] == 2
    assert summary["archived"] == 2
    assert store.universe_asof("2026-12-11") == ["000001", "600031"]
    info = store.info_asof("2026-12-11").set_index("symbol")
    assert info.loc["600031", "name"] == "三一重工"
    # 重跑幂等:不再新增身份
    again = ingest_stocks(store, FakeProvider(), archive=True, day="2026-12-11")
    assert again["new_symbols"] == 0


def test_ingest_calendar(store):
    summary = ingest_calendar(store, FakeProvider())
    assert summary["total"] == 11
    assert summary["start"] == "2026-12-01"


def test_ingest_earnings_idempotent(store):
    provider = FakeProvider()
    first = ingest_earnings(store, provider, ["20241231"])
    assert first["inserted"] == 1
    again = ingest_earnings(store, provider, ["20241231"])
    assert again["inserted"] == 0
    reports = store.earnings_asof("2025-04-21")
    assert reports.iloc[0]["report_period"] == "2024-12-31"
    assert reports.iloc[0]["roe"] == 0.08
    info = store.info_asof(pd.Timestamp.now().strftime("%Y-%m-%d")).set_index("symbol")
    assert info.loc["600031", "industry_name"] == "工程机械"


def test_ingest_snapshot_null_price(store):
    summary = ingest_snapshot(store, FakeProvider(), day="2026-12-11")
    assert summary["total"] == 2
    frame = store.snapshot("2026-12-11").set_index("symbol")
    assert frame.loc["600031", "pe_dynamic"] == 12.0
    assert pd.isna(frame.loc["000001", "close"])  # 停牌 NaN 不造数
    assert pd.isna(frame.loc["600031", "pe_ttm"])  # 源缺字段留 NULL


def test_ingest_daily_incremental_and_retry(store):
    provider = FakeProvider(fail_symbols=["000001"])
    first = ingest_daily(
        store,
        provider,
        ["600031", "000001"],
        start="20261201",
        end="20261211",
        pause=0,
        sleep=lambda _: None,
    )
    assert first["succeeded"] == ["600031", "000001"]  # 000001 限流重试后成功
    assert first["rows"] == 12  # 2 股 x 3 天 x 双口径
    assert len(store.prices(adjust="raw")) == 6
    assert len(store.prices(adjust="hfq")) == 6
    # 二次增量:起点收敛到最近几天重校验窗口,而非全量重拉
    provider.calls.clear()
    second = ingest_daily(
        store,
        provider,
        ["600031"],
        end="20261211",
        pause=0,
        sleep=lambda _: None,
    )
    assert second["succeeded"] == ["600031"]
    assert all(call[1] >= "20261120" for call in provider.calls)


def test_ingest_daily_failure_logged(store):
    provider = FakeProvider(always_fail=["000001"])
    summary = ingest_daily(
        store,
        provider,
        ["000001"],
        start="20261201",
        pause=0,
        sleep=lambda _: None,
    )
    assert summary["failed"] == ["000001"]
    issues = store.issues()
    assert issues.iloc[0]["issue_type"] == "fetch_failed"
    jobs = store._query("SELECT * FROM ingestion_jobs")
    assert jobs.iloc[0]["status"] == "failed"


def test_ingest_daily_requires_start_for_new_symbol(store):
    summary = ingest_daily(store, FakeProvider(), ["600031"], pause=0, sleep=lambda _: None)
    assert summary["failed"] == ["600031"]
    assert summary["rows"] == 0


def test_sync_ledger_idempotent(store, tmp_path):
    ledger = Ledger(cash=100_000)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-10")
    ledger.record_fill(side="sell", symbol="600031", shares=1000, price=11.0, day="2026-12-11")
    first = sync_ledger(store, ledger, "ledger")
    assert first["synced"] == 2 and first["skipped"] == 0
    assert first["cash_fen"] == round(ledger.cash * 100)
    second = sync_ledger(store, ledger, "ledger")
    assert second["synced"] == 0 and second["skipped"] == 2
    fills = store._query("SELECT * FROM fills ORDER BY fill_id")
    assert len(fills) == 2
    assert fills.iloc[1]["realized_pnl_fen"] == round(ledger.transactions[1]["realized_pnl"] * 100)
    account = store._query("SELECT * FROM accounts").iloc[0]
    assert account["cash_fen"] == round(ledger.cash * 100)


def test_ingest_daily_repairs_missing_adjust(store):
    # 首轮只入 raw;次轮 both 无 --start:hfq 用 raw 最早日期推断起点补齐
    provider = FakeProvider()
    ingest_daily(
        store,
        provider,
        ["600031"],
        start="20261201",
        end="20261211",
        adjust="raw",
        pause=0,
        sleep=lambda _: None,
    )
    assert len(store.prices(adjust="hfq")) == 0
    provider.calls.clear()
    summary = ingest_daily(
        store,
        provider,
        ["600031"],
        end="20261211",
        pause=0,
        sleep=lambda _: None,
    )
    assert summary["succeeded"] == ["600031"]
    hfq_calls = [call for call in provider.calls if call[3] == "hfq"]
    # hfq 从 raw 已知最早日期补齐(raw 重校验可能把最早日期前移,动态取)
    earliest_raw = store.earliest_date("daily_prices", "600031", adjust="").replace("-", "")
    assert hfq_calls and hfq_calls[0][1] == earliest_raw
    assert len(store.prices(adjust="hfq")) == 3


def test_ingest_daily_success_resolves_prior_failure(store):
    ingest_daily(
        store,
        FakeProvider(always_fail=["000001"]),
        ["000001"],
        start="20261201",
        pause=0,
        sleep=lambda _: None,
    )
    assert len(store.issues(status="unresolved")) == 1
    summary = ingest_daily(
        store,
        FakeProvider(),
        ["000001"],
        start="20261201",
        pause=0,
        sleep=lambda _: None,
    )
    assert summary["succeeded"] == ["000001"]
    assert store.issues(status="unresolved").empty  # 补漏成功自动闭环
    assert len(store.issues(status="resolved")) == 1


def test_ingest_daily_keyboard_interrupt_marks_partial(store):
    class InterruptingProvider(FakeProvider):
        def daily_history(self, symbol, start, end, *, adjust="qfq"):
            if symbol == "000001":
                raise KeyboardInterrupt
            return super().daily_history(symbol, start, end, adjust=adjust)

    summary = ingest_daily(
        store,
        InterruptingProvider(),
        ["600031", "000001"],
        start="20261201",
        pause=0,
        sleep=lambda _: None,
    )
    assert summary["interrupted"] is True
    assert summary["succeeded"] == ["600031"]
    assert len(store.prices(adjust="raw")) == 3  # 中断前的进度已持久化
    job = store._query("SELECT * FROM ingestion_jobs").iloc[0]
    assert job["status"] == "partial"
    assert "中断" in job["error_message"]


def test_start_job_closes_stale_running(store):
    first = store.start_job("daily")
    second = store.start_job("daily")
    jobs = store._query("SELECT * FROM ingestion_jobs ORDER BY job_id").set_index("job_id")
    assert jobs.loc[first, "status"] == "partial"
    assert jobs.loc[second, "status"] == "running"


def test_ingest_earnings_filters_non_a_share(store):
    store.upsert(
        "symbols_history",
        pd.DataFrame({"date": ["2026-12-11"], "symbol": ["920001"], "name": ["北交所样例"]}),
    )

    class MixedProvider(FakeProvider):
        def earnings_cross_section(self, period):
            return pd.DataFrame(
                {
                    "symbol": ["600031", "600001", "830001", "200011", "920001"],
                    "name": ["三一重工", "退市样例", "新三板样例", "B股样例", "北交所样例"],
                    "industry": ["工程机械"] * 5,
                    "revenue": [1e9] * 5,
                    "announcement_date": ["2025-04-20"] * 5,
                }
            )

    summary = ingest_earnings(store, MixedProvider(), ["20241231"])
    assert summary["inserted"] == 3  # 600031 + 退市A股600001 + 归档内北交所920001
    symbols = set(store._query("SELECT symbol FROM financial_reports")["symbol"])
    assert symbols == {"600031", "600001", "920001"}


def test_ingest_daily_drops_invalid_rows(store):
    """close<=0/负成交量的坏行被剔除并留痕,不再触发 CHECK 约束打断任务。"""

    class DirtyProvider(FakeProvider):
        def daily_history(self, symbol, start, end, *, adjust="qfq"):
            frame = super().daily_history(symbol, start, end, adjust=adjust)
            bad = frame.iloc[[0]].copy()
            bad["close"] = 0.0
            negative = frame.iloc[[1]].copy()
            negative["volume"] = -1
            return pd.concat([frame, bad, negative], ignore_index=True)

    summary = ingest_daily(store, DirtyProvider(), ["600031"], start="20261201", pause=0)
    assert summary["succeeded"] == ["600031"]
    assert summary["rows"] == 6  # 剔除 close=0 与负量各 1 行,余 3 行 × 双口径
    issues = store.issues(symbol="600031")
    assert "invalid_rows" in set(issues["issue_type"])


class DividendProvider:
    """分红假源:000001 永远限流,其余返回一条已实施事件。"""

    def __init__(self, fail_symbols=("000001",)):
        self.calls = []
        self.fail_symbols = set(fail_symbols)

    def dividend_events(self, symbol):
        self.calls.append(symbol)
        if symbol in self.fail_symbols:
            raise RuntimeError("限流")
        return pd.DataFrame(
            {
                "symbol": [symbol],
                "source_event_id": [f"{symbol}:2023-12-31:2024-04-01"],
                "announcement_date": ["2024-04-01"],
                "ex_date": ["2024-06-20"],
                "cash_dividend_per_share": [0.5],
                "status": ["implemented"],
            }
        )


def test_ingest_dividends_retry_and_idempotent(store):
    provider = DividendProvider()
    summary = ingest_dividends(store, provider, ["600031", "000001"], pause=0)
    assert summary["rows"] == 1
    assert summary["succeeded"] == ["600031"]
    assert summary["failed"] == ["000001"]
    assert provider.calls.count("000001") == 2  # 失败重试一次
    issues = store.issues(status="unresolved")
    assert set(issues["dataset"]) == {"dividends"}
    fixed = DividendProvider(fail_symbols=())
    again = ingest_dividends(store, fixed, ["600031", "000001"], pause=0)
    assert again["rows"] == 1  # 600031 未变跳过,000001 新增
    assert again["failed"] == []
    assert store.issues(status="unresolved").empty  # 成功自动解决历史失败


def test_ingest_dividends_provider_crash_does_not_abort(store):
    """单股接口异常(TypeError 等)只记失败,不中断全市场采集。"""

    class CrashingProvider(DividendProvider):
        def dividend_events(self, symbol):
            if symbol == "000002":
                raise TypeError("'NoneType' object is not subscriptable")
            return super().dividend_events(symbol)

    provider = CrashingProvider(fail_symbols=())
    summary = ingest_dividends(store, provider, ["600031", "000002", "600519"], pause=0)
    assert summary["succeeded"] == ["600031", "600519"]
    assert summary["failed"] == ["000002"]
    issues = store.issues(status="unresolved")
    assert list(issues["symbol"]) == ["000002"]
