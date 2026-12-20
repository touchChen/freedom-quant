"""Store 层测试:迁移、幂等 upsert、财务版本化与 PIT 读取(纯本地,不触网)。"""

import pandas as pd
import pytest

from freedomquant.data.store import Store


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "processed" / "test.db") as store:
        yield store


def _prices(symbol="600031", day="2026-12-10", close=10.0, adjust=""):
    return pd.DataFrame(
        {
            "symbol": [symbol],
            "date": [day],
            "adjust": [adjust],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "volume": [1000],
            "amount": [10000.0],
            "fetched_at": ["2026-12-10 17:00:00"],
        }
    )


def _report(symbol="600031", period="2024-12-31", announced="2025-04-20", profit=1e9):
    return pd.DataFrame(
        {
            "symbol": [symbol],
            "report_period": [period],
            "announcement_date": [announced],
            "available_at": ["2025-04-20 18:00:00"],
            "net_profit": [profit],
            "revenue": [8e10],
            "roe": [0.08],
            "fetched_at": ["2025-04-20 18:00:00"],
        }
    )


def test_migrate_idempotent(tmp_path):
    with Store(tmp_path / "test.db") as first:
        assert first.status()["schema_version"] == 4
    with Store(tmp_path / "test.db") as second:
        versions = second._conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        assert versions == 4
        assert "daily_prices" in second.status()["row_counts"]


def test_upsert_daily_idempotent_and_revision(store):
    store.ensure_symbols({"600031": "三一重工"})
    assert store.upsert("daily_prices", _prices()) == 1
    assert store.upsert("daily_prices", _prices()) == 1  # 同值重复入库
    frame = store.prices(adjust="raw")
    assert len(frame) == 1 and frame.iloc[0]["revision"] == 1
    assert store.issues().empty
    # 源修订收盘价:revision+1 且记 issue,不静默改数
    store.upsert("daily_prices", _prices(close=10.5))
    frame = store.prices(adjust="raw")
    assert len(frame) == 1 and frame.iloc[0]["revision"] == 2
    assert frame.iloc[0]["close"] == 10.5
    issues = store.issues()
    assert len(issues) == 1 and issues.iloc[0]["issue_type"] == "revision"


def test_upsert_rejects_unknown_and_missing_keys(store):
    with pytest.raises(ValueError, match="不是天然键表"):
        store.upsert("financial_reports", _report())
    with pytest.raises(ValueError, match="缺少冲突键"):
        store.upsert("daily_prices", pd.DataFrame({"symbol": ["600031"]}))


def test_append_reports_versioning(store):
    store.ensure_symbols({"600031": None})
    assert store.append_reports(_report()) == 1
    assert store.append_reports(_report()) == 0  # 数值一致 -> 幂等跳过
    assert store.append_reports(_report(profit=8e8)) == 1  # 更正公告 -> 新版本
    frame = store._query("SELECT revision_no, net_profit FROM financial_reports ORDER BY report_id")
    assert frame["revision_no"].tolist() == [1, 2]
    assert frame["net_profit"].tolist() == [1e9, 8e8]


def test_append_reports_rejects_missing_announcement(store):
    store.ensure_symbols({"600031": None})
    frame = _report()
    frame["announcement_date"] = None
    assert store.append_reports(frame) == 0
    issues = store.issues()
    assert issues.iloc[0]["issue_type"] == "missing_announcement_date"


def test_earnings_asof_announcement_boundary(store):
    store.ensure_symbols({"600031": None})
    store.append_reports(_report(period="2024-09-30", announced="2024-10-25", profit=3e8))
    store.append_reports(_report(period="2024-12-31", announced="2025-04-20", profit=1e9))
    # 年报 4 月才公告:3 月的回测只能用三季报(防未来函数)
    march = store.earnings_asof("2025-03-01")
    assert march.iloc[0]["report_period"] == "2024-09-30"
    april = store.earnings_asof("2025-04-21")
    assert april.iloc[0]["report_period"] == "2024-12-31"
    assert april.iloc[0]["net_profit"] == 1e9


