"""CLI 双输入模式(CSV / --symbol 在线)的测试.

monkeypatch 替换 AkShareProvider 的方法,验证参数解析与数据源选择逻辑,
不发真实网络请求(真实链路已有手工端到端验证)。
"""

import os
import re
import time

import pandas as pd
from typer.testing import CliRunner

from freedomquant.cli import app
from freedomquant.data.akshare_provider import AkShareProvider

runner = CliRunner()


def strip_ansi(text: str) -> str:
    """剥离 ANSI 颜色码:CI 里 Typer 检测到 GITHUB_ACTIONS 会强制彩色输出,把 --symbol 等词拆开。"""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


# fundamentals 所需的归一化财务数据(含 calculate_ratios 的 5 个必需列)
FINANCIALS = pd.DataFrame(
    {
        "symbol": ["600031", "600031"],
        "report_period": ["2025-12-31", "2024-12-31"],
        "report_type": ["年报", "年报"],
        "revenue": [1000.0, 800.0],
        "net_profit": [100.0, 60.0],
        "total_assets": [2000.0, 1800.0],
        "total_equity": [1200.0, 1100.0],
        "total_liabilities": [800.0, 700.0],
    }
)

PRICES = pd.DataFrame(
    {
        "date": pd.date_range("2024-01-01", periods=8).strftime("%Y-%m-%d"),
        "close": [10.0, 10.5, 11.0, 10.8, 11.5, 12.0, 11.8, 12.5],
    }
)


