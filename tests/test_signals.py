"""strategy.signals 日志落盘与跟踪统计的单元测试(离线合成数据)."""

import pandas as pd
import pytest

from freedomquant.strategy.signals import append_signals, evaluate_signals, summarize


def _daily(start="2025-01-01", n=30, entry_index=20, post_close=None):
    """构造平盘-信号-平盘日线;post_close 为信号日之后的收盘价(默认沿用信号收盘)."""
    close = [10.0] * n
    close[entry_index] = 10.5
    if post_close is not None:
        for i in range(entry_index + 1, n):
            close[i] = post_close
    return pd.DataFrame(
        {
            "date": pd.date_range(start, periods=n),
            "close": close,
            "volume": [1000.0] * n,
        }
    )


# ---------------------------------------------------------------- 日志 --
def test_append_signals_creates_and_overwrites_same_day(tmp_path):
    log = tmp_path / "signals_log.csv"
    day1 = pd.DataFrame({"symbol": ["600001", "300007"], "close": [10.5, 20.0]})
    append_signals(log, day1, "2025-02-05")
    # 同日重跑:结果只剩第二次的内容;跨日追加
    day2 = pd.DataFrame({"symbol": ["600001"], "close": [10.6]})
    append_signals(log, day2, "2025-02-05")
    append_signals(log, day1, "2025-02-06")
    table = pd.read_csv(log, dtype={"symbol": str})
    assert table["scan_date"].tolist() == ["2025-02-05", "2025-02-06", "2025-02-06"]
    assert table["symbol"].tolist() == ["600001", "300007", "600001"]


def test_append_signals_empty_log_dir(tmp_path):
    log = tmp_path / "nested" / "dir" / "signals_log.csv"
    frame = pd.DataFrame({"symbol": ["600001"], "close": [10.5]})
    out = append_signals(log, frame, "2025-02-05")
    assert log.exists() and len(out) == 1


# ---------------------------------------------------------------- 评估 --
def test_evaluate_completed_holding_and_missing():
    log = pd.DataFrame(
        {
            "scan_date": ["2025-01-21", "2025-01-21", "2025-01-21", "2024-12-31"],
            "symbol": ["600001", "600002", "600003", "600001"],
            "name": ["甲", "乙", "丙", "甲"],
        }
    )

    def load(symbol):
        if symbol == "600001":
            # 信号日 2025-01-21,之后平价,25 日到期离场 → 毛收益 0
            return _daily(n=30, entry_index=20, post_close=10.5)
        if symbol == "600002":
            return _daily(n=22, entry_index=20)  # 数据只到信号后 1 根 → 仍在持有
        return pd.DataFrame()  # 600003 取数失败

    out = evaluate_signals(log, load, hold_days=5, atr_mult=0, fee_load=0.0035)
    by = {(r["symbol"], str(r["scan_date"])): r for _, r in out.iterrows()}
    done = by[("600001", "2025-01-21")]
    assert done["status"] == "completed"
    assert done["holding_days"] == 5
    assert done["gross_return"] == pytest.approx(10.5 / 10.5 - 1)
    assert done["net_return"] == pytest.approx(-0.0035)
    assert not done["stop_hit"]
    assert by[("600002", "2025-01-21")]["status"] == "holding"
    assert by[("600003", "2025-01-21")]["status"] == "missing_data"
    # 600001 的第二个信号日不在日线中(2024 年区间未拉取)→ missing_data
    assert by[("600001", "2024-12-31")]["status"] == "missing_data"


def test_evaluate_stop_loss_exit():
    log = pd.DataFrame({"scan_date": ["2025-01-21"], "symbol": ["600001"]})
    frame = _daily(n=30, entry_index=20, post_close=8.0)  # 信号次日暴跌
    out = evaluate_signals(log, lambda s: frame, hold_days=5, atr_mult=0)
    # atr_mult=0 时无止损,仍是 5 日到期
    assert out.iloc[0]["status"] == "completed" and out.iloc[0]["holding_days"] == 5
    with_hl = frame.copy()
    with_hl["high"] = with_hl["close"] + 0.1
    with_hl["low"] = with_hl["close"] - 0.1
    out2 = evaluate_signals(log, lambda s: with_hl, hold_days=5, atr_mult=2.0)
    assert out2.iloc[0]["status"] == "completed"
    assert out2.iloc[0]["stop_hit"] == True  # noqa: E712
    assert out2.iloc[0]["holding_days"] == 1
    assert out2.iloc[0]["gross_return"] == pytest.approx(8.0 / 10.5 - 1)


def test_evaluate_requires_columns():
    with pytest.raises(ValueError, match="scan_date"):
        evaluate_signals(pd.DataFrame({"symbol": ["x"]}), lambda s: pd.DataFrame())


# ---------------------------------------------------------------- 汇总 --
def test_summarize_monthly_and_overall():
    results = pd.DataFrame(
        {
            "scan_date": ["2025-01-10", "2025-01-20", "2025-02-05", "2025-02-06", "2025-02-07"],
            "symbol": ["a", "a", "a", "b", "c"],
            "status": ["completed", "completed", "completed", "holding", "missing_data"],
            "gross_return": [0.05, -0.02, 0.10, None, None],
            "net_return": [0.0465, -0.0235, 0.0965, None, None],
            "holding_days": [5, 2, 4, 1, None],
        }
    )
    monthly, overall = summarize(results)
    assert overall["total"] == 5 and overall["completed"] == 3
    assert overall["holding"] == 1 and overall["missing_data"] == 1
    assert overall["win_rate"] == pytest.approx(2 / 3)
    assert len(monthly) == 2
    jan = monthly[monthly["month"] == "2025-01"].iloc[0]
    assert jan["n"] == 2 and jan["win_rate"] == pytest.approx(0.5)


def test_summarize_without_completed():
    results = pd.DataFrame({"scan_date": ["2025-01-10"], "status": ["holding"]})
    monthly, overall = summarize(results)
    assert monthly.empty and overall["completed"] == 0
    assert pd.isna(overall["win_rate"])
