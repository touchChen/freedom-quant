"""FastAPI 接口层测试:TestClient + mock 数据源,不触网。"""

import signal
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from freedomquant.data.akshare_provider import AkShareProvider  # noqa: E402
from freedomquant.data.store import Store  # noqa: E402
from freedomquant.web.api import create_app  # noqa: E402


@pytest.fixture()
def client():
    return TestClient(create_app())


def _prices():
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=8).strftime("%Y-%m-%d"),
            "close": [10.0, 10.1, 10.2, 10.3, 10.4, 10.3, 10.2, 10.1],
            "volume": [1000] * 8,
        }
    )


def _financials():
    periods = [
        "2023-03-31",
        "2023-06-30",
        "2023-09-30",
        "2023-12-31",
        "2024-03-31",
        "2024-06-30",
        "2024-09-30",
        "2024-12-31",
    ]
    revenue = [80.0, 200.0, 400.0, 600.0, 100.0, 250.0, 450.0, 700.0]
    return pd.DataFrame(
        {
            "symbol": ["600031"] * 8,
            "report_period": periods,
            "report_type": ["一季报", "中报", "三季报", "年报"] * 2,
            "revenue": revenue,
            "net_profit": revenue,
            "total_assets": [2000.0] * 8,
            "total_equity": [1000.0] * 8,
            "total_liabilities": [1000.0] * 8,
        }
    )


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_samples_endpoint(tmp_path, monkeypatch):
    """/api/samples 的三分支:未知键 404、文件缺失 404、存在则返回表格。

    示例 CSV 已从 data/ 移除,测试在 tmp_path 自造目录验证端点契约,
    不依赖仓库中的真实文件。
    """
    import freedomquant.web.api as api_mod

    monkeypatch.setattr(api_mod, "_DATA_DIR", tmp_path)
    samples_client = TestClient(api_mod.create_app())
    assert samples_client.get("/api/samples/nope").status_code == 404  # 未知键
    assert samples_client.get("/api/samples/factors").status_code == 404  # 文件缺失
    (tmp_path / "sample_factors.csv").write_text("symbol,roe\n600000,0.3\n", encoding="utf-8")
    data = samples_client.get("/api/samples/factors").json()
    assert data["columns"] == ["symbol", "roe"]
    assert data["rows"] == [["600000", 0.3]]


def test_stocks_cache(client, monkeypatch):
    listing = pd.DataFrame({"symbol": ["600519"], "name": ["贵州茅台"]})
    monkeypatch.setattr(AkShareProvider, "stock_list", lambda self: listing.copy())
    first = client.get("/api/stocks")
    assert first.status_code == 200
    assert first.json()["rows"] == [["600519", "贵州茅台", None, None, None, None]]

    def no_fetch(self):
        raise AssertionError("cache should prevent fetching")

    monkeypatch.setattr(AkShareProvider, "stock_list", no_fetch)
    assert client.get("/api/stocks?max_age_days=7").status_code == 200


def test_stocks_pagination_and_search(client, db_path, monkeypatch):
    listing = pd.DataFrame(
        {
            "symbol": ["600519", "000001", "000858", "300750", "688981"],
            "name": ["贵州茅台", "平安银行", "五粮液", "宁德时代", "中芯国际"],
        }
    )
    monkeypatch.setattr(AkShareProvider, "stock_list", lambda self: listing.copy())

    page = client.get("/api/stocks?limit=2").json()  # 库内按 symbol 排序返回
    assert page["rows"] == [
        ["000001", "平安银行", None, None, None, None],
        ["000858", "五粮液", None, None, None, None],
    ]
    assert (page["total"], page["universe"], page["offset"], page["limit"]) == (5, 5, 0, 2)
    assert client.get("/api/stocks?offset=4&limit=2").json()["rows"] == [
        ["688981", "中芯国际", None, None, None, None]
    ]
    assert client.get("/api/stocks?offset=99").json()["rows"] == []

    # 行情联查:现价/总市值优先收盘快照,缺票回退最新不复权日线
    with Store(db_path) as store:
        store.upsert(
            "daily_prices",
            pd.DataFrame(
                {
                    "symbol": ["600519", "000001"],
                    "date": ["2026-12-15", "2026-12-15"],
                    "adjust": ["", ""],
                    "close": [1600.0, 999.0],
                    "fetched_at": ["2026-12-15 17:00:00", "2026-12-15 17:00:00"],
                }
            ),
        )
        store.upsert(
            "snapshots",
            pd.DataFrame(
                {
                    "symbol": ["000001"],
                    "date": ["2026-12-15"],
                    "snapshot_type": ["close"],
                    "close": [12.5],
                    "total_mv": [243000000000.0],
                    "fetched_at": ["2026-12-15 17:00:00"],
                }
            ),
        )
    assert client.get("/api/stocks?q=600").json()["rows"] == [
        ["600519", "贵州茅台", None, 1600.0, None, "2026-12-15"]
    ]
    assert client.get("/api/stocks?q=平安").json()["rows"] == [
        ["000001", "平安银行", None, 12.5, 243000000000.0, "2026-12-15"]
    ]

    # 行业来自 symbol_daily_info 的最近非空值
    with Store(db_path) as store:
        store.upsert(
            "symbol_daily_info",
            pd.DataFrame(
                {
                    "symbol": ["000001", "300750"],
                    "effective_date": [date.today().strftime("%Y-%m-%d")] * 2,
                    "industry_name": ["银行", "电池"],
                }
            ),
        )
    assert client.get("/api/stocks?q=茅台").json()["rows"] == [
        ["600519", "贵州茅台", None, 1600.0, None, "2026-12-15"]
    ]
    by_industry = client.get("/api/stocks?q=电池").json()  # 仅行业匹配,名称不含该词
    assert by_industry["rows"] == [["300750", "宁德时代", "电池", None, None, None]]
    assert (by_industry["total"], by_industry["universe"]) == (1, 5)
    assert client.get("/api/stocks?q=不存在的股票").json()["rows"] == []
    # 查询词含正则元字符时按字面匹配,不报错
    assert client.get("/api/stocks?q=600%7C000").status_code == 200


