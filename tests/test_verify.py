"""verify_daily 测试:日历缺口 / 在线比对 / 修复 / 完整性标记(纯本地,不触网)。"""

import pandas as pd
import pytest

from freedomquant.data.store import Store
from freedomquant.data.verify import verify_daily

ALL_DAYS = list(pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"))


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.db") as opened:
        opened.upsert(
            "trading_calendar",
            pd.DataFrame({"date": ALL_DAYS, "is_trading_day": 1}),
        )
        opened.ensure_symbols({"600031": None, "000001": None})
        opened.upsert(
            "symbols_history",
            pd.DataFrame(
                {
                    "date": ["2026-12-11"] * 2,
                    "symbol": ["600031", "000001"],
                    "name": ["三一重工", "平安银行"],
                }
            ),
        )
        yield opened


def _raw(symbol, days, close=10.0):
    return pd.DataFrame(
        {
            "symbol": [symbol] * len(days),
            "date": days,
            "adjust": [""] * len(days),
            "close": [close] * len(days),
            "volume": [1000] * len(days),
            "fetched_at": ["2026-12-11 17:00:00"] * len(days),
        }
    )


def _seed(store, absent=None):
    absent = absent or {}
    for symbol in ("600031", "000001"):
        days = [day for day in ALL_DAYS if day not in absent.get(symbol, ())]
        store.upsert("daily_prices", _raw(symbol, days))


class FakeVerifyProvider:
    """按窗口返回日线;可控制缺失日期(停牌)/收盘价漂移/取数失败。"""

    def __init__(self, absent=None, drift=None, fail=()):
        self.absent = absent or {}
        self.drift = drift or {}
        self.fail = set(fail)
        self.calls = []

    def daily_history(self, symbol, start, end, *, adjust="qfq", sources=None):
        self.calls.append(symbol)
        if symbol in self.fail:
            raise RuntimeError("数据源限流")
        begin = f"{start[:4]}-{start[4:6]}-{start[6:]}"
        finish = f"{end[:4]}-{end[4:6]}-{end[6:]}"
        days = [
            day
            for day in ALL_DAYS
            if begin <= day <= finish and day not in self.absent.get(symbol, ())
        ]
        close = self.drift.get(symbol, 10.0)
        return pd.DataFrame(
            {"date": days, "close": [close] * len(days), "volume": [1000] * len(days)}
        )


def test_offline_complete_marks(store):
    _seed(store)
    result = verify_daily(store)
    assert result["status"] == "complete"
    assert result["mode"] == "calendar"
    assert result["end"] == "2026-12-11"
    assert result["checked"] == 2
    assert store.verified_until() == "2026-12-11"


def test_offline_gaps_and_no_history(store):
    _seed(store, absent={"600031": ("2026-12-09",)})
    store.ensure_symbols({"300750": None})
    store.upsert(
        "symbols_history",
        pd.DataFrame({"date": ["2026-12-11"], "symbol": ["300750"], "name": ["宁德时代"]}),
    )
    result = verify_daily(store)
    assert result["status"] == "gaps"
    assert result["gaps"] == {"600031": ["2026-12-09"]}
    assert result["no_history"] == ["300750"]
    assert store.verified_until() is None  # 有缺口不打标记


def test_online_confirms_suspension(store):
    _seed(store, absent={"600031": ("2026-12-09",)})
    provider = FakeVerifyProvider(absent={"600031": ("2026-12-09",)})
    result = verify_daily(store, provider, online=True, pause=0, sleep=lambda _: None)
    assert result["status"] == "complete"
    assert result["confirmed_absent_days"] == 1
    assert "600031" in provider.calls  # 缺口股必查


def test_online_confirmed_missing_and_repair(store):
    _seed(store, absent={"600031": ("2026-12-09",)})
    provider = FakeVerifyProvider()  # 接口有 12-09,库缺 → 确认缺失
    plain = verify_daily(store, provider, online=True, pause=0, sleep=lambda _: None)
    assert plain["status"] == "gaps"
    assert plain["gaps"] == {"600031": ["2026-12-09"]}
    fixed = verify_daily(store, provider, online=True, repair=True, pause=0, sleep=lambda _: None)
    assert fixed["status"] == "complete"
    assert fixed["repaired"] == 1
    assert store.missing_trading_dates("600031", "2026-12-01", "2026-12-11") == []


def test_online_value_mismatch_and_repair(store):
    _seed(store)
    provider = FakeVerifyProvider(drift={"600031": 10.5})
    result = verify_daily(store, provider, online=True, pause=0, sleep=lambda _: None)
    assert result["status"] == "mismatch"
    assert result["mismatch_count"] == len(ALL_DAYS)
    issues = store.issues(symbol="600031", status="unresolved")
    assert (issues["issue_type"] == "value_mismatch").any()
    fixed = verify_daily(store, provider, online=True, repair=True, pause=0, sleep=lambda _: None)
    assert fixed["status"] == "complete"
    assert store.issues(symbol="600031", status="unresolved").empty
    assert (store.prices(["600031"], adjust="raw")["close"] == 10.5).all()


def test_online_extra_rows_not_repaired(store):
    _seed(store)
    provider = FakeVerifyProvider(absent={"600031": ("2026-12-09",)})  # 库比接口多一天
    result = verify_daily(store, provider, online=True, repair=True, pause=0, sleep=lambda _: None)
    assert result["status"] == "mismatch"
    assert result["mismatches"][0]["kind"] == "extra_rows"
    issues = store.issues(symbol="600031", status="unresolved")
    assert (issues["issue_type"] == "extra_rows").any()


def test_online_sample_selection_and_failures(store):
    _seed(store, absent={"600031": ("2026-12-09",)})
    provider = FakeVerifyProvider(fail=("000001",))
    result = verify_daily(store, provider, online=True, sample=1, pause=0, sleep=lambda _: None)
    assert sorted(set(provider.calls)) == ["000001", "600031"]  # 缺口股 + 抽样干净股
    assert result["online_failed"] == ["000001"]
    assert result["status"] == "gaps"  # 缺口未经接口确认,仍不标记
    everything = FakeVerifyProvider()
    full = verify_daily(store, everything, online=True, sample=0, pause=0, sleep=lambda _: None)
    assert sorted(everything.calls) == ["000001", "600031"]
    assert full["online_checked"] == 2


def test_verify_validation(store):
    _seed(store)
    with pytest.raises(ValueError, match="--online"):
        verify_daily(store, repair=True)
    with pytest.raises(ValueError, match="provider"):
        verify_daily(store, online=True)
    with pytest.raises(ValueError, match="sample"):
        verify_daily(store, FakeVerifyProvider(), online=True, sample=-1)
    with pytest.raises(ValueError, match="晚于"):
        verify_daily(store, start="20261211", end="20261201")


def test_online_progress_callback(store):
    _seed(store, absent={"600031": ("2026-12-09",)})
    provider = FakeVerifyProvider()
    seen = []
    verify_daily(
        store,
        provider,
        online=True,
        sample=0,
        pause=0,
        sleep=lambda _: None,
        progress=lambda done, total, symbol: seen.append((done, total, symbol)),
    )
    assert [done for done, _, _ in seen] == [1, 2]
    assert all(total == 2 for _, total, _ in seen)
    assert sorted(symbol for _, _, symbol in seen) == ["000001", "600031"]
