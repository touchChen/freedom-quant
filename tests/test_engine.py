"""backtest.engine 通用执行引擎的单元测试(与 moving_average 原行为对齐)."""

import pandas as pd
import pytest

from freedomquant.backtest.engine import extract_trades, prepare_prices, simulate


def _frame(close, **extra):
    frame = pd.DataFrame({"date": pd.date_range("2025-01-01", periods=len(close)), "close": close})
    for column, values in extra.items():
        frame[column] = values
    return frame


def test_prepare_requires_close_column():
    with pytest.raises(ValueError, match="Missing required columns"):
        prepare_prices(pd.DataFrame({"date": []}))


def test_prepare_sorts_and_coerces():
    frame = pd.DataFrame(
        {"date": ["2025-01-03", "2025-01-01", "2025-01-02"], "close": ["3", "1", "bad"]}
    )
    out = prepare_prices(frame)
    assert out["close"].tolist() == [1.0, 3.0]  # "bad" 行剔除、日期升序
    assert out["date"].iloc[0] == pd.Timestamp("2025-01-01")


def test_simulate_costs_and_position_shift():
    close = [10.0, 11.0, 12.0, 13.0]
    result = simulate(
        _frame(close),
        [0, 1, 1, 0],
        commission_rate=0.001,
        slippage_rate=0.002,
        stamp_duty_rate=0.005,
    )
    assert result["trade"].tolist() == [0.0, 1.0, 0.0, -1.0]
    assert result["cost"].iloc[1] == pytest.approx(0.003)  # 买入双边
    assert result["cost"].iloc[3] == pytest.approx(0.008)  # 卖出加印花税
    assert result["position"].tolist() == [0.0, 0.0, 1.0, 1.0]


def test_simulate_limit_up_blocks_entry():
    close = [10.0, 10.0, 11.1, 11.2]
    change_pct = [0.0, 0.0, 11.0, 1.0]
    result = simulate(_frame(close, change_pct=change_pct), [0, 0, 1, 1], price_limit_pct=10.0)
    assert result["trade"].iloc[2] == 0.0  # 涨停日买不进
    assert result["trade"].iloc[3] == 1.0  # 次日补执行


def test_simulate_rejects_bad_params():
    with pytest.raises(ValueError, match="non-negative"):
        simulate(_frame([1, 2, 3]), [0, 1, 1], commission_rate=-0.1)
    with pytest.raises(ValueError, match="positive"):
        simulate(_frame([1, 2, 3]), [0, 1, 1], price_limit_pct=0)
    with pytest.raises(ValueError, match="signal length"):
        simulate(_frame([1, 2, 3]), [0, 1])


def test_extract_trades_pairs_and_drops_open_position():
    close = [10.0, 11.0, 12.0, 13.0, 14.0]
    result = simulate(_frame(close), [0, 1, 1, 0, 1])  # 期末第 3 笔未平仓
    trades = extract_trades(result)
    assert len(trades) == 1
    row = trades.iloc[0]
    assert row["entry_date"] == pd.Timestamp("2025-01-02")
    assert row["exit_date"] == pd.Timestamp("2025-01-04")
    assert row["holding_days"] == 2
    assert row["gross_return"] == pytest.approx(13.0 / 11.0 - 1)


def test_extract_trades_requires_columns():
    with pytest.raises(ValueError, match="Missing required columns"):
        extract_trades(pd.DataFrame({"date": []}))