def test_history_and_provider_error(client, monkeypatch):
    monkeypatch.setattr(
        AkShareProvider, "daily_history", lambda self, s, a, b, *, adjust="qfq": _prices()
    )
    data = client.get("/api/history/600031?start=20240101&end=20240131").json()
    assert "close" in data["columns"]

    def broken(self, s, a, b, *, adjust="qfq"):
        raise RuntimeError("限流")

    monkeypatch.setattr(AkShareProvider, "daily_history", broken)
    # 库内已有数据时默认不触网;refresh=true 才强制走 provider(触发限流错误)
    response = client.get("/api/history/600031?start=20240101&end=20240131&refresh=true")
    assert response.status_code == 502
    assert "限流" in response.json()["detail"]


def test_history_all_variants(client, db_path, monkeypatch):
    """adjust=all 一次返回双口径;抓取只发生一次,重读纯走库。"""
    calls = []

    def fake(self, symbol, start, end, *, adjust="qfq"):
        calls.append(adjust)
        if symbol == "999999":
            return pd.DataFrame()
        frame = _prices()
        if adjust == "hfq":
            frame = frame.assign(close=frame["close"] * 2)
        return frame

    monkeypatch.setattr(AkShareProvider, "daily_history", fake)
    data = client.get("/api/history/600031?start=20240101&end=20240131&adjust=all").json()
    assert set(data["variants"]) == {"hfq", "raw"}
    assert sorted(calls) == ["", "hfq"]
    hfq = data["variants"]["hfq"]
    raw = data["variants"]["raw"]
    assert hfq["rows"][0][0] == "2024-01-01"  # 升序返回,倒序由前端负责
    close_index = hfq["columns"].index("close")
    assert hfq["rows"][0][close_index] == raw["rows"][0][close_index] * 2

    again = client.get("/api/history/600031?start=20240101&end=20240131&adjust=all").json()
    assert again == data
    assert len(calls) == 2  # 第二次纯读库,不再触网

    missing = client.get("/api/history/999999?start=20240101&end=20240131&adjust=all")
    assert missing.status_code == 404


def test_fundamentals_and_growth(client, monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "financials",
        lambda self, symbol, *, yearly=False, limit=8: _financials(),
    )
    ratios = client.get("/api/fundamentals/600031").json()
    assert "roe_simple" in ratios["columns"]
    growth = client.get("/api/growth/600031").json()
    assert "revenue_ttm" in growth["columns"]
    assert "revenue_qoq" in growth["columns"]


def test_fundamentals_limit_zero_returns_all(client, db_path, monkeypatch):
    """limit=0 返回库内全部报告期(年报+季报),limit>0 仍截断。"""
    periods = pd.date_range("2021-03-31", periods=16, freq="QE").strftime("%Y-%m-%d")
    types = {"03-31": "一季报", "06-30": "中报", "09-30": "三季报", "12-31": "年报"}
    frame = pd.DataFrame(
        {
            "symbol": ["600031"] * 16,
            "report_period": periods,
            "report_type": [types[period[5:]] for period in periods],
            "revenue": [100.0 + index for index in range(16)],
            "net_profit": [10.0 + index for index in range(16)],
            "total_assets": [2000.0] * 16,
            "total_equity": [1000.0] * 16,
            "total_liabilities": [1000.0] * 16,
        }
    )
    monkeypatch.setattr(
        AkShareProvider, "financials", lambda self, symbol, *, yearly=False, limit=8: frame.copy()
    )
    ratios = client.get("/api/fundamentals/600031?limit=0").json()
    assert len(ratios["rows"]) == 16
    growth = client.get("/api/growth/600031?limit=0").json()
    assert len(growth["rows"]) == 16
    trimmed = client.get("/api/fundamentals/600031?limit=2").json()
    assert len(trimmed["rows"]) == 2


def test_valuation(client, monkeypatch):
    indicators = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4).strftime("%Y-%m-%d"),
            "pe_ttm": [10.0, 20.0, 30.0, 40.0],
            "pb": [4.0, 3.0, 2.0, 1.0],
            "dv_ttm": [1.0, 2.0, 3.0, 4.0],
        }
    )
    monkeypatch.setattr(AkShareProvider, "valuation_indicators", lambda self, symbol: indicators)
    data = client.get("/api/valuation/600519?years=1").json()
    assert data["percentiles"]["columns"][0] == "metric"
    assert len(data["indicators"]["rows"]) == 4


def test_rank_post(client):
    # 因子记录测试内自造(不再借道 /api/samples 读示例文件)
    records = [
        {"symbol": "600001", "name": "甲", "industry": "白酒", "roe": 0.30, "pe_ttm": 25.0},
        {"symbol": "600002", "name": "乙", "industry": "银行", "roe": 0.10, "pe_ttm": 5.0},
        {"symbol": "600003", "name": "丙", "industry": "机械", "roe": 0.20, "pe_ttm": 15.0},
        {"symbol": "600004", "name": "丁", "industry": "白酒", "roe": 0.25, "pe_ttm": 20.0},
    ]
    response = client.post(
        "/api/rank",
        json={"rows": records, "weights": {"roe": 0.6, "pe_ttm": -0.4}, "top": 3},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["rows"]) == 3
    assert data["columns"][-1] == "rank"
    bad = client.post("/api/rank", json={"rows": records, "weights": {"missing": 1}})
    assert bad.status_code == 400


