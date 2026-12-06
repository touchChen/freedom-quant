"""CLI 双输入模式(CSV / --symbol 在线)的测试.

monkeypatch 替换 AkShareProvider 的方法,验证参数解析与数据源选择逻辑,
不发真实网络请求(真实链路已有手工端到端验证)。
"""

import re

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

    def fake_history(self, symbol, start, end):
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
    monkeypatch.setattr(AkShareProvider, "daily_history", lambda self, s, a, b: PRICES.copy())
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