def test_earnings_asof_revision_visibility(store):
    store.ensure_symbols({"600031": None})
    store.append_reports(_report(profit=1e9))
    corrected = _report(announced="2025-04-25", profit=7.5e8)
    store.append_reports(corrected)
    # 更正公告前只能看到初版,更正后看到修订版
    before = store.earnings_asof("2025-04-22")
    assert before.iloc[0]["net_profit"] == 1e9
    after = store.earnings_asof("2025-04-26")
    assert after.iloc[0]["net_profit"] == 7.5e8
    assert after.iloc[0]["revision_no"] == 2


def test_info_and_universe_asof(store):
    store.ensure_symbols({"600031": None, "000001": None})
    store.upsert(
        "symbol_daily_info",
        pd.DataFrame(
            {
                "symbol": ["600031", "600031", "000001"],
                "effective_date": ["2020-01-01", "2024-01-01", "2020-01-01"],
                "name": ["三一重工", "三一重工", "平安银行"],
                "industry_name": ["机械", "工程机械", "银行"],
                "is_st": [0, 0, 0],
                "is_listed": [1, 1, 1],
            }
        ),
    )
    store.upsert(
        "symbols_history",
        pd.DataFrame(
            {
                "date": ["2022-06-01"] * 2,
                "symbol": ["600031", "000001"],
                "name": ["三一重工", "平安银行"],
            }
        ),
    )
    info = store.info_asof("2022-06-01").set_index("symbol")
    assert info.loc["600031", "industry_name"] == "机械"  # 不用未来行业分类
    assert store.universe_asof("2022-06-01") == ["000001", "600031"]
    # 2024 年退市:后续归档不含该股,历史归档仍完整
    store.upsert(
        "symbols_history",
        pd.DataFrame({"date": ["2025-01-02"], "symbol": ["600031"], "name": ["三一重工"]}),
    )
    assert store.universe_asof("2025-01-02") == ["600031"]
    assert store.universe_asof("2022-06-02") == ["000001", "600031"]


def test_industry_asof_falls_back_to_last_known(store):
    """股票列表日常行不带行业:行业读取回退到最近一次非空值。"""
    store.ensure_symbols({"600031": "三一重工"})
    store.upsert(
        "symbol_daily_info",
        pd.DataFrame(
            {
                "symbol": ["600031", "600031"],
                "effective_date": ["2026-12-13", "2026-12-15"],
                "name": ["三一重工", "三一重工"],
                "industry_name": ["工程机械", None],
                "is_st": [0, 0],
                "is_listed": [1, 1],
            }
        ),
    )
    industry = store.industry_asof("2026-12-15").set_index("symbol")
    assert industry.loc["600031", "industry_name"] == "工程机械"
    assert store.industry_asof("2026-12-12").empty