def test_backtest_post_and_online(client, monkeypatch):
    prices = _prices()
    records = prices.to_dict(orient="records")
    response = client.post(
        "/api/backtest", json={"rows": records, "fast_window": 2, "slow_window": 3}
    )
    assert response.status_code == 200
    body = response.json()
    assert "strategy_return" in body["summary"]
    assert len(body["table"]["rows"]) == 8
    invalid = client.post(
        "/api/backtest", json={"rows": records, "fast_window": 5, "slow_window": 3}
    )
    assert invalid.status_code == 400

    monkeypatch.setattr(
        AkShareProvider, "daily_history", lambda self, s, a, b, *, adjust="qfq": _prices()
    )
    online = client.get("/api/backtest/600031?start=20240101&end=20240131&fast=2&slow=3")
    assert online.status_code == 200
    assert "summary" in online.json()


def test_portfolio_post(client):
    holdings = [
        {"symbol": "600519", "shares": 100, "cost_price": 10.0},
        {"symbol": "000651", "shares": 200, "cost_price": 5.0},
    ]
    prices = [
        {"date": "2024-01-01", "symbol": "600519", "close": 10.0},
        {"date": "2024-01-01", "symbol": "000651", "close": 5.0},
        {"date": "2024-01-02", "symbol": "600519", "close": 11.0},
        {"date": "2024-01-02", "symbol": "000651", "close": 5.5},
    ]
    body = client.post("/api/portfolio", json={"holdings": holdings, "prices": prices}).json()
    assert body["summary"] is not None
    assert body["attribution"]["columns"][0] == "symbol"
    latest_only = client.post(
        "/api/portfolio",
        json={
            "holdings": holdings,
            "prices": [{"symbol": "600519", "close": 12.0}, {"symbol": "000651", "close": 4.0}],
        },
    ).json()
    assert latest_only["summary"] is None


def test_screen_post(client):
    # 复用文件级 _financials() 构造财务记录:roe_simple=80/1000=0.08 起,应过 0.05 门槛
    records = _financials().to_dict("records")
    response = client.post("/api/screen", json={"rows": records, "min_roe": 0.05})
    assert response.status_code == 200
    assert len(response.json()["rows"]) > 0
    assert client.post("/api/screen", json={"rows": records}).status_code == 400


def test_cross_section_endpoint(client, monkeypatch):
    frame = pd.DataFrame(
        {
            "symbol": ["600519"],
            "name": ["贵州茅台"],
            "roe": [0.25],
            "industry": ["白酒"],
            "announcement_date": ["2025-10-28"],
        }
    )
    monkeypatch.setattr(AkShareProvider, "earnings_cross_section", lambda self, period: frame)
    data = client.get("/api/cross-section?period=20250930").json()
    assert data["columns"] == ["symbol", "name", "industry", "roe", "announcement_date"]
    assert data["rows"] == [["600519", "贵州茅台", "白酒", 0.25, "2025-10-28"]]


def test_market_snapshot_endpoint(client, monkeypatch):
    frame = pd.DataFrame(
        {"symbol": ["600519"], "name": ["贵州茅台"], "close": [1500.0], "pb": [8.0]}
    )
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: frame)
    data = client.get("/api/market-snapshot").json()
    assert "pb" in data["columns"]


def _entry_daily(n=40, spike=25, spike2=None, end=None):
    """平盘-放量新高-平盘的合成日线;spike2 给第二个入场日(回放完整回合用)."""
    close = [10.0] * n
    volume = [1000.0] * n
    change = [0.0] * n
    close[spike] = 10.5
    volume[spike] = 3000.0
    change[spike] = 5.0
    if spike2 is not None:
        for i in range(spike + 1, n):
            close[i] = 10.5
        close[spike2] = 11.0
        volume[spike2] = 3000.0
        change[spike2] = 100 * (11.0 / 10.5 - 1)
    return pd.DataFrame(
        {
            "date": (
                pd.date_range(end=end, periods=n)
                if end is not None
                else pd.date_range("2025-01-01", periods=n)
            ),
            "close": close,
            "volume": volume,
            "change_pct": change,
        }
    )


def test_scan_and_replay_endpoints(client, monkeypatch, tmp_path):
    snapshot = pd.DataFrame(
        {
            "symbol": ["600001"],
            "name": ["测试"],
            "close": [10.5],
            "change_pct": [5.0],
            "volume": [300000.0],
            "amount": [9e8],
            "turnover_rate": [8.0],
            "total_mv": [100e9],
        }
    )
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: snapshot)
    # scan:最后一根即突破;replay:两个完整回合
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq": _entry_daily(
            n=35, spike=34, end=pd.Timestamp.now().normalize()
        ),
    )
    monkeypatch.setattr("freedomquant.web.api._DATA_DIR", tmp_path)
    body = client.get("/api/scan?pause=0&record=true&max_candidates=10").json()
    assert body["table"]["rows"][0][0] == "600001"
    assert body["skipped"] == 0 and body["recorded"] is True
    assert (tmp_path / "processed" / "signals_log.csv").exists()

    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq": _entry_daily(n=40, spike=25, spike2=32),
    )
    replay = client.get("/api/replay/600001?start=20250101&end=20250215").json()
    stats = replay["stats"]
    assert stats["signals"] == 2 and stats["trades"] == 2
    assert stats["price_limit_used"] == 10.0
    assert stats["win_rate"] is not None and stats["avg_net"] is not None
    assert len(replay["table"]["rows"]) == 40
    # 日线过短的 404 分支:mock 与日期参数无关,用独立短序列触发
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq": _entry_daily(n=15, spike=14),
    )
    assert client.get("/api/replay/600001?start=20250101&end=20250110").status_code == 404


