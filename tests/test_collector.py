"""并行采集器测试:FakeProvider 替代网络,验证限速/源轮询/续传/中断。"""

import threading
import time

import pandas as pd
import pytest

from freedomquant.data.collector import RateLimiter, collect_daily
from freedomquant.data.store import Store


class FakeDailyProvider:
    """线程安全的假日线源:记录 sources 参数;可控失败/中断。"""

    def __init__(self, fail_symbols=(), always_fail=(), interrupt_symbols=()):
        self.calls = []
        self.lock = threading.Lock()
        self.fail_symbols = set(fail_symbols)
        self.always_fail = set(always_fail)
        self.interrupt_symbols = set(interrupt_symbols)
        self.seen = set()

    def daily_history(self, symbol, start, end, *, adjust="qfq", sources=None):
        with self.lock:
            self.calls.append((symbol, start, end, adjust, sources))
            first_call = symbol not in self.seen
            self.seen.add(symbol)
        if symbol in self.interrupt_symbols:
            raise KeyboardInterrupt
        if symbol in self.always_fail or (symbol in self.fail_symbols and first_call):
            raise RuntimeError("数据源限流")
        dates = pd.date_range(f"{start[:4]}-{start[4:6]}-{start[6:]}", periods=3)
        return pd.DataFrame(
            {
                "date": dates.strftime("%Y-%m-%d"),
                "open": [10.0] * 3,
                "high": [11.0] * 3,
                "low": [9.0] * 3,
                "close": [10.5] * 3,
                "volume": [1000] * 3,
                "amount": [1e6] * 3,
                "change_pct": [0.5] * 3,
            }
        )


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.db") as opened:
        yield opened


def test_collect_parallel_success(store):
    provider = FakeDailyProvider()
    symbols = ["600031", "000001", "300750"]
    summary = collect_daily(
        store, provider, symbols, workers=3, interval=0, start="20261201", sleep=lambda _: None
    )
    assert sorted(summary["succeeded"]) == sorted(symbols)
    assert summary["failed"] == []
    assert summary["rows"] == 18  # 3 股 × 2 口径 × 3 天
    assert summary["interrupted"] is False
    assert len(store.prices(symbols, adjust="raw")) == 9
    assert len(store.prices(symbols, adjust="hfq")) == 9
    assert all(call[4] is not None for call in provider.calls)  # 默认开启源轮询
    jobs, _ = store.read_table("ingestion_jobs", limit=1)
    assert jobs.iloc[0]["status"] == "done"


def test_collect_source_rotation(store):
    provider = FakeDailyProvider()
    collect_daily(store, provider, ["600031", "000001"], workers=2, interval=0, start="20261201")
    orders = {call[4] for call in provider.calls}
    assert orders == {
        ("em", "tx", "sina"),
        ("tx", "sina", "em"),
        ("sina", "em", "tx"),
    }


def test_collect_rotation_disabled(store):
    provider = FakeDailyProvider()
    collect_daily(
        store, provider, ["600031"], workers=1, interval=0, start="20261201", rotate=False
    )
    assert all(call[4] is None for call in provider.calls)


def test_collect_retry_once_then_success(store):
    store.ensure_symbols({"600031": None})
    store.log_issue(
        {
            "dataset": "daily_prices",
            "symbol": "600031",
            "issue_type": "fetch_failed",
            "severity": "error",
            "description": "上次限流",
        }
    )
    provider = FakeDailyProvider(fail_symbols={"600031"})
    summary = collect_daily(store, provider, ["600031"], workers=1, interval=0, start="20261201")
    assert summary["succeeded"] == ["600031"]
    assert len(provider.calls) == 3  # 首次失败 + 重试成功 + 另一口径
    issues = store.issues(symbol="600031")
    assert (issues["status"] == "resolved").all()  # 成功后自动闭环历史失败


def test_collect_always_fail_records_issue(store):
    provider = FakeDailyProvider(always_fail={"000001"})
    summary = collect_daily(
        store, provider, ["600031", "000001"], workers=2, interval=0, start="20261201"
    )
    assert summary["succeeded"] == ["600031"]
    assert summary["failed"] == ["000001"]
    issues = store.issues(symbol="000001", status="unresolved")
    assert list(issues["issue_type"]) == ["fetch_failed"]
    assert len([call for call in provider.calls if call[0] == "000001"]) == 4  # 每口径重试一次
    jobs, _ = store.read_table("ingestion_jobs", limit=1)
    assert jobs.iloc[0]["status"] == "partial"


def test_collect_missing_start(store):
    provider = FakeDailyProvider()
    summary = collect_daily(store, provider, ["600031"], workers=2, interval=0)
    assert summary["failed"] == ["600031"]
    assert provider.calls == []
    issues = store.issues(symbol="600031", status="unresolved")
    assert list(issues["issue_type"]) == ["missing_start"]


def test_collect_incremental_recheck(store):
    provider = FakeDailyProvider()
    collect_daily(store, provider, ["600031"], workers=1, interval=0, start="20261201")
    provider.calls.clear()
    summary = collect_daily(store, provider, ["600031"], workers=1, interval=0)
    assert summary["succeeded"] == ["600031"]
    # 最新 2026-12-03 往前 12 个自然日 = 2026-11-21,重校验窗口起点
    assert {call[1] for call in provider.calls} == {"20261121"}