def test_missing_trading_dates(store):
    store.upsert(
        "trading_calendar",
        pd.DataFrame(
            {"date": ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"], "is_trading_day": 1}
        ),
    )
    store.ensure_symbols({"600031": None})
    for day in ("2026-12-07", "2026-12-08", "2026-12-10"):
        store.upsert("daily_prices", _prices(day=day))
    assert store.missing_trading_dates("600031", "2026-12-07", "2026-12-10") == ["2026-12-09"]
    assert store.latest_date("daily_prices", "600031") == "2026-12-10"


def test_missing_trading_dates_requires_calendar(store):
    with pytest.raises(ValueError, match="交易日历为空"):
        store.missing_trading_dates("600031", "2026-12-07", "2026-12-10")


def test_record_fill_idempotent(store):
    store.ensure_symbols({"600031": None})
    account_id = store.ensure_account("ledger", kind="live", cash_fen=10_000_000)
    fill = {
        "external_fill_id": "abc123",
        "account_id": account_id,
        "symbol": "600031",
        "side": "buy",
        "shares": 1000,
        "price": 10.0,
        "fee_fen": 500,
        "cash_after_fen": 9_899_500,
        "filled_at": "2026-12-10",
    }
    first = store.record_fill(fill)
    second = store.record_fill(fill)
    assert first == second
    assert store._conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 1


def test_manifest_hash_and_snapshot(store, tmp_path):
    store.ensure_symbols({"600031": None})
    store.upsert("daily_prices", _prices())
    first = store.make_manifest()
    store.upsert("daily_prices", _prices(day="2026-12-11"))
    second = store.make_manifest(snapshot=True)
    rows = store._query("SELECT * FROM data_manifests ORDER BY manifest_id").set_index(
        "manifest_id"
    )
    assert rows.loc[first, "content_hash"] != rows.loc[second, "content_hash"]
    snapshot_path = rows.loc[second, "snapshot_path"]
    assert snapshot_path and (tmp_path / ".." / snapshot_path).resolve().exists()
    # 快照是完整可打开的副本(哈希只能证变,快照才能复现)
    with Store(snapshot_path) as restored:
        assert len(restored.prices(adjust="raw")) == 2


def test_prices_adjust_validation(store):
    with pytest.raises(ValueError, match="adjust"):
        store.prices(adjust="qfq")


def test_status_counts(store):
    store.ensure_symbols({"600031": None})
    store.upsert("daily_prices", _prices())
    store.log_issue({"dataset": "daily_prices", "issue_type": "test"})
    status = store.status()
    assert status["row_counts"]["daily_prices"] == 1
    assert status["coverage"]["daily_prices"]["end"] == "2026-12-10"
    assert status["unresolved_issues"] == 1


def test_read_table_pagination_and_filter(store):
    store.ensure_symbols({"600031": None, "000001": None})
    for day in ("2026-12-08", "2026-12-09", "2026-12-10"):
        store.upsert("daily_prices", _prices(day=day))
    store.upsert("daily_prices", _prices(symbol="000001", day="2026-12-10", close=5.0))
    frame, total = store.read_table("daily_prices", limit=2)
    assert total == 4 and len(frame) == 2
    assert frame.iloc[0]["symbol"] == "000001"  # 最新写入在前
    page2, _ = store.read_table("daily_prices", limit=2, offset=2)
    assert len(page2) == 2
    columns = ["symbol", "date", "adjust"]
    first_keys = set(frame[columns].itertuples(index=False, name=None))
    second_keys = set(page2[columns].itertuples(index=False, name=None))
    assert first_keys.isdisjoint(second_keys)  # 分页不重叠
    filtered, count = store.read_table("daily_prices", symbol="600031")
    assert count == 3 and (filtered["symbol"] == "600031").all()
    assert "daily_prices" in store.table_names()


def test_read_table_validation(store):
    with pytest.raises(ValueError, match="未知数据表"):
        store.read_table("nope")
    with pytest.raises(ValueError, match="没有 symbol 列"):
        store.read_table("trading_calendar", symbol="600031")
    with pytest.raises(ValueError, match="limit"):
        store.read_table("daily_prices", limit=0)


def test_date_edges_per_adjust(store):
    store.ensure_symbols({"600031": None})
    store.upsert("daily_prices", _prices(day="2026-12-08", adjust=""))
    store.upsert("daily_prices", _prices(day="2026-12-10", adjust=""))
    store.upsert("daily_prices", _prices(day="2026-12-09", adjust="hfq"))
    assert store.latest_date("daily_prices", "600031") == "2026-12-10"
    assert store.latest_date("daily_prices", "600031", adjust="hfq") == "2026-12-09"
    assert store.earliest_date("daily_prices", "600031", adjust="") == "2026-12-08"
    with pytest.raises(ValueError, match="仅适用于 daily_prices"):
        store.latest_date("snapshots", adjust="hfq")


def _calendar(store, start="2026-12-07", end="2026-12-11"):
    days = pd.date_range(start, end)
    store.upsert(
        "trading_calendar",
        pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "is_trading_day": 1}),
    )


def test_daily_gaps_bulk(store):
    _calendar(store)
    store.ensure_symbols({"600031": None, "000001": None, "300750": None})
    for day in ("2026-12-07", "2026-12-08", "2026-12-10", "2026-12-11"):
        store.upsert("daily_prices", _prices(day=day))
    store.upsert("daily_prices", _prices(symbol="000001", day="2026-12-09"))
    found = store.daily_gaps("2026-12-07", "2026-12-11", ["600031", "000001", "300750"])
    # 600031 内部缺 12-09;000001 从 12-09 起算,缺 10/11;300750 无历史单列
    assert found["gaps"] == {
        "600031": ["2026-12-09"],
        "000001": ["2026-12-10", "2026-12-11"],
    }
    assert found["no_history"] == ["300750"]
    assert store.trading_days("2026-12-09", "2026-12-10") == ["2026-12-09", "2026-12-10"]
    with pytest.raises(ValueError, match="交易日历"):
        store.daily_gaps("2027-01-01", "2027-01-05", ["600031"])