def test_track_endpoint(client, monkeypatch, tmp_path):
    monkeypatch.setattr("freedomquant.web.api._DATA_DIR", tmp_path)
    assert client.get("/api/track?pause=0").status_code == 404  # 日志不存在

    (tmp_path / "processed").mkdir(parents=True)
    pd.DataFrame({"scan_date": ["2025-01-21"], "symbol": ["600001"]}).to_csv(
        tmp_path / "processed" / "signals_log.csv", index=False
    )
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq": _entry_daily(n=30, spike=20),
    )
    body = client.get("/api/track?pause=0").json()
    overall = body["overall"]
    assert overall["total"] == 1 and overall["completed"] == 1
    assert overall["win_rate"] is not None  # 平价到期:毛 0,净为负 → 胜率 0
    assert overall["win_rate"] == 0.0
    assert len(body["monthly"]["rows"]) == 1


# -------------------------------------------------------------------------- --
# account / plan(实盘台账与每日计划)
# -------------------------------------------------------------------------- --
@pytest.fixture()
def ledger_state(monkeypatch, tmp_path):
    path = tmp_path / "ledger.json"
    monkeypatch.setattr("freedomquant.web.api._DEFAULT_STATE", path)
    return path


def test_account_lifecycle(client, ledger_state):
    assert client.get("/api/account").status_code == 404

    body = client.post("/api/account/init", json={"cash": 100000}).json()
    assert body["cash"] == 100000
    assert ledger_state.exists()
    assert client.post("/api/account/init", json={"cash": 1}).status_code == 400
    forced = client.post("/api/account/init", json={"cash": 100000, "force": True})
    assert forced.status_code == 200

    fill = {
        "side": "buy",
        "symbol": "600031",
        "shares": 1000,
        "price": 10.0,
        "date": "2026-12-11",
    }
    body = client.post("/api/account/fill", json=fill).json()
    assert body["account"]["cash"] == 89995.0

    same_day = client.post(
        "/api/account/fill",
        json={
            "side": "sell",
            "symbol": "600031",
            "shares": 1000,
            "price": 10.5,
            "date": "2026-12-11",
        },
    )
    assert same_day.status_code == 400
    assert "可卖不足" in same_day.json()["detail"]

    sell = client.post(
        "/api/account/fill",
        json={
            "side": "sell",
            "symbol": "600031",
            "shares": 500,
            "price": 11.0,
            "date": "2026-12-14",
            "fee": 10.0,
        },
    ).json()
    assert sell["transaction"]["realized_pnl"] == 487.5

    view = client.get("/api/account").json()
    assert view["positions"]["rows"][0][1] == 500
    assert len(view["transactions"]["rows"]) == 2


def test_plan_endpoint(client, ledger_state):
    client.post("/api/account/init", json={"cash": 20000})
    client.post(
        "/api/account/fill",
        json={
            "side": "buy",
            "symbol": "600031",
            "shares": 1000,
            "price": 10.0,
            "date": "2026-12-11",
        },
    )
    request = {
        "prices": [{"symbol": "600031", "close": 9.0}],
        "candidates": [
            {"symbol": "600519", "industry": "白酒", "roe": 0.30, "close": 10.0},
            {"symbol": "000858", "industry": "白酒", "roe": 0.22, "close": 8.0},
        ],
        "weights": {"roe": 1.0},
        "neutralize": False,
        "plan_day": "2026-12-14",
    }
    body = client.post("/api/plan", json=request).json()
    assert "止损" in body["sells"][0]["reason"]
    assert body["buys"][0]["symbol"] == "600519"
    assert body["buys"][0]["shares"] % 100 == 0
    assert body["cash_after_estimate"] >= 0
    assert body["snapshot"]["rows"][0][0] == "600031"


def test_plan_error_mapping(client, ledger_state):
    assert client.post("/api/plan", json={"prices": []}).status_code == 404
    client.post("/api/account/init", json={"cash": 10000})
    bad = client.post(
        "/api/plan",
        json={
            "prices": [{"symbol": "600031", "close": 10.0}],
            "candidates": [{"symbol": "600519", "roe": 0.3}],
            "weights": {"roe": 1.0},
        },
    )
    assert bad.status_code == 400
    assert "close" in bad.json()["detail"]


def _seed_market(monkeypatch, earnings, snapshot):
    monkeypatch.setattr(AkShareProvider, "earnings_cross_section", lambda self, period: earnings)
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: snapshot)