# -------------------------------------------------------------------------- --
# fundamentals
# -------------------------------------------------------------------------- --
def test_fundamentals_symbol_mode(monkeypatch):
    """--symbol 模式:应把参数原样传给 provider.financials,并成功渲染结果。"""
    calls = {}

    def fake_financials(self, symbol, *, yearly=False, limit=8):
        calls.update(symbol=symbol, yearly=yearly, limit=limit)
        return FINANCIALS.copy()

    monkeypatch.setattr(AkShareProvider, "financials", fake_financials)
    monkeypatch.setenv("COLUMNS", "200")  # 否则 rich 按 80 列渲染,长表单元格会被截断
    result = runner.invoke(app, ["fundamentals", "--symbol", "600031", "--yearly", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert calls == {"symbol": "600031", "yearly": True, "limit": 2}
    assert "600031" in result.output


def test_fundamentals_csv_mode(tmp_path, monkeypatch):
    """CSV 模式(回归):原有用法不受影响。"""
    monkeypatch.setenv("COLUMNS", "200")
    path = tmp_path / "fin.csv"
    FINANCIALS.to_csv(path, index=False)
    result = runner.invoke(app, ["fundamentals", str(path)])
    assert result.exit_code == 0, result.output
    assert "600031" in result.output


def test_fundamentals_needs_source():
    """两个数据源都不给 → 拒绝。"""
    result = runner.invoke(app, ["fundamentals"])
    assert result.exit_code != 0
    assert "provide either a CSV path or --symbol" in strip_ansi(result.output)


def test_fundamentals_rejects_both_sources(tmp_path):
    """CSV 与 --symbol 同时给 → 拒绝(注意需真实存在的文件才能走到该层校验)。"""
    path = tmp_path / "fin.csv"
    FINANCIALS.to_csv(path, index=False)
    result = runner.invoke(app, ["fundamentals", str(path), "--symbol", "600031"])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_fundamentals_symbol_empty_result(monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "financials",
        lambda self, symbol, *, yearly=False, limit=8: FINANCIALS.iloc[0:0],
    )
    result = runner.invoke(app, ["fundamentals", "-s", "999999"])
    assert result.exit_code == 1
    assert "没有获取到财务数据" in result.output


# -------------------------------------------------------------------------- --
# screen
# -------------------------------------------------------------------------- --
def test_screen_csv_mode(tmp_path, monkeypatch):
    """CSV 模式:roe_simple=100/1200≈0.083、debt_to_assets=800/2000=0.4、
    营收增速(升序后 800→1000)=0.25。同时满足三阈值的行应保留。"""
    monkeypatch.setenv("COLUMNS", "200")
    path = tmp_path / "fin.csv"
    FINANCIALS.to_csv(path, index=False)
    result = runner.invoke(
        app,
        [
            "screen",
            str(path),
            "--min-roe",
            "0.05",
            "--max-debt-to-assets",
            "0.5",
            "--min-revenue-growth",
            "0.2",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "1/2 个报告期通过筛选" in result.output
    # 最早一期(2024-12-31)无环比基数,应被增速条件过滤掉
    assert "2025-12-31" in result.output
    assert "2024-12-31" not in result.output


def test_screen_symbol_mode(monkeypatch):
    calls = {}

    def fake_financials(self, symbol, *, yearly=False, limit=8):
        calls.update(symbol=symbol, yearly=yearly, limit=limit)
        return FINANCIALS.copy()

    monkeypatch.setattr(AkShareProvider, "financials", fake_financials)
    monkeypatch.setenv("COLUMNS", "200")
    result = runner.invoke(
        app,
        [
            "screen",
            "--symbol",
            "600031",
            "--yearly",
            "--limit",
            "2",
            "--max-debt-to-assets",
            "0.5",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == {"symbol": "600031", "yearly": True, "limit": 2}
    assert "个报告期通过筛选" in result.output


def test_screen_requires_at_least_one_filter(tmp_path):
    """不给任何阈值 → 拒绝,且不应触发取数。"""
    path = tmp_path / "fin.csv"
    FINANCIALS.to_csv(path, index=False)
    result = runner.invoke(app, ["screen", str(path)])
    assert result.exit_code != 0
    assert "at least one filter" in result.output


def test_screen_empty_result_exits_nonzero(tmp_path, monkeypatch):
    """阈值过严全部过滤掉 → 友好提示 + 退出码 1。"""
    monkeypatch.setenv("COLUMNS", "200")
    path = tmp_path / "fin.csv"
    FINANCIALS.to_csv(path, index=False)
    result = runner.invoke(app, ["screen", str(path), "--min-roe", "0.99"])
    assert result.exit_code == 1
    assert "没有报告期通过筛选" in result.output


def test_screen_needs_source():
    result = runner.invoke(app, ["screen", "--min-roe", "0.1"])
    assert result.exit_code != 0
    assert "provide either a CSV path or --symbol" in strip_ansi(result.output)


# -------------------------------------------------------------------------- --
# backtest
# -------------------------------------------------------------------------- --
def test_backtest_symbol_mode(monkeypatch):
    """--symbol 模式:应调用 daily_history(symbol, start, end) 并输出累计收益。"""
    calls = {}

    def fake_history(self, symbol, start, end, *, adjust="qfq"):
        calls.update(symbol=symbol, start=start, end=end)
        return PRICES.copy()

    monkeypatch.setattr(AkShareProvider, "daily_history", fake_history)
    result = runner.invoke(
        app,
        [
            "backtest",
            "-s",
            "600031",
            "--start",
            "20240101",
            "--end",
            "20240131",
            "--fast",
            "2",
            "--slow",
            "4",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == {"symbol": "600031", "start": "20240101", "end": "20240131"}
    assert "策略累计收益" in result.output


def test_backtest_symbol_requires_dates(monkeypatch):
    monkeypatch.setattr(
        AkShareProvider, "daily_history", lambda self, s, a, b, *, adjust="qfq": PRICES.copy()
    )
    result = runner.invoke(app, ["backtest", "-s", "600031"])
    assert result.exit_code != 0
    assert "--start and --end are required" in strip_ansi(result.output)


def test_backtest_csv_mode(tmp_path):
    path = tmp_path / "prices.csv"
    PRICES.to_csv(path, index=False)
    result = runner.invoke(app, ["backtest", str(path), "--fast", "2", "--slow", "4"])
    assert result.exit_code == 0, result.output
    assert "策略累计收益" in result.output


def test_backtest_window_check_first(monkeypatch):
    """fast>=slow 应在取数之前就被拒绝(不浪费网络请求)。"""

    def boom(*args, **kwargs):  # pragma: no cover - 不应被调用
        raise AssertionError("provider must not be called when params are invalid")

    monkeypatch.setattr(AkShareProvider, "daily_history", boom)
    result = runner.invoke(
        app,
        ["backtest", "-s", "600031", "--start", "a", "--end", "b", "--fast", "60", "--slow", "20"],
    )
    assert result.exit_code != 0
    assert "fast must be smaller than slow" in result.output


# -------------------------------------------------------------------------- --
# growth / valuation / rank / stocks / portfolio
# -------------------------------------------------------------------------- --
def _quarterly_financials():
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


def test_growth_csv_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    path = tmp_path / "quarterly.csv"
    _quarterly_financials().to_csv(path, index=False)
    result = runner.invoke(app, ["growth", str(path)])
    assert result.exit_code == 0, result.output
    assert "revenue_ttm" in result.output
    assert "revenue_qoq" in result.output


def test_growth_symbol_mode(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(
        AkShareProvider,
        "financials",
        lambda self, symbol, *, yearly=False, limit=8: _quarterly_financials(),
    )
    result = runner.invoke(app, ["growth", "-s", "600031"])
    assert result.exit_code == 0, result.output
    assert "revenue_ttm" in result.output


def _indicators():
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4).strftime("%Y-%m-%d"),
            "pe_ttm": [10.0, 20.0, 30.0, 40.0],
            "pb": [4.0, 3.0, 2.0, 1.0],
            "dv_ttm": [1.0, 2.0, 3.0, 4.0],
        }
    )


def test_valuation_symbol_mode(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(AkShareProvider, "valuation_indicators", lambda self, symbol: _indicators())
    result = runner.invoke(app, ["valuation", "-s", "600519", "--years", "1"])
    assert result.exit_code == 0, result.output
    assert "pe_ttm" in result.output


def test_valuation_csv_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    path = tmp_path / "indicators.csv"
    _indicators().to_csv(path, index=False)
    result = runner.invoke(app, ["valuation", str(path)])
    assert result.exit_code == 0, result.output
    assert "dv_ttm" in result.output


def test_valuation_needs_source():
    result = runner.invoke(app, ["valuation"])
    assert result.exit_code != 0
    assert "provide either a CSV path or --symbol" in strip_ansi(result.output)


def test_rank_no_neutralize(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    frame = pd.DataFrame(
        {
            "symbol": ["000001", "000002", "000003"],
            "industry": ["银行", "银行", "白酒"],
            "roe": [0.1, 0.2, 0.3],
            "pe_ttm": [5.0, 8.0, 30.0],
        }
    )
    path = tmp_path / "factors.csv"
    frame.to_csv(path, index=False)
    result = runner.invoke(
        app,
        [
            "rank",
            str(path),
            "--weight",
            "roe=1",
            "--weight",
            "pe_ttm=-1",
            "--top",
            "2",
            "--no-neutralize",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "000002" in result.output
    assert "000001" not in result.output


def test_rank_rejects_bad_weight(tmp_path):
    path = tmp_path / "factors.csv"
    pd.DataFrame({"symbol": ["000001"], "roe": [0.2]}).to_csv(path, index=False)
    result = runner.invoke(app, ["rank", str(path), "--weight", "roe"])
    assert result.exit_code != 0
    assert "name=value" in strip_ansi(result.output)


def test_stocks_fetch_and_cache(tmp_path, monkeypatch):
    listing = pd.DataFrame({"symbol": ["600519"], "name": ["贵州茅台"]})
    monkeypatch.setattr(AkShareProvider, "stock_list", lambda self: listing.copy())
    out = tmp_path / "list.csv"
    result = runner.invoke(app, ["stocks", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert out.exists()

    def no_fetch(self):
        raise AssertionError("cache should prevent fetching")

    monkeypatch.setattr(AkShareProvider, "stock_list", no_fetch)
    cached = runner.invoke(app, ["stocks", "--output", str(out), "--max-age-days", "7"])
    assert cached.exit_code == 0, cached.output
    assert "缓存" in cached.output

    stale = time.time() - 10 * 86400
    os.utime(out, (stale, stale))
    monkeypatch.setattr(AkShareProvider, "stock_list", lambda self: listing.copy())
    refreshed = runner.invoke(app, ["stocks", "--output", str(out)])
    assert refreshed.exit_code == 0, refreshed.output
    assert "已保存" in refreshed.output


def _portfolio_inputs(tmp_path):
    holdings = pd.DataFrame(
        {"symbol": ["600519", "000651"], "shares": [100.0, 200.0], "cost_price": [10.0, 5.0]}
    )
    holdings_path = tmp_path / "holdings.csv"
    holdings.to_csv(holdings_path, index=False)
    return holdings_path


def test_portfolio_snapshot_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    holdings_path = _portfolio_inputs(tmp_path)
    prices = pd.DataFrame({"symbol": ["600519", "000651"], "close": [12.0, 4.0]})
    prices_path = tmp_path / "prices.csv"
    prices.to_csv(prices_path, index=False)
    result = runner.invoke(app, ["portfolio", str(holdings_path), str(prices_path)])
    assert result.exit_code == 0, result.output
    assert "组合持仓" in result.output
    assert "最大回撤" not in result.output


def test_portfolio_history_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    holdings_path = _portfolio_inputs(tmp_path)
    rows = []
    for date, maotai, gree in [
        ("2024-01-01", 10.0, 5.0),
        ("2024-01-02", 11.0, 5.5),
        ("2024-01-03", 10.5, 5.0),
    ]:
        rows.append({"date": date, "symbol": "600519", "close": maotai})
        rows.append({"date": date, "symbol": "000651", "close": gree})
    prices_path = tmp_path / "history.csv"
    pd.DataFrame(rows).to_csv(prices_path, index=False)
    result = runner.invoke(app, ["portfolio", str(holdings_path), str(prices_path)])
    assert result.exit_code == 0, result.output
    assert "最大回撤" in result.output
    assert "收益归因" in result.output


def test_backtest_friction_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    prices = pd.DataFrame(
        {"date": pd.date_range("2024-01-01", periods=8), "close": [1, 2, 3, 4, 5, 6, 7, 8]}
    )
    path = tmp_path / "prices.csv"
    prices.to_csv(path, index=False)
    default = runner.invoke(app, ["backtest", str(path), "--fast", "2", "--slow", "3"])
    assert default.exit_code == 0, default.output
    assert "含成本与交易约束" in default.output
    free = runner.invoke(
        app,
        [
            "backtest",
            str(path),
            "--fast",
            "2",
            "--slow",
            "3",
            "--commission",
            "0",
            "--stamp-duty",
            "0",
            "--slippage",
            "0",
            "--price-limit",
            "0",
        ],
    )
    assert free.exit_code == 0, free.output
    assert "无摩擦" in free.output


# -------------------------------------------------------------------------- --
# cross-section
# -------------------------------------------------------------------------- --
def test_cross_section_period_mode(tmp_path, monkeypatch):
    frame = pd.DataFrame(
        {
            "symbol": ["600519"],
            "name": ["贵州茅台"],
            "roe": [0.25],
            "announcement_date": ["2025-10-28"],
        }
    )
    monkeypatch.setattr(AkShareProvider, "earnings_cross_section", lambda self, period: frame)
    out = tmp_path / "cs.csv"
    result = runner.invoke(app, ["cross-section", "--period", "20250930", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert out.exists()
    assert "已保存" in result.output


def test_cross_section_spot_mode(monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "market_snapshot",
        lambda self: pd.DataFrame({"symbol": ["600519"], "name": ["贵州茅台"], "close": [1500.0]}),
    )
    result = runner.invoke(app, ["cross-section", "--spot"])
    assert result.exit_code == 0, result.output
    assert "共 1 只股票" in result.output


def test_cross_section_source_validation():
    missing = runner.invoke(app, ["cross-section"])
    assert missing.exit_code != 0
    assert "provide either --period" in strip_ansi(missing.output)
    both = runner.invoke(app, ["cross-section", "--period", "20250930", "--spot"])
    assert both.exit_code != 0
    assert "mutually exclusive" in strip_ansi(both.output)


# -------------------------------------------------------------------------- --
# account / plan(实盘台账与每日计划)
# -------------------------------------------------------------------------- --
def test_account_init_show_fill_history(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    state = tmp_path / "ledger.json"
    args = ["--state", str(state)]

    result = runner.invoke(app, ["account", "init", "--cash", "100000", *args])
    assert result.exit_code == 0, result.output
    assert "已开户" in result.output

    again = runner.invoke(app, ["account", "init", "--cash", "50000", *args])
    assert again.exit_code != 0
    assert "--force" in strip_ansi(again.output)

    result = runner.invoke(
        app,
        ["account", "fill", "buy", "600031", "1000", "10.0", "--date", "2026-12-11", *args],
    )
    assert result.exit_code == 0, result.output
    assert "89,995.00" in result.output

    blocked = runner.invoke(
        app,
        ["account", "fill", "sell", "600031", "1000", "10.5", "--date", "2026-12-11", *args],
    )
    assert blocked.exit_code != 0
    assert "可卖不足" in strip_ansi(blocked.output)

    result = runner.invoke(
        app,
        ["account", "fill", "sell", "600031", "500", "11.0", "--date", "2026-12-14", *args],
    )
    assert result.exit_code == 0, result.output
    assert "已实现净利" in result.output

    result = runner.invoke(app, ["account", "show", *args])
    assert result.exit_code == 0, result.output
    assert "600031" in result.output

    result = runner.invoke(app, ["account", "history", *args])
    assert result.exit_code == 0, result.output
    assert "realized_pnl" in result.output


def test_account_missing_state_hints_init(tmp_path):
    result = runner.invoke(app, ["account", "show", "--state", str(tmp_path / "none.json")])
    assert result.exit_code != 0
    assert "quant account init" in strip_ansi(result.output)


def test_plan_stop_loss_and_buys(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    state = tmp_path / "ledger.json"
    args = ["--state", str(state)]
    runner.invoke(app, ["account", "init", "--cash", "20000", *args])
    runner.invoke(
        app,
        ["account", "fill", "buy", "600031", "1000", "10.0", "--date", "2026-12-11", *args],
    )
    prices = tmp_path / "prices.csv"
    pd.DataFrame({"symbol": ["600031"], "close": [9.0]}).to_csv(prices, index=False)
    candidates = tmp_path / "candidates.csv"
    pd.DataFrame(
        {
            "symbol": ["600519", "000858"],
            "industry": ["白酒", "白酒"],
            "roe": [0.30, 0.22],
            "close": [10.0, 8.0],
        }
    ).to_csv(candidates, index=False)

    result = runner.invoke(
        app,
        [
            "plan",
            str(prices),
            "--candidates",
            str(candidates),
            "--weight",
            "roe=1.0",
            "--no-neutralize",
            "--date",
            "2026-12-14",
            *args,
        ],
    )
    assert result.exit_code == 0, result.output
    assert "止损" in result.output
    assert "600519" in result.output
    assert "剩余槽位" in result.output


def test_plan_sell_weak_quality(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    state = tmp_path / "ledger.json"
    args = ["--state", str(state)]
    runner.invoke(app, ["account", "init", "--cash", "20000", *args])
    runner.invoke(
        app,
        ["account", "fill", "buy", "600031", "1000", "10.0", "--date", "2026-12-11", *args],
    )
    prices = tmp_path / "prices.csv"
    pd.DataFrame({"symbol": ["600031"], "close": [10.5]}).to_csv(prices, index=False)
    candidates = tmp_path / "candidates.csv"
    pd.DataFrame(
        {
            "symbol": ["600519", "000858", "600031"],
            "industry": ["白酒", "白酒", "工程机械"],
            "roe": [0.30, 0.22, 0.02],
            "close": [10.0, 8.0, 10.5],
        }
    ).to_csv(candidates, index=False)
    result = runner.invoke(
        app,
        [
            "plan",
            str(prices),
            "--candidates",
            str(candidates),
            "--weight",
            "roe=1.0",
            "--no-neutralize",
            "--sell-weak",
            "0.5",
            "--date",
            "2026-12-14",
            *args,
        ],
    )
    assert result.exit_code == 0, result.output
    assert "评分偏弱" in strip_ansi(result.output)


def _seed_strategy_db(path):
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


def test_strategy_list_and_evaluate(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    listing = runner.invoke(app, ["strategy", "list"])
    assert listing.exit_code == 0, listing.output
    assert "factor_rank" in strip_ansi(listing.output)

    db = tmp_path / "strategy.db"
    _seed_strategy_db(db)
    result = runner.invoke(
        app,
        [
            "strategy",
            "evaluate",
            "factor_rank",
            "--start",
            "2024-06-03",
            "--end",
            "2024-12-31",
            "--universe",
            "600519,000858",
            "--param",
            "neutralize=false",
            "--db",
            str(db),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "评估指标" in strip_ansi(result.output)

    compare = runner.invoke(
        app,
        [
            "strategy",
            "compare",
            "factor_rank,momentum",
            "--start",
            "2024-06-03",
            "--end",
            "2024-12-31",
            "--universe",
            "600519,000858",
            "--db",
            str(db),
        ],
    )
    assert compare.exit_code == 0, compare.output
    assert "策略对比" in strip_ansi(compare.output)

    unknown = runner.invoke(
        app,
        [
            "strategy",
            "evaluate",
            "nope",
            "--start",
            "2024-06-03",
            "--end",
            "2024-12-31",
            "--db",
            str(db),
        ],
    )
    assert unknown.exit_code != 0
    assert "未知策略" in strip_ansi(unknown.output)


def test_strategy_picks_and_history(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    db = tmp_path / "strategy.db"
    _seed_strategy_db(db)
    first = runner.invoke(
        app, ["strategy", "picks", "factor_rank", "--top", "2", "--db", str(db)]
    )
    assert first.exit_code == 0, first.output
    assert "新算" in strip_ansi(first.output)
    again = runner.invoke(
        app, ["strategy", "picks", "factor_rank", "--top", "2", "--db", str(db)]
    )
    assert again.exit_code == 0, again.output
    assert "归档" in strip_ansi(again.output)
    history = runner.invoke(app, ["strategy", "history", "--db", str(db)])
    assert history.exit_code == 0, history.output
    assert "历史选股记录" in strip_ansi(history.output)
    assert "600519" in strip_ansi(history.output)


def test_ingest_dividends_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    db = tmp_path / "dividends.db"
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
    monkeypatch.setattr(
        "freedomquant.cli.AkShareProvider.dividend_events", lambda self, symbol: frame.copy()
    )
    result = runner.invoke(
        app, ["ingest", "dividends", "--symbol", "600031", "--pause", "0", "--db", str(db)]
    )
    assert result.exit_code == 0, result.output
    assert "分红入库" in strip_ansi(result.output)
    bad = runner.invoke(app, ["ingest", "dividends", "--db", str(db)])
    assert bad.exit_code != 0


def test_plan_candidates_require_weight(tmp_path):
    state = tmp_path / "ledger.json"
    runner.invoke(app, ["account", "init", "--cash", "10000", "--state", str(state)])
    prices = tmp_path / "prices.csv"
    pd.DataFrame({"symbol": ["600031"], "close": [10.0]}).to_csv(prices, index=False)
    candidates = tmp_path / "candidates.csv"
    pd.DataFrame({"symbol": ["600519"], "roe": [0.3], "close": [10.0]}).to_csv(
        candidates, index=False
    )
    result = runner.invoke(
        app,
        ["plan", str(prices), "--candidates", str(candidates), "--state", str(state)],
    )
    assert result.exit_code != 0
    assert "at least one --weight" in strip_ansi(result.output)