def test_verification_marks(store):
    assert store.verified_until() is None
    assert store.status()["verified_until"] is None
    store.record_verification(
        dataset="daily_prices",
        start_date="2026-12-07",
        end_date="2026-12-10",
        mode="calendar",
        status="gaps",
        gap_count=3,
    )
    assert store.verified_until() is None  # 未通过校验不打标记
    verify_id = store.record_verification(
        dataset="daily_prices",
        start_date="2026-12-07",
        end_date="2026-12-11",
        mode="online",
        status="complete",
        checked_symbols=2,
        detail={"sample": 20},
    )
    assert store.verified_until() == "2026-12-11"
    assert store.status()["verified_until"] == "2026-12-11"
    rows, total = store.read_table("data_verifications", limit=10)
    assert total == 2
    assert rows.iloc[0]["verify_id"] == verify_id  # 最新写入在前


def test_ignore_issues_filters_and_dry_run(store):
    store.log_issue({"dataset": "daily_prices", "symbol": "920001", "issue_type": "fetch_failed"})
    store.log_issue({"dataset": "daily_prices", "symbol": "920002", "issue_type": "fetch_failed"})
    store.log_issue({"dataset": "daily_prices", "symbol": "600031", "issue_type": "fetch_failed"})
    store.log_issue({"dataset": "daily_prices", "symbol": "000507", "issue_type": "revision"})
    store.log_issue(
        {
            "dataset": "daily_prices",
            "symbol": "000507",
            "issue_type": "revision",
            "status": "resolved",
        }
    )
    with pytest.raises(ValueError, match="至少给一个"):
        store.ignore_issues()
    assert store.ignore_issues(issue_type="revision", dry_run=True) == 1
    assert len(store.issues(status="unresolved")) == 4  # 预览不改
    assert store.ignore_issues(issue_type="revision") == 1
    assert store.ignore_issues(issue_type="fetch_failed", symbol_prefix="920") == 2
    remaining = store.issues(status="unresolved")
    assert len(remaining) == 1 and remaining.iloc[0]["symbol"] == "600031"
    assert len(store.issues(status="ignored")) == 3
    assert len(store.issues(status="resolved")) == 1  # 已解决的不受影响


def _dividend(symbol="600031", ex_date="2024-06-20", dps=0.5, status="implemented"):
    return pd.DataFrame(
        {
            "symbol": [symbol],
            "source_event_id": [f"{symbol}:2023-12-31:2024-04-01"],
            "announcement_date": ["2024-04-01"],
            "ex_date": [ex_date],
            "cash_dividend_per_share": [dps],
            "bonus_shares": [0.0],
            "transfer_shares": [0.0],
            "status": [status],
            "fetched_at": ["2026-12-10 17:00:00"],
        }
    )


def test_append_dividends_idempotent_and_versioned(store):
    store.ensure_symbols({"600031": "三一重工"})
    plan = _dividend(ex_date=None, status="announced")
    assert store.append_dividends(plan) == 1
    assert store.append_dividends(plan) == 0  # 完全一致跳过
    assert store.append_dividends(_dividend()) == 1  # 预案 → 实施,原地更新
    visible = store.dividends_asof("2024-12-31")
    assert len(visible) == 1  # 同一方案不当多笔分红
    assert visible.iloc[0]["event_version"] == 2
    assert visible.iloc[0]["status"] == "implemented"
    assert visible.iloc[0]["revision_date"]


def test_save_picks_replace_and_history(store):
    entries = [{"symbol": "600031", "score": 1.0, "name": "三一重工", "close": 10.0}]
    assert store.save_picks("2026-12-15", "factor_rank", "h1", entries, universe_size=5) == 1
    assert store.save_picks("2026-12-16", "factor_rank", "h1", entries) == 1
    assert store.save_picks("2026-12-16", "factor_rank", "h1", entries) == 1  # 整组替换
    assert len(store.picks_for("2026-12-16", "factor_rank", "h1")) == 1
    assert store.picks_for("2026-12-16", "factor_rank", "other").empty
    history = store.picks_history("factor_rank")
    assert len(history) == 2  # 不同日各自留痕
    assert history.iloc[0]["day"] == "2026-12-16"  # 按日倒序
    assert len(store.picks_history(start="2026-12-16")) == 1
    assert store.picks_history("momentum").empty
