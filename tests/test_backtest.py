import pandas as pd
import pytest

from freedomquant.backtest.moving_average import run_moving_average_backtest


def test_backtest_shifts_signal():
    prices = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=8),
            "close": [1, 2, 3, 4, 5, 6, 7, 8],
        }
    )
    result = run_moving_average_backtest(prices, fast_window=2, slow_window=3)
    assert result.loc[0, "position"] == 0
    assert result.loc[2, "position"] == 0


def test_invalid_windows_raise():
    with pytest.raises(ValueError):
        run_moving_average_backtest(
            pd.DataFrame({"date": [], "close": []}), fast_window=5, slow_window=3
        )


def _prices(close, **extra):
    frame = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=len(close)), "close": close})
    for column, values in extra.items():
        frame[column] = values
    return frame


def test_costs_reduce_equity_and_charge_both_sides():
    close = [1, 2, 3, 4, 5, 4, 3, 2, 1]
    free = run_moving_average_backtest(_prices(close), fast_window=2, slow_window=3)
    costed = run_moving_average_backtest(
        _prices(close),
        fast_window=2,
        slow_window=3,
        commission_rate=0.001,
        slippage_rate=0.002,
        stamp_duty_rate=0.005,
    )
    assert costed["strategy_equity"].iloc[-1] < free["strategy_equity"].iloc[-1]
    # .loc[标签] 在类型 stub 里是"标量 | Series"联合(标签可能命中多行),
    # 先用布尔掩码锁定 Series 再 .iloc[0],静态与运行时都确定是标量
    buy_costs = costed.loc[costed["trade"] == 1, "cost"]
    sell_costs = costed.loc[costed["trade"] == -1, "cost"]
    assert buy_costs.iloc[0] == pytest.approx(0.003)
    assert sell_costs.iloc[0] == pytest.approx(0.008)


def test_suspension_blocks_trade_until_resumption():
    close = [1, 2, 3, 4, 5, 6, 7, 8]
    volume = [100] * 8
    volume[2] = 0
    result = run_moving_average_backtest(
        _prices(close, volume=volume), fast_window=2, slow_window=3
    )
    assert result.loc[2, "trade"] == 0
    assert result.loc[3, "trade"] == 1
    assert result.loc[3, "position"] == 0
    assert result.loc[4, "position"] == 1


def test_limit_up_blocks_buy():
    close = [10, 10.1, 11.11, 11.22, 11.33, 11.44]
    change_pct = [0.0, 1.0, 10.0, 1.0, 1.0, 1.0]
    result = run_moving_average_backtest(
        _prices(close, change_pct=change_pct),
        fast_window=2,
        slow_window=3,
        price_limit_pct=10.0,
    )
    assert result.loc[2, "trade"] == 0
    assert result.loc[3, "trade"] == 1
    assert result.loc[3, "position"] == 0
    assert result.loc[4, "position"] == 1


def test_limit_down_blocks_sell():
    close = [10, 10.1, 10.2, 10.3, 10.4, 10.3, 9.27, 9.18, 9.09]
    change_pct = [0.0, 1.0, 1.0, 1.0, 1.0, -1.0, -10.0, -1.0, -1.0]
    result = run_moving_average_backtest(
        _prices(close, change_pct=change_pct),
        fast_window=2,
        slow_window=3,
        price_limit_pct=10.0,
        stamp_duty_rate=0.0005,
    )
    assert result.loc[6, "trade"] == 0
    assert result.loc[7, "trade"] == -1
    assert result.loc[7, "cost"] == pytest.approx(0.0005)
    assert result.loc[7, "position"] == 1
    assert result.loc[8, "position"] == 0


def test_defaults_match_frictionless_model():
    close = [1, 2, 3, 4, 5, 4, 3, 2, 1]
    result = run_moving_average_backtest(_prices(close), fast_window=2, slow_window=3)
    expected_position = result["signal"].shift(1).fillna(0.0)
    assert (result["position"] == expected_position).all()
    assert (result["cost"] == 0).all()


def test_invalid_cost_params_raise():
    prices = _prices([1, 2, 3])
    with pytest.raises(ValueError, match="non-negative"):
        run_moving_average_backtest(prices, commission_rate=-0.1)
    with pytest.raises(ValueError, match="positive"):
        run_moving_average_backtest(prices, price_limit_pct=0)