def test_account_plan_real_data(client, ledger_state, db_path, monkeypatch):
    """今日计划(真实数据):候选/价格来自库,持仓评分偏弱提示卖出。"""
    earnings = pd.DataFrame(
        {
            "symbol": ["600031", "600519", "000858"],
            "name": ["三一重工", "贵州茅台", "五粮液"],
            "industry": ["工程机械", "白酒", "白酒"],
            "roe": [0.01, 0.30, 0.22],
            "revenue_yoy": [0.05, 0.15, 0.10],
            "announcement_date": ["2025-04-20"] * 3,
        }
    )
    snapshot = pd.DataFrame(
        {
            "symbol": ["600031", "600519", "000858"],
            "name": ["三一重工", "贵州茅台", "五粮液"],
            "close": [10.5, 10.0, 8.0],
            "pb": [1.0, 8.0, 4.0],
        }
    )
    _seed_market(monkeypatch, earnings, snapshot)
    assert client.post("/api/ingest/earnings?period=20241231").status_code == 200
    assert client.post("/api/ingest/snapshot").status_code == 200

    client.post("/api/account/init", json={"cash": 20000})
    client.post(
        "/api/account/fill",
        json={
            "side": "buy",
            "symbol": "600031",
            "shares": 1000,
            "price": 10.0,
            "date": "2026-12-11",
        },
    )
    body = client.post(
        "/api/account/plan",
        json={"weights": {"roe": 1.0}, "neutralize": False, "plan_day": "2026-12-14"},
    ).json()
    assert body["period"] == "2024-12-31"
    assert body["universe"] == 3
    assert "评分偏弱" in body["sells"][0]["reason"]
    assert body["sells"][0]["shares"] == 1000
    assert body["buys"][0]["symbol"] == "600519"
    assert body["top_candidates"]["columns"][-2:] == ["score", "rank"]
    assert body["top_candidates"]["rows"][0][0] == "600519"
    assert body["snapshot"]["rows"][0][0] == "600031"


def test_account_plan_empty_db_hints_ingest(client, ledger_state, db_path):
    client.post("/api/account/init", json={"cash": 10000})
    response = client.post("/api/account/plan", json={})
    assert response.status_code == 404
    assert "财务数据" in response.json()["detail"]


def test_account_plan_daily_fallback_for_holding(client, ledger_state, db_path, monkeypatch):
    """持仓不在快照内(如停牌)→ 用最新不复权日线兜底估值。"""
    from freedomquant.data import ingest as ingest_ops
    from freedomquant.data.store import Store

    earnings = pd.DataFrame(
        {
            "symbol": ["600519"],
            "name": ["贵州茅台"],
            "industry": ["白酒"],
            "roe": [0.30],
            "announcement_date": ["2025-04-20"],
        }
    )
    snapshot = pd.DataFrame(
        {"symbol": ["600519"], "name": ["贵州茅台"], "close": [10.0], "pb": [8.0]}
    )
    _seed_market(monkeypatch, earnings, snapshot)
    assert client.post("/api/ingest/earnings?period=20241231").status_code == 200
    assert client.post("/api/ingest/snapshot").status_code == 200
    with Store(db_path) as store:
        store.ensure_symbols({"600031": "三一重工"})
        ingest_ops.write_daily(
            store,
            "600031",
            pd.DataFrame({"date": ["2026-12-14"], "close": [9.0], "volume": [1000]}),
            "",
        )

    client.post("/api/account/init", json={"cash": 20000})
    client.post(
        "/api/account/fill",
        json={
            "side": "buy",
            "symbol": "600031",
            "shares": 1000,
            "price": 10.0,
            "date": "2026-12-11",
        },
    )
    body = client.post(
        "/api/account/plan",
        json={"weights": {"roe": 1.0}, "neutralize": False, "plan_day": "2026-12-14"},
    ).json()
    assert "止损" in body["sells"][0]["reason"]
    snapshot_rows = body["snapshot"]["rows"]
    close_index = body["snapshot"]["columns"].index("close")
    assert snapshot_rows[0][close_index] == 9.0


def test_account_plan_without_snapshot_uses_daily(client, ledger_state, db_path, monkeypatch):
    """库内无快照(只有日线)→ 全市场最新日线兜底报价,计划仍可生成。"""
    from freedomquant.data import ingest as ingest_ops
    from freedomquant.data.store import Store

    earnings = pd.DataFrame(
        {
            "symbol": ["600519", "000858"],
            "name": ["贵州茅台", "五粮液"],
            "industry": ["白酒", "白酒"],
            "roe": [0.30, 0.22],
            "announcement_date": ["2025-04-20"] * 2,
        }
    )
    monkeypatch.setattr(AkShareProvider, "earnings_cross_section", lambda self, period: earnings)
    assert client.post("/api/ingest/earnings?period=20241231").status_code == 200
    with Store(db_path) as store:
        for symbol, close in (("600519", 10.0), ("000858", 8.0)):
            ingest_ops.write_daily(
                store,
                symbol,
                pd.DataFrame({"date": ["2026-12-14"], "close": [close], "volume": [1000]}),
                "",
            )

    client.post("/api/account/init", json={"cash": 20000})
    body = client.post(
        "/api/account/plan",
        json={"weights": {"roe": 1.0}, "neutralize": False, "plan_day": "2026-12-14"},
    ).json()
    assert body["buys"][0]["symbol"] == "600519"
    assert body["top_candidates"]["rows"][0][0] == "600519"


def _seed_replay_db(path):
    import numpy as np

    from freedomquant.data.store import Store

    with Store(path) as store:
        days = pd.bdate_range("2024-01-01", periods=200).strftime("%Y-%m-%d").tolist()
        store.upsert("trading_calendar", pd.DataFrame({"date": days, "is_trading_day": 1}))
        store.ensure_symbols({"600519": "贵州茅台", "000858": "五粮液"})
        rng = np.random.default_rng(3)
        for symbol in ("600519", "000858"):
            ret = rng.normal(0.0005, 0.02, len(days))
            close = 10 * np.cumprod(1 + ret)
            frame = pd.DataFrame(
                {
                    "date": days,
                    "open": close * 0.995,
                    "close": close,
                    "volume": 1e6,
                    "change_pct": ret * 100,
                }
            )
            for adjust in ("", "hfq"):
                part = frame.copy()
                part["symbol"] = symbol
                part["adjust"] = adjust
                part["source"] = "test"
                part["fetched_at"] = "2026-12-15 00:00:00"
                store.upsert("daily_prices", part)
        store.upsert(
            "symbol_daily_info",
            pd.DataFrame(
                {
                    "symbol": ["600519", "000858"],
                    "effective_date": "2024-01-01",
                    "name": ["贵州茅台", "五粮液"],
                    "industry_name": ["白酒", "白酒"],
                    "is_st": 0,
                    "is_listed": 1,
                }
            ),
        )
        store.append_reports(
            pd.DataFrame(
                {
                    "symbol": ["600519", "000858"],
                    "report_period": "2023-12-31",
                    "announcement_date": "2024-03-20",
                    "available_at": "2024-03-20 18:00:00",
                    "roe": [0.30, 0.22],
                    "revenue_yoy": [0.15, 0.10],
                }
            )
        )


