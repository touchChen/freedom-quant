import pandas as pd
import pytest

from freedomquant.portfolio.tracker import portfolio_snapshot, risk_report


def _holdings():
    return pd.DataFrame(
        {"symbol": ["600519", "000651"], "shares": [100.0, 200.0], "cost_price": [10.0, 5.0]}
    )


def test_snapshot_weights_and_pnl():
    prices = pd.DataFrame({"symbol": ["600519", "000651"], "close": [12.0, 4.0]})
    result = portfolio_snapshot(_holdings(), prices).set_index("symbol")
    assert result.loc["600519", "market_value"] == pytest.approx(1200)
    assert result.loc["600519", "weight"] == pytest.approx(0.6)
    assert result.loc["000651", "pnl"] == pytest.approx(-200)
    assert result.loc["000651", "pnl_pct"] == pytest.approx(-0.2)
    assert result["weight"].sum() == pytest.approx(1.0)


def test_snapshot_missing_price_raises():
    prices = pd.DataFrame({"symbol": ["600519"], "close": [12.0]})
    with pytest.raises(ValueError, match="Missing prices for: 000651"):
        portfolio_snapshot(_holdings(), prices)


def _history():
    rows = []
    for date, maotai, gree in [
        ("2024-01-01", 10.0, 5.0),
        ("2024-01-02", 11.0, 5.5),
        ("2024-01-03", 10.5, 5.0),
    ]:
        rows.append({"date": date, "symbol": "600519", "close": maotai})
        rows.append({"date": date, "symbol": "000651", "close": gree})
    return pd.DataFrame(rows)


def test_risk_report_summary():
    summary, detail = risk_report(_holdings(), _history())
    assert summary["cumulative_return"] == pytest.approx(2050 / 2000 - 1)
    assert summary["max_drawdown"] == pytest.approx(2050 / 2200 - 1)
    assert summary["concentration_hhi"] == pytest.approx((1050 / 2050) ** 2 + (1000 / 2050) ** 2)
    assert summary["annual_volatility"] > 0
    assert set(detail["symbol"]) == {"600519", "000651"}
    expected = 0.5 * 0.1 + 0.5 * 0.1 + 0.5 * (10.5 / 11 - 1) + 0.5 * (5 / 5.5 - 1)
    assert detail["contribution"].sum() == pytest.approx(expected)
    assert detail["contribution"].sum() > summary["cumulative_return"]


def test_risk_report_missing_history_raises():
    history = _history()
    history = history[history["symbol"] == "600519"]
    with pytest.raises(ValueError, match="Missing history for: 000651"):
        risk_report(_holdings(), history)