def test_collect_keyboard_interrupt_partial(store):
    provider = FakeDailyProvider(interrupt_symbols={"000001"})
    summary = collect_daily(
        store,
        provider,
        ["600031", "000001", "300750"],
        workers=1,
        interval=0,
        start="20261201",
    )
    assert summary["interrupted"] is True
    assert summary["succeeded"] == ["600031"]  # 中断前完成的股票已落库
    assert len(store.prices(["600031"], adjust="raw")) == 3
    jobs, _ = store.read_table("ingestion_jobs", limit=1)
    assert jobs.iloc[0]["status"] == "partial"
    assert "中断" in jobs.iloc[0]["error_message"]


def test_collect_validates_arguments(store):
    with pytest.raises(ValueError):
        collect_daily(store, FakeDailyProvider(), ["600031"], adjust="qfq")
    with pytest.raises(ValueError):
        collect_daily(store, FakeDailyProvider(), ["600031"], workers=0)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_rate_limiter_spacing():
    clock = FakeClock()
    limiter = RateLimiter(0.5, sleep=clock.sleep, monotonic=clock.monotonic)
    for _ in range(3):
        limiter.acquire()
    assert clock.sleeps == [0.5, 0.5]  # 首次立即,后续每次等满间隔
    assert clock.now == pytest.approx(1.0)


def test_rate_limiter_zero_interval():
    clock = FakeClock()
    limiter = RateLimiter(0, sleep=clock.sleep, monotonic=clock.monotonic)
    for _ in range(5):
        limiter.acquire()
    assert clock.sleeps == []


def test_rate_limiter_threaded_pacing():
    limiter = RateLimiter(0.01)

    def worker():
        for _ in range(3):
            limiter.acquire()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # 12 次请求至少 11 个间隔;留调度余量,只验证并行不会突破全局节奏
    assert time.monotonic() - started >= 0.09


def test_collect_drops_invalid_rows(store):
    class DirtyProvider(FakeDailyProvider):
        def daily_history(self, symbol, start, end, *, adjust="qfq", sources=None):
            frame = super().daily_history(symbol, start, end, adjust=adjust, sources=sources)
            bad = frame.iloc[[0]].copy()
            bad["close"] = 0.0
            return pd.concat([frame, bad], ignore_index=True)

    summary = collect_daily(
        store, DirtyProvider(), ["600031"], workers=1, interval=0, start="20261201"
    )
    assert summary["succeeded"] == ["600031"]
    assert summary["rows"] == 6  # 每股每口径剔除 1 行 close=0
    issues = store.issues(symbol="600031")
    assert "invalid_rows" in set(issues["issue_type"])


class RangeDailyProvider:
    """按请求区间返回完整日线的假数据源;可剔除指定日期模拟停牌。"""

    def __init__(self, absent=None):
        self.calls = []
        self.absent = absent or {}

    def daily_history(self, symbol, start, end, *, adjust="qfq", sources=None):
        self.calls.append((symbol, start, end, adjust))
        days = pd.date_range(
            f"{start[:4]}-{start[4:6]}-{start[6:]}", f"{end[:4]}-{end[4:6]}-{end[6:]}"
        ).strftime("%Y-%m-%d")
        days = [day for day in days if day not in self.absent.get(symbol, ())]
        return pd.DataFrame(
            {"date": days, "close": [10.0] * len(days), "volume": [1000] * len(days)}
        )


def _raw_row(symbol, day):
    return pd.DataFrame(
        {
            "symbol": [symbol],
            "date": [day],
            "adjust": [""],
            "close": [10.0],
            "volume": [1000],
            "fetched_at": ["2026-12-11 17:00:00"],
        }
    )


def _seed_catchup(store):
    store.upsert(
        "trading_calendar",
        pd.DataFrame(
            {
                "date": pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"),
                "is_trading_day": 1,
            }
        ),
    )
    store.ensure_symbols({"600031": None, "000001": None, "300750": None})
    for day in pd.date_range("2026-12-01", "2026-12-08").strftime("%Y-%m-%d"):
        store.upsert("daily_prices", _raw_row("600031", day))
    for day in pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"):
        store.upsert("daily_prices", _raw_row("000001", day))


def test_catchup_only_fetches_gap_symbols(store):
    from freedomquant.data.collector import collect_catchup

    _seed_catchup(store)
    provider = RangeDailyProvider()
    summary = collect_catchup(
        store,
        provider,
        ["600031", "000001", "300750"],
        days=10,
        end="20261211",
        workers=2,
        interval=0,
        sleep=lambda _: None,
    )
    assert summary["window"] == ["2026-12-02", "2026-12-11"]
    assert summary["gap_symbols"] == ["600031"]
    assert summary["no_history"] == ["300750"]
    assert summary["fetch"]["succeeded"] == ["600031"]
    assert summary["remaining"] == {}
    assert {call[0] for call in provider.calls} == {"600031"}  # 已跟上的不碰
    assert all(call[1] == "20261202" for call in provider.calls)  # 整窗重取


def test_catchup_no_gaps_skips_fetch(store):
    from freedomquant.data.collector import collect_catchup

    _seed_catchup(store)
    provider = RangeDailyProvider()
    summary = collect_catchup(
        store, provider, ["000001"], days=10, end="20261211", interval=0, sleep=lambda _: None
    )
    assert summary["fetch"] is None
    assert summary["gap_symbols"] == []
    assert provider.calls == []


def test_catchup_reports_remaining_gaps(store):
    from freedomquant.data.collector import collect_catchup

    _seed_catchup(store)
    provider = RangeDailyProvider(absent={"600031": ("2026-12-10",)})  # 12-10 停牌
    summary = collect_catchup(
        store,
        provider,
        ["600031"],
        days=10,
        end="20261211",
        interval=0,
        sleep=lambda _: None,
    )
    assert summary["remaining"] == {"600031": ["2026-12-10"]}
