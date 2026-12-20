"""台账单元测试:费用口径、A 股约束、持久化(不触网)."""

import pytest

from freedomquant.portfolio.ledger import Ledger, estimate_fee


def test_estimate_fee_min_commission_and_stamp():
    assert estimate_fee(10000, "buy") == 5.0
    assert estimate_fee(10000, "sell") == 10.0
    assert estimate_fee(100000, "buy") == 25.0
    assert estimate_fee(100000, "sell") == 75.0


def test_buy_updates_cash_and_position():
    ledger = Ledger(cash=100000)
    tx = ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    assert ledger.cash == 89995.0
    position = ledger.position("600031")
    assert position["shares"] == 1000
    assert position["cost_price"] == 10.0
    assert position["buy_fee"] == 5.0
    assert tx["fee"] == 5.0
    assert tx["cash_after"] == 89995.0


def test_weighted_average_cost_and_buy_fee_accumulation():
    ledger = Ledger(cash=100000)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    ledger.record_fill(side="buy", symbol="600031", shares=500, price=11.0, day="2026-12-14")
    position = ledger.position("600031")
    assert position["shares"] == 1500
    assert position["cost_price"] == pytest.approx((10000 + 5500) / 1500)
    assert position["buy_fee"] == pytest.approx(10.0)


def test_realized_pnl_includes_both_fees():
    """评审锚定例:买 1000@10 费 5,卖 1000@11 费 10 → 净利 985 而非 990。"""
    ledger = Ledger(cash=100000)
    ledger.record_fill(
        side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11", fee=5.0
    )
    tx = ledger.record_fill(
        side="sell", symbol="600031", shares=1000, price=11.0, day="2026-12-14", fee=10.0
    )
    assert tx["realized_pnl"] == 985.0
    assert tx["buy_fee_allocated"] == 5.0
    assert ledger.cash == pytest.approx(100000 - 10005 + 11000 - 10)
    assert ledger.position("600031") is None


def test_realized_pnl_default_fees():
    ledger = Ledger(cash=100000)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    tx = ledger.record_fill(side="sell", symbol="600031", shares=1000, price=11.0, day="2026-12-14")
    assert tx["fee"] == 10.5
    assert tx["realized_pnl"] == pytest.approx(1000 - 10.5 - 5.0)


def test_partial_sell_allocates_buy_fee_proportionally():
    ledger = Ledger(cash=100000)
    ledger.record_fill(
        side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11", fee=5.0
    )
    tx = ledger.record_fill(
        side="sell", symbol="600031", shares=500, price=11.0, day="2026-12-14", fee=10.0
    )
    assert tx["buy_fee_allocated"] == 2.5
    assert tx["realized_pnl"] == pytest.approx(500 - 10.0 - 2.5)
    position = ledger.position("600031")
    assert position["shares"] == 500
    assert position["buy_fee"] == pytest.approx(2.5)


def test_t1_same_day_sell_rejected_next_day_ok():
    ledger = Ledger(cash=100000)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    assert ledger.available_shares("600031", "2026-12-11") == 0
    with pytest.raises(ValueError, match="可卖不足"):
        ledger.record_fill(side="sell", symbol="600031", shares=1000, price=10.5, day="2026-12-11")
    assert ledger.cash == 89995.0
    assert len(ledger.transactions) == 1
    assert ledger.available_shares("600031", "2026-12-14") == 1000
    ledger.record_fill(side="sell", symbol="600031", shares=1000, price=10.5, day="2026-12-14")
    assert ledger.position("600031") is None


def test_buy_must_be_whole_lots():
    ledger = Ledger(cash=100000)
    with pytest.raises(ValueError, match="整手"):
        ledger.record_fill(side="buy", symbol="600031", shares=150, price=10.0)
    assert ledger.cash == 100000
    assert ledger.positions == []


def test_insufficient_cash_rejected_without_state_change():
    ledger = Ledger(cash=1000)
    with pytest.raises(ValueError, match="现金不足"):
        ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0)
    assert ledger.cash == 1000
    assert ledger.transactions == []


def test_sell_unheld_or_over_available_rejected():
    ledger = Ledger(cash=100000)
    with pytest.raises(ValueError, match="未持有"):
        ledger.record_fill(side="sell", symbol="600031", shares=100, price=10.0)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    with pytest.raises(ValueError, match="可卖不足"):
        ledger.record_fill(side="sell", symbol="600031", shares=1500, price=10.0, day="2026-12-14")


def test_odd_lot_sell_allowed():
    ledger = Ledger(cash=90000, positions=[{"symbol": "600031", "shares": 150, "cost_price": 10.0}])
    ledger.record_fill(side="sell", symbol="600031", shares=150, price=10.0, day="2026-12-14")
    assert ledger.position("600031") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"side": "hold", "symbol": "600031", "shares": 100, "price": 10.0},
        {"side": "buy", "symbol": "60003", "shares": 100, "price": 10.0},
        {"side": "buy", "symbol": "6000311", "shares": 100, "price": 10.0},
        {"side": "buy", "symbol": "60003a", "shares": 100, "price": 10.0},
        {"side": "buy", "symbol": "600031", "shares": 0, "price": 10.0},
        {"side": "buy", "symbol": "600031", "shares": 100, "price": -1.0},
    ],
)
def test_invalid_inputs_rejected(kwargs):
    ledger = Ledger(cash=100000)
    with pytest.raises(ValueError):
        ledger.record_fill(**kwargs)
    assert ledger.transactions == []


def test_save_load_roundtrip(tmp_path):
    ledger = Ledger(cash=100000)
    ledger.record_fill(side="buy", symbol="600031", shares=1000, price=10.0, day="2026-12-11")
    ledger.record_fill(side="sell", symbol="600031", shares=500, price=11.0, day="2026-12-14")
    path = tmp_path / "nested" / "ledger.json"
    ledger.save(path)
    loaded = Ledger.load(path)
    assert loaded.cash == ledger.cash
    assert loaded.positions == ledger.positions
    assert loaded.transactions == ledger.transactions


def test_load_missing_raises(tmp_path):
    with pytest.raises(ValueError, match="台账不存在"):
        Ledger.load(tmp_path / "missing.json")


def test_legacy_position_without_buy_fee():
    """旧版台账无 buy_fee 字段:卖出按 0 分摊,不报错。"""
    ledger = Ledger(
        cash=90000, positions=[{"symbol": "600031", "shares": 1000, "cost_price": 10.0}]
    )
    tx = ledger.record_fill(
        side="sell", symbol="600031", shares=1000, price=11.0, day="2026-12-14", fee=10.0
    )
    assert tx["realized_pnl"] == 990.0
    assert tx["buy_fee_allocated"] == 0.0