def test_strategies_list_and_evaluate(client, db_path):
    _seed_replay_db(db_path)
    listing = client.get("/api/strategies").json()["strategies"]
    assert {"factor_rank", "momentum", "ma_cross"} <= {item["name"] for item in listing}
    body = client.post(
        "/api/strategy/evaluate",
        json={
            "name": "factor_rank",
            "params": {"neutralize": False, "top": 2},
            "start": "2024-06-03",
            "end": "2024-12-31",
            "universe": ["600519", "000858"],
        },
    ).json()
    assert body["strategy"] == "factor_rank"
    assert "sharpe" in body["metrics"]
    assert body["nav"]["rows"]
    bad = client.post(
        "/api/strategy/evaluate",
        json={"name": "nope", "start": "2024-06-03", "end": "2024-12-31"},
    )
    assert bad.status_code == 400


def test_strategy_picks_endpoint(client, db_path):
    _seed_replay_db(db_path)
    body = client.post(
        "/api/strategy/picks",
        json={"top": 2, "universe": ["600519", "000858"]},
    ).json()
    assert body["day"]
    assert [item["name"] for item in body["strategies"]] == [
        "factor_rank",
        "momentum",
        "ma_cross",
    ]
    assert body["strategies"][0]["entries"][0]["symbol"] == "600519"


def test_strategy_picks_per_strategy_cache_and_history(client, db_path):
    _seed_replay_db(db_path)
    payload = {"top": 2, "strategy": "factor_rank", "universe": ["600519", "000858"]}
    first = client.post("/api/strategy/picks", json=payload).json()
    assert len(first["strategies"]) == 1
    assert first["strategies"][0]["cached"] is False
    again = client.post("/api/strategy/picks", json=payload).json()
    assert again["strategies"][0]["cached"] is True
    forced = client.post(
        "/api/strategy/picks", json={**payload, "refresh": True}
    ).json()
    assert forced["strategies"][0]["cached"] is False
    history = client.get("/api/strategy/picks/history?strategy=factor_rank").json()
    assert len(history["rows"]) == 2
    bad = client.post("/api/strategy/picks", json={"strategy": "nope"})
    assert bad.status_code == 400


def test_strategy_evaluate_dividends(client, db_path):
    _seed_replay_db(db_path)
    with Store(db_path) as store:
        store.append_dividends(
            pd.DataFrame(
                {
                    "symbol": ["600519"],
                    "source_event_id": ["600519:2023-12-31:2024-04-01"],
                    "announcement_date": ["2024-04-01"],
                    "ex_date": ["2024-07-01"],
                    "cash_dividend_per_share": [0.5],
                    "status": ["implemented"],
                    "fetched_at": ["2026-12-15 00:00:00"],
                }
            )
        )
    body = {
        "name": "factor_rank",
        "params": {"neutralize": False, "top": 2},
        "start": "2024-06-03",
        "end": "2024-12-31",
        "universe": ["600519", "000858"],
    }
    on = client.post("/api/strategy/evaluate", json=body).json()
    assert on["metrics"]["dividend_income"] > 0
    assert on["dividends"]["rows"]
    off = client.post("/api/strategy/evaluate", json={**body, "dividends": False}).json()
    assert off["metrics"]["dividend_income"] == 0


def test_ingest_dividends_endpoint(client, db_path, monkeypatch):
    bad = client.post("/api/ingest/dividends")
    assert bad.status_code == 400
    frame = pd.DataFrame(
        {
            "symbol": ["600031"],
            "source_event_id": ["600031:2023-12-31:2024-04-01"],
            "announcement_date": ["2024-04-01"],
            "ex_date": ["2024-06-20"],
            "cash_dividend_per_share": [0.5],
            "status": ["implemented"],
        }
    )
    monkeypatch.setattr(AkShareProvider, "dividend_events", lambda self, symbol: frame.copy())
    ok = client.post("/api/ingest/dividends?symbol=600031").json()
    assert ok["rows"] == 1
    assert ok["succeeded"] == ["600031"]


# ---- 数据库链路:db status / issues / ingest(mock 数据源 + 临时库) ----


@pytest.fixture()
def db_path(monkeypatch, tmp_path):
    path = tmp_path / "processed" / "test.db"
    monkeypatch.setattr("freedomquant.web.api._DB_PATH", path)
    monkeypatch.setenv("FREEDOMQUANT_DB", str(path))
    return path


def test_db_status_missing_db(client, db_path):
    response = client.get("/api/db/status")
    assert response.status_code == 404
    assert "数据库不存在" in response.json()["detail"]


def test_ingest_stocks_then_status(client, db_path, monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "stock_list",
        lambda self: pd.DataFrame(
            {"symbol": ["600031", "000001"], "name": ["三一重工", "平安银行"]}
        ),
    )
    summary = client.post("/api/ingest/stocks").json()
    assert summary["total"] == 2 and summary["archived"] == 2
    status = client.get("/api/db/status").json()
    assert status["row_counts"]["symbols"] == 2
    assert status["unresolved_issues"] == 0
    issues = client.get("/api/db/issues").json()
    assert issues["rows"] == []


