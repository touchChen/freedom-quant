import pandas as pd
import pytest

from freedomquant.backtest.moving_average import run_moving_average_backtest


def test_backtest_shifts_signal():
    prices = pd.DataFrame({
        "date": pd.date_range("2024-01-01", periods=8),
        "close": [1, 2, 3, 4, 5, 6, 7, 8],
    })
    result = run_moving_average_backtest(prices, fast_window=2, slow_window=3)
    assert result.loc[0, "position"] == 0
    assert result.loc[2, "position"] == 0


def test_invalid_windows_raise():
    with pytest.raises(ValueError):
        run_moving_average_backtest(
            pd.DataFrame({"date": [], "close": []}), fast_window=5, slow_window=3
        )
