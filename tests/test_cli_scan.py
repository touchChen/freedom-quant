"""scan / replay 两个 CLI 命令的集成测试.

monkeypatch 替换 AkShareProvider,不发真实网络请求;
合成快照与日线保证默认阈值下恰好命中/错过信号,验证命令编排、
缓存复用与输出契约。
"""

import pandas as pd
from typer.testing import CliRunner

from freedomquant.cli import app
from freedomquant.data.akshare_provider import AkShareProvider

runner = CliRunner()


def _snapshot():
    return pd.DataFrame(
        {
            "symbol": ["600001", "300007"],
            "name": ["测试甲", "测试乙"],
            "close": [10.5, 10.5],
            "change_pct": [5.0, 5.0],
            "volume": [300000, 300000],
            "amount": [9e8, 3e8],
            "turnover_rate": [8.0, 8.0],
            "total_mv": [100e8, 80e8],
        }
    )


def _breakout_daily(n=35):
    """平盘后最后一根放量新高:scan 当日榜单用."""
    close = [10.0] * (n - 1) + [10.5]
    volume = [1000.0] * (n - 1) + [3000.0]
    change = [0.0] * (n - 1) + [5.0]
    return pd.DataFrame(
        {
            "date": pd.date_range(end=pd.Timestamp.now().normalize(), periods=n),
            "close": close,
            "volume": volume,
            "change_pct": change,
        }
    )


def _two_cycle_daily():
    """40 根日线、两次完整突破回合(第 25/32 日入场,持有 5 日到期):replay 用."""
    close = [10.0] * 25 + [10.5] * 7 + [11.0] * 8
    volume = [1000.0] * 40
    volume[25] = volume[32] = 3000.0
    change = [0.0] * 40
    change[25] = 5.0
    change[32] = 100 * (11.0 / 10.5 - 1)
    return pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=40),
            "close": close,
            "volume": volume,
            "change_pct": change,
        }
    )


# ---------------------------------------------------------------- scan --
def test_scan_online_fetch_writes_cache_and_report(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: _snapshot())
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _breakout_daily(),
    )
    cache_dir = tmp_path / "raw"
    out = tmp_path / "signals.csv"
    result = runner.invoke(
        app,
        ["scan", "--cache-dir", str(cache_dir), "--pause", "0", "--output", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert "600001" in result.output and "300007" in result.output  # 两者都有突破信号
    assert out.exists()
    date_tag = pd.Timestamp.now().strftime("%Y%m%d")
    assert (cache_dir / f"snapshot_{date_tag}.csv").exists()


def test_scan_reuses_same_day_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")

    def boom(self):
        raise AssertionError("命中缓存时不应再请求快照")

    monkeypatch.setattr(AkShareProvider, "market_snapshot", boom)
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _breakout_daily(),
    )
    cache_dir = tmp_path / "raw"
    cache_dir.mkdir()
    date_tag = pd.Timestamp.now().strftime("%Y%m%d")
    _snapshot().to_csv(cache_dir / f"snapshot_{date_tag}.csv", index=False)
    result = runner.invoke(app, ["scan", "--cache-dir", str(cache_dir), "--pause", "0"])
    assert result.exit_code == 0, result.output
    assert "复用当日快照缓存" in result.output


def test_scan_no_signals_exits_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: _snapshot())
    flat = pd.DataFrame(
        {
            "date": pd.date_range(end=pd.Timestamp.now().normalize(), periods=35),
            "close": [10.0] * 35,
            "volume": [1000.0] * 35,
            "change_pct": [0.0] * 35,
        }
    )
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": flat,
    )
    result = runner.invoke(app, ["scan", "--cache-dir", str(tmp_path), "--pause", "0"])
    assert result.exit_code == 0, result.output
    assert "没有标的通过突破筛选" in result.output


# ---------------------------------------------------------------- replay --
def test_replay_reports_trades_and_benchmark(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _two_cycle_daily(),
    )
    out = tmp_path / "detail.csv"
    result = runner.invoke(
        app,
        ["replay", "600001", "--start", "20250101", "--end", "20250215", "--output", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert "2 次入场信号" in result.output
    assert "完整回合 2 笔" in result.output
    assert "胜率" in result.output
    assert "策略累计收益" in result.output
    assert out.exists()


def test_replay_infers_price_limit(tmp_path, monkeypatch):
    """688 开头自动按 20% 涨跌停推断(打印行里的口径提示)."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _two_cycle_daily(),
    )
    result = runner.invoke(app, ["replay", "688981", "--start", "20250101", "--end", "20250215"])
    assert result.exit_code == 0, result.output
    assert "20%" in result.output


# ---------------------------------------------------------- record + track --
def test_scan_record_writes_signal_log(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(AkShareProvider, "market_snapshot", lambda self: _snapshot())
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _breakout_daily(),
    )
    record = tmp_path / "signals_log.csv"
    result = runner.invoke(
        app,
        ["scan", "--cache-dir", str(tmp_path / "raw"), "--pause", "0", "--record", str(record)],
    )
    assert result.exit_code == 0, result.output
    assert record.exists()
    assert "已写入信号日志" in result.output
    log = pd.read_csv(record, dtype={"symbol": str})
    assert set(log["symbol"]) == {"600001", "300007"}
    assert "scan_date" in log.columns


def test_track_cli_aggregates_outcomes(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    log = pd.DataFrame(
        {
            "scan_date": ["2025-01-21", "2025-01-21"],
            "symbol": ["600001", "600002"],
            "name": ["甲", "乙"],
        }
    )
    path = tmp_path / "signals_log.csv"
    log.to_csv(path, index=False)

    def fake_history(self, symbol, start, end, adjust="qfq"):
        n = 30 if symbol == "600001" else 22  # 前者已到期离场,后者仍在持有
        close = [10.0] * n
        close[20] = 10.5
        return pd.DataFrame(
            {
                "date": pd.date_range("2025-01-01", periods=n),
                "close": close,
                "volume": [1000.0] * n,
            }
        )

    monkeypatch.setattr(AkShareProvider, "daily_history", fake_history)
    result = runner.invoke(app, ["track", str(path), "--pause", "0"])
    assert result.exit_code == 0, result.output
    assert "已完成 1" in result.output
    assert "持仓中 1" in result.output
    assert "胜率" in result.output


def test_track_cli_rejects_empty_log(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("scan_date,symbol\n", encoding="utf-8")
    result = runner.invoke(app, ["track", str(path)])
    assert result.exit_code == 1
    assert "信号日志为空" in result.output


def test_replay_rejects_short_history(tmp_path, monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, adjust="qfq": _breakout_daily(n=15),
    )
    result = runner.invoke(app, ["replay", "600001", "--start", "20250101", "--end", "20250110"])
    assert result.exit_code == 1
    assert "过短" in result.output