def test_ingest_earnings_and_snapshot(client, db_path, monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "earnings_cross_section",
        lambda self, period: pd.DataFrame(
            {
                "symbol": ["600031"],
                "name": ["三一重工"],
                "industry": ["工程机械"],
                "revenue": [8e10],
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
    assert client.post("/api/ingest/earnings").status_code == 400
    first = client.post("/api/ingest/earnings?period=20241231").json()
    assert first["inserted"] == 1
    again = client.post("/api/ingest/earnings?period=20241231").json()
    assert again["inserted"] == 0
    snapshot = client.post("/api/ingest/snapshot").json()
    assert snapshot["total"] == 1
    status = client.get("/api/db/status").json()
    assert status["row_counts"]["financial_reports"] == 1
    assert status["row_counts"]["snapshots"] == 1


def test_ingest_daily_rejected_and_unknown(client, db_path):
    daily = client.post("/api/ingest/daily")
    assert daily.status_code == 400
    assert "CLI" in daily.json()["detail"]
    assert client.post("/api/ingest/nope").status_code == 404


def test_ingest_provider_error(client, db_path, monkeypatch):
    def broken(self):
        raise RuntimeError("限流")

    monkeypatch.setattr(AkShareProvider, "market_snapshot", broken)
    response = client.post("/api/ingest/snapshot")
    assert response.status_code == 502
    assert "入库失败" in response.json()["detail"]


def test_db_init_backup_manifest(client, db_path):
    first = client.post("/api/db/init").json()
    assert first["created"] is True
    assert first["status"]["schema_version"] == 4
    again = client.post("/api/db/init").json()
    assert again["created"] is False
    backup = client.post("/api/db/backup").json()
    assert Path(backup["path"]).exists()
    assert backup["size_bytes"] > 0
    manifest = client.post("/api/db/manifest?snapshot=true").json()
    assert manifest["manifest_id"] == 1
    assert Path(manifest["snapshot_path"]).exists()
    plain = client.post("/api/db/manifest").json()
    assert plain["manifest_id"] == 2
    assert plain["snapshot_path"] is None
    # 数据未变,两次指纹哈希一致
    assert plain["content_hash"] == manifest["content_hash"]


def test_db_ops_require_db(client, db_path):
    for operation in ("backup", "manifest", "sync-ledger"):
        assert client.post(f"/api/db/{operation}").status_code == 404


def test_db_sync_ledger(client, db_path, ledger_state):
    client.post("/api/db/init")
    assert client.post("/api/db/sync-ledger").status_code == 404  # 台账未开户
    client.post("/api/account/init", json={"cash": 100000})
    client.post(
        "/api/account/fill",
        json={
            "side": "buy",
            "symbol": "600031",
            "shares": 1000,
            "price": 10.0,
            "date": "2026-12-10",
        },
    )
    first = client.post("/api/db/sync-ledger").json()
    assert first["synced"] == 1 and first["skipped"] == 0
    second = client.post("/api/db/sync-ledger").json()
    assert second["synced"] == 0 and second["skipped"] == 1
    status = client.get("/api/db/status").json()
    assert status["row_counts"]["fills"] == 1


def test_db_table_browsing(client, db_path):
    from freedomquant.data.store import Store

    with Store(db_path) as store:
        store.ensure_symbols({"600031": None})
        for day in ("2026-12-08", "2026-12-09", "2026-12-10"):
            store.upsert(
                "daily_prices",
                pd.DataFrame(
                    {
                        "symbol": ["600031"],
                        "date": [day],
                        "adjust": [""],
                        "close": [10.0],
                        "volume": [1000],
                        "fetched_at": ["2026-12-10 17:00:00"],
                    }
                ),
            )
    tables = client.get("/api/db/tables").json()
    assert {"table": "daily_prices", "rows": 3} in tables
    body = client.get("/api/db/table/daily_prices?limit=2").json()
    assert body["total"] == 3 and len(body["table"]["rows"]) == 2
    page2 = client.get("/api/db/table/daily_prices?limit=2&offset=2").json()
    assert len(page2["table"]["rows"]) == 1
    filtered = client.get("/api/db/table/daily_prices?symbol=600031").json()
    assert filtered["total"] == 3
    assert client.get("/api/db/table/nope").status_code == 404
    bad = client.get("/api/db/table/trading_calendar?symbol=600031")
    assert bad.status_code == 400
    assert "symbol" in bad.json()["detail"]


# ---- 一键更新今日数据:/api/collect 进程管理(mock,不起真进程) ----


def test_collect_start_status_stop(client, db_path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 525252
            spawned.append((command, kwargs))

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    idle = client.get("/api/collect/status").json()
    assert idle["running"] is False and idle["daily_job"] is None

    started = client.post("/api/collect?once=true&workers=2").json()
    assert started == {"started": True, "pid": 525252, "once": True}
    command, kwargs = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "collect", "run"]
    assert "--once" in command and "--db" in command and str(db_path) in command
    assert kwargs["start_new_session"] is True
    assert (db_path.parent / "collect.pid").read_text() == "525252"
    assert (tmp_path / "logs" / "collect.log").exists()

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", lambda pid, sig: None)
    conflict = client.post("/api/collect")
    assert conflict.status_code == 409  # 已在运行,拒绝二次启动
    assert "已在运行" in conflict.json()["detail"]
    running = client.get("/api/collect/status").json()
    assert running["running"] is True and running["pid"] == 525252

    sent = []

    def fake_kill(pid, sig):
        sent.append(sig)
        if sig == 0 and signal.SIGTERM in sent:
            raise ProcessLookupError  # SIGTERM 后进程已退出

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", fake_kill)
    stopped = client.post("/api/collect/stop").json()
    assert stopped == {"stopped": True, "pid": 525252}
    assert not (db_path.parent / "collect.pid").exists()
    assert client.get("/api/collect/status").json()["running"] is False


def test_collect_stop_not_running_and_job_progress(client, db_path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    stopped = client.post("/api/collect/stop").json()
    assert stopped["stopped"] is False and stopped["reason"] == "not_running"

    client.post("/api/db/init")
    from freedomquant.data.store import Store

    with Store(db_path) as store:
        job_id = store.start_job("daily", total_count=100)
        store.update_job_progress(job_id, 40, 2)
    status = client.get("/api/collect/status").json()
    assert status["running"] is False
    assert status["daily_job"] == {
        "job_id": job_id,
        "status": "running",
        "success": 40,
        "failed": 2,
        "total": 100,
    }


def test_collect_dividends_mode(client, db_path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 535353
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    started = client.post("/api/collect?dividends=true&pause=0.5").json()
    assert started["dividends"] is True
    command = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "ingest", "dividends"]
    assert "--all" in command and "0.5" in command
    assert (tmp_path / "logs" / "collect_dividends.log").exists()

    from freedomquant.data.store import Store

    with Store(db_path) as store:
        job_id = store.start_job("dividends", total_count=5583)
        store.update_job_progress(job_id, 120, 3)
    monkeypatch.setattr("freedomquant.data.collect_service.pid_alive", lambda pid: True)
    status = client.get("/api/collect/status").json()
    assert status["mode"] == "dividends"
    assert status["dividends_job"] == {
        "job_id": job_id,
        "status": "running",
        "success": 120,
        "failed": 3,
        "total": 5583,
    }


# ---- 完整性校验与补漏:/api/db/verify + /api/collect?catchup_days ----


def _seed_verify_db(db_path, absent=None):
    from freedomquant.data.store import Store

    absent = absent or {}
    days = list(pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"))
    with Store(db_path) as store:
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


def test_db_verify_endpoint(client, db_path):
    assert client.post("/api/db/verify").status_code == 404  # 库不存在
    client.post("/api/db/init")
    _seed_verify_db(db_path, absent={"600031": ("2026-12-09",)})
    gaps = client.post("/api/db/verify").json()
    assert gaps["status"] == "gaps"
    assert gaps["gaps"] == {"600031": ["2026-12-09"]}
    assert client.get("/api/db/status").json()["verified_until"] is None
    assert client.post("/api/db/verify?repair=true").status_code == 400
    assert client.post("/api/db/verify?online=true&sample=0").status_code == 400
    assert client.post("/api/db/verify?start=2026-12-01").status_code == 400


def test_db_verify_online_repair(client, db_path, monkeypatch):
    client.post("/api/db/init")
    _seed_verify_db(db_path, absent={"600031": ("2026-12-09",)})

    def fake_daily(self, symbol, start, end, *, adjust="qfq", sources=None):
        dates = pd.date_range(
            f"{start[:4]}-{start[4:6]}-{start[6:]}", f"{end[:4]}-{end[4:6]}-{end[6:]}"
        ).strftime("%Y-%m-%d")
        return pd.DataFrame(
            {"date": dates, "close": [10.0] * len(dates), "volume": [1000] * len(dates)}
        )

    monkeypatch.setattr(AkShareProvider, "daily_history", fake_daily)
    result = client.post("/api/db/verify?online=true&sample=5&repair=true").json()
    assert result["status"] == "complete"
    assert result["repaired"] == 1
    assert client.get("/api/db/status").json()["verified_until"] == "2026-12-11"
    marks = client.get("/api/db/table/data_verifications").json()
    assert marks["total"] == 1


def test_collect_catchup_mode(client, db_path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 525253
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    started = client.post("/api/collect?catchup_days=7").json()
    assert started["catchup_days"] == 7 and started["pid"] == 525253
    command = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "ingest", "catchup"]
    assert "--days" in command and "7" in command
    assert "--once" not in command


def test_collect_verify_mode(client, db_path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 525254
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    started = client.post("/api/collect?verify_sample=0&verify_repair=true").json()
    assert started["verify_sample"] == 0 and started["verify_repair"] is True
    assert started["pid"] == 525254
    command = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "db", "verify"]
    assert "--online" in command and "--sample" in command and "0" in command
    assert "--repair" in command


def test_db_issues_ignore(client, db_path):
    client.post("/api/db/init")
    from freedomquant.data.store import Store

    with Store(db_path) as store:
        store.log_issue({"dataset": "daily_prices", "symbol": "000507", "issue_type": "revision"})
        store.log_issue(
            {"dataset": "daily_prices", "symbol": "920001", "issue_type": "fetch_failed"}
        )
    assert client.post("/api/db/issues/ignore").status_code == 400  # 无过滤拒绝
    preview = client.post("/api/db/issues/ignore?issue_type=revision&dry_run=true").json()
    assert preview == {"ignored": 0, "matched": 1, "dry_run": True}
    assert client.get("/api/db/status").json()["unresolved_issues"] == 2
    done = client.post("/api/db/issues/ignore?issue_type=revision").json()
    assert done["ignored"] == 1 and done["dry_run"] is False
    assert client.get("/api/db/status").json()["unresolved_issues"] == 1
    prefix = client.post("/api/db/issues/ignore?issue_type=fetch_failed&symbol_prefix=920").json()
    assert prefix["ignored"] == 1
    assert client.get("/api/db/status").json()["unresolved_issues"] == 0
