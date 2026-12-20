"""quant ingest / quant db 命令组测试:mock 数据源 + 临时 SQLite,不触网。"""

import os
import re

import pandas as pd
import pytest
from typer.testing import CliRunner

from freedomquant.cli import app
from freedomquant.data.akshare_provider import AkShareProvider
from freedomquant.data.store import Store

runner = CliRunner()


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    os.environ["COLUMNS"] = "200"


@pytest.fixture()
def db(tmp_path):
    return tmp_path / "processed" / "test.db"


@pytest.fixture(autouse=True)
def mock_provider(monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "stock_list",
        lambda self: pd.DataFrame(
            {"symbol": ["600031", "000001"], "name": ["三一重工", "平安银行"]}
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "trading_calendar",
        lambda self: pd.DataFrame(
            {
                "date": pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"),
                "is_trading_day": 1,
            }
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "earnings_cross_section",
        lambda self, period: pd.DataFrame(
            {
                "symbol": ["600031"],
                "name": ["三一重工"],
                "industry": ["工程机械"],
                "revenue": [8e10],
                "net_profit": [1e9],
                "roe": [0.08],
                "announcement_date": ["2025-04-20"],
            }
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "market_snapshot",
        lambda self: pd.DataFrame(
            {"symbol": ["600031"], "name": ["三一重工"], "close": [10.0], "pb": [1.2]}
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq": pd.DataFrame(
            {
                "date": pd.date_range(f"{start[:4]}-{start[4:6]}-{start[6:]}", periods=3).strftime(
                    "%Y-%m-%d"
                ),
                "close": [10.0, 10.1, 10.2],
                "volume": [1000] * 3,
            }
        ),
    )


def test_ingest_stocks_and_calendar(db):
    result = runner.invoke(app, ["ingest", "stocks", "--archive", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "2" in strip_ansi(result.output)
    result = runner.invoke(app, ["ingest", "calendar", "--db", str(db)])
    assert result.exit_code == 0, result.output
    with Store(db) as store:
        assert store.universe_asof("2026-12-13") == ["000001", "600031"]
        assert store.latest_date("daily_prices") is None


def test_ingest_earnings_versions_and_validation(db):
    result = runner.invoke(app, ["ingest", "earnings", "--period", "20241231", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "1" in strip_ansi(result.output)
    again = runner.invoke(app, ["ingest", "earnings", "--period", "20241231", "--db", str(db)])
    assert again.exit_code == 0
    assert "0" in strip_ansi(again.output)
    bad = runner.invoke(app, ["ingest", "earnings", "--period", "2024", "--db", str(db)])
    assert bad.exit_code != 0
    both = runner.invoke(
        app,
        ["ingest", "earnings", "--period", "20241231", "--backfill", "2024-2025", "--db", str(db)],
    )
    assert both.exit_code != 0
    backfill = runner.invoke(
        app, ["ingest", "earnings", "--backfill", "2024-2024", "--db", str(db)]
    )
    assert backfill.exit_code == 0, backfill.output


def test_ingest_daily_and_snapshot(db):
    result = runner.invoke(
        app,
        ["ingest", "daily", "-s", "600031", "--start", "20261201", "--pause", "0", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    with Store(db) as store:
        assert len(store.prices(adjust="raw")) == 3
        assert len(store.prices(adjust="hfq")) == 3
    result = runner.invoke(app, ["ingest", "snapshot", "--db", str(db)])
    assert result.exit_code == 0, result.output
    conflict = runner.invoke(app, ["ingest", "daily", "-s", "600031", "--all", "--db", str(db)])
    assert conflict.exit_code != 0
    neither = runner.invoke(app, ["ingest", "daily", "--db", str(db)])
    assert neither.exit_code != 0


def test_ingest_daily_all_requires_stocks(db):
    result = runner.invoke(app, ["ingest", "daily", "--all", "--db", str(db)])
    assert result.exit_code == 1
    assert "ingest stocks" in strip_ansi(result.output)


def test_db_status_and_issues(db):
    missing = runner.invoke(app, ["db", "status", "--db", str(db)])
    assert missing.exit_code == 1
    runner.invoke(app, ["ingest", "stocks", "--db", str(db)])
    result = runner.invoke(app, ["db", "status", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "symbols" in strip_ansi(result.output)
    issues = runner.invoke(app, ["db", "issues", "--db", str(db)])
    assert issues.exit_code == 0
    assert "没有匹配" in strip_ansi(issues.output)


def test_db_sync_ledger_idempotent(db, tmp_path):
    state = tmp_path / "ledger.json"
    assert (
        runner.invoke(app, ["account", "init", "--cash", "100000", "--state", str(state)]).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "account",
                "fill",
                "buy",
                "600031",
                "1000",
                "10.0",
                "--date",
                "2026-12-10",
                "--state",
                str(state),
            ],
        ).exit_code
        == 0
    )
    first = runner.invoke(app, ["db", "sync-ledger", "--state", str(state), "--db", str(db)])
    assert first.exit_code == 0, first.output
    assert "1" in strip_ansi(first.output)
    second = runner.invoke(app, ["db", "sync-ledger", "--state", str(state), "--db", str(db)])
    assert second.exit_code == 0
    with Store(db) as store:
        fills = store._query("SELECT * FROM fills")
        assert len(fills) == 1
        assert fills.iloc[0]["source"] == "ledger_sync"


def test_db_backup_and_manifest(db, tmp_path):
    runner.invoke(app, ["ingest", "stocks", "--db", str(db)])
    dest = tmp_path / "backup.db"
    result = runner.invoke(app, ["db", "backup", "--dest", str(dest), "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert dest.exists()
    result = runner.invoke(app, ["db", "manifest", "--snapshot", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "数据版本 #1" in strip_ansi(result.output)
    with Store(db) as store:
        assert store.manifest(1)["snapshot_path"]


def test_db_init_creates_and_idempotent(db):
    assert not db.exists()
    first = runner.invoke(app, ["db", "init", "--db", str(db)])
    assert first.exit_code == 0, first.output
    assert db.exists()
    assert "已创建" in strip_ansi(first.output)
    with Store(db) as store:
        status = store.status()
        assert status["schema_version"] == 4
        assert "daily_prices" in status["row_counts"]
        assert "financial_reports" in status["row_counts"]
    second = runner.invoke(app, ["db", "init", "--db", str(db)])
    assert second.exit_code == 0
    assert "已存在" in strip_ansi(second.output)


def test_ingest_daily_retry_failed(db):
    empty = runner.invoke(app, ["ingest", "daily", "--retry-failed", "--db", str(db)])
    assert empty.exit_code == 0
    assert "没有待补漏" in strip_ansi(empty.output)
    with Store(db) as store:
        store.log_issue(
            {
                "dataset": "daily_prices",
                "symbol": "000001",
                "issue_type": "fetch_failed",
                "severity": "error",
            }
        )
    result = runner.invoke(
        app,
        [
            "ingest",
            "daily",
            "--retry-failed",
            "--start",
            "20261201",
            "--pause",
            "0",
            "--db",
            str(db),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "补漏 1 只" in strip_ansi(result.output)
    with Store(db) as store:
        assert store.issues(status="unresolved").empty
        assert len(store.prices(symbols=["000001"], adjust="raw")) == 3
    conflict = runner.invoke(app, ["ingest", "daily", "--retry-failed", "--all", "--db", str(db)])
    assert conflict.exit_code != 0


def _seed_daily(db, absent=None):
    """直接写库打底:日历 + 股票池归档 + 两只股票的全窗口日线。"""
    absent = absent or {}
    days = list(pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"))
    with Store(db) as store:
        store.upsert("trading_calendar", pd.DataFrame({"date": days, "is_trading_day": 1}))
        store.ensure_symbols({"600031": None, "000001": None})
        store.upsert(
            "symbols_history",
            pd.DataFrame(
                {
                    "date": ["2026-12-11"] * 2,
                    "symbol": ["600031", "000001"],
                    "name": ["三一重工", "平安银行"],
                }
            ),
        )
        for symbol in ("600031", "000001"):
            for day in days:
                if day in absent.get(symbol, ()):
                    continue
                store.upsert(
                    "daily_prices",
                    pd.DataFrame(
                        {
                            "symbol": [symbol],
                            "date": [day],
                            "adjust": [""],
                            "close": [10.0],
                            "volume": [1000],
                            "fetched_at": ["2026-12-11 17:00:00"],
                        }
                    ),
                )


def test_ingest_catchup_fills_gaps(db, monkeypatch):
    _seed_daily(db, absent={"600031": ("2026-12-09", "2026-12-10", "2026-12-11")})
    calls = []

    def fake_daily(self, symbol, start, end, *, adjust="qfq", sources=None):
        calls.append(symbol)
        dates = pd.date_range(
            f"{start[:4]}-{start[4:6]}-{start[6:]}", f"{end[:4]}-{end[4:6]}-{end[6:]}"
        ).strftime("%Y-%m-%d")
        return pd.DataFrame(
            {"date": dates, "close": [10.0] * len(dates), "volume": [1000] * len(dates)}
        )

    monkeypatch.setattr(AkShareProvider, "daily_history", fake_daily)
    result = runner.invoke(
        app,
        ["ingest", "catchup", "--days", "10", "--end", "20261211", "--pause", "0", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    output = strip_ansi(result.output)
    assert "缺口 1 只" in output
    assert "补取 1/1 只成功" in output
    assert "窗口缺口已补齐" in output
    assert set(calls) == {"600031"}  # 已跟上的 000001 不重复取
    assert not (db.parent / "collect.pid").exists()  # 退出清理 PID 守卫


def test_catchup_refuses_when_collector_running(db, monkeypatch):
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text("424242")  # 模拟另一个存活的采集进程
    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", lambda pid, sig: None)
    result = runner.invoke(app, ["ingest", "catchup", "--db", str(db)])
    assert result.exit_code != 0
    assert "已在运行" in strip_ansi(result.output)


def test_db_verify_marks_complete_and_status_shows(db):
    _seed_daily(db)
    result = runner.invoke(app, ["db", "verify", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "已标记:日线数据完整至 2026-12-11" in strip_ansi(result.output)
    status = runner.invoke(app, ["db", "status", "--db", str(db)])
    assert "日线已验证完整至 2026-12-11" in strip_ansi(status.output)


def test_db_verify_online_refuses_when_collector_running(db, monkeypatch):
    _seed_daily(db)
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text("424242")  # 模拟另一个存活的采集进程
    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", lambda pid, sig: None)
    result = runner.invoke(app, ["db", "verify", "--online", "--sample", "0", "--db", str(db)])
    assert result.exit_code != 0
    assert "已在运行" in strip_ansi(result.output)


def test_db_verify_gaps_exit_1(db):
    _seed_daily(db, absent={"600031": ("2026-12-09",)})
    result = runner.invoke(app, ["db", "verify", "--db", str(db)])
    assert result.exit_code == 1
    output = strip_ansi(result.output)
    assert "未标记完整" in output
    assert "600031" in output
    with Store(db) as store:
        assert store.verified_until() is None
    assert runner.invoke(app, ["db", "verify", "--repair", "--db", str(db)]).exit_code != 0


def test_db_ignore_by_type_and_prefix(db):
    with Store(db) as store:
        store.log_issue({"dataset": "daily_prices", "symbol": "000507", "issue_type": "revision"})
        store.log_issue(
            {"dataset": "daily_prices", "symbol": "920001", "issue_type": "fetch_failed"}
        )
    assert runner.invoke(app, ["db", "ignore", "--db", str(db)]).exit_code != 0  # 无过滤拒绝
    preview = runner.invoke(
        app, ["db", "ignore", "--type", "revision", "--dry-run", "--db", str(db)]
    )
    assert preview.exit_code == 0, preview.output
    assert "匹配 1 条" in strip_ansi(preview.output)
    with Store(db) as store:
        assert len(store.issues(status="unresolved")) == 2  # 预览未改
    done = runner.invoke(app, ["db", "ignore", "--type", "revision", "--db", str(db)])
    assert done.exit_code == 0
    assert "已忽略 1 条" in strip_ansi(done.output)
    runner.invoke(
        app, ["db", "ignore", "--type", "fetch_failed", "--prefix", "920", "--db", str(db)]
    )
    with Store(db) as store:
        assert store.issues(status="unresolved").empty
