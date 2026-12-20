"""每日计划单元测试:止损止盈、T+1 槽位不变式、预算与整手(不触网)."""

import pandas as pd
import pytest

from freedomquant.portfolio.ledger import Ledger
from freedomquant.portfolio.planner import generate_plan

WEIGHTS = {"roe": 1.0}


def _candidates():
    return pd.DataFrame(
        {
            "symbol": ["600519", "000858", "000651", "601398"],
            "industry": ["白酒", "白酒", "家电", "银行"],
            "roe": [0.30, 0.22, 0.20, 0.10],
            "close": [10.0, 8.0, 5.0, 1500.0],
        }
    )


def _held_ledger(cash=90000, buy_day=None):
    ledger = Ledger(cash=cash, positions=[{"symbol": "600031", "shares": 1000, "cost_price": 10.0}])
    if buy_day:
        ledger.transactions.append(
            {
                "date": buy_day,
                "symbol": "600031",
                "side": "buy",
                "shares": 1000,
                "price": 10.0,
                "fee": 5.0,
                "cash_after": cash,
            }
        )
    return ledger


def _prices(close):
    return pd.DataFrame({"symbol": ["600031"], "close": [close]})


def test_stop_loss_triggers_sell():
    plan = generate_plan(_held_ledger(), _prices(9.0), plan_day="2026-12-14", neutralize=False)
    assert len(plan["sells"]) == 1
    assert plan["sells"][0]["shares"] == 1000
    assert plan["sells"][0]["price"] == 9.0
    assert "止损" in plan["sells"][0]["reason"]
    assert plan["buys"] == []


def test_take_profit_triggers_sell():
    plan = generate_plan(_held_ledger(), _prices(12.5), plan_day="2026-12-14", neutralize=False)
    assert "止盈" in plan["sells"][0]["reason"]


def test_hold_between_thresholds_no_sell():
    plan = generate_plan(_held_ledger(), _prices(10.5), plan_day="2026-12-14", neutralize=False)
    assert plan["sells"] == []


def test_t1_locked_exit_does_not_release_slot():
    """槽位不变式:当日买入的止损股不可卖,仍占槽位,不得分给新股票。"""
    ledger = _held_ledger(buy_day="2026-12-14")
    plan = generate_plan(
        ledger,
        _prices(9.0),
        _candidates(),
        weights=WEIGHTS,
        max_positions=1,
        neutralize=False,
        plan_day="2026-12-14",
    )
    assert plan["sells"][0]["shares"] == 0
    assert "T+1" in plan["sells"][0]["reason"]
    assert plan["slots"] == 0
    assert plan["buys"] == []
    assert plan["cash_after_estimate"] == plan["cash_before"]


def test_executable_exit_releases_slot_and_funds_buy():
    ledger = _held_ledger(cash=10000, buy_day="2026-12-11")
    plan = generate_plan(
        ledger,
        _prices(9.0),
        _candidates(),
        weights=WEIGHTS,
        max_positions=1,
        neutralize=False,
        plan_day="2026-12-14",
    )
    assert plan["sells"][0]["shares"] == 1000
    assert plan["slots"] == 1
    assert len(plan["buys"]) == 1
    buy = plan["buys"][0]
    assert buy["symbol"] == "600519"
    proceeds = 9000 - (5.0 + 9000 * 0.0005)
    budget = 10000 + proceeds
    assert buy["shares"] == int(budget // 1000) * 100
    assert buy["shares"] % 100 == 0
    assert plan["cash_after_estimate"] >= 0


def test_lot_sizing_affordability_and_slots():
    ledger = Ledger(cash=20000)
    plan = generate_plan(
        ledger,
        pd.DataFrame({"symbol": [], "close": []}),
        _candidates(),
        weights=WEIGHTS,
        max_positions=2,
        neutralize=False,
        plan_day="2026-12-14",
    )
    assert plan["slots"] == 2
    assert [buy["symbol"] for buy in plan["buys"]] == ["600519", "000858"]
    for buy in plan["buys"]:
        assert buy["shares"] % 100 == 0
        assert buy["shares"] * buy["price"] <= 10000
    assert all(buy["symbol"] != "601398" for buy in plan["buys"])


def test_excludes_held_symbols():
    ledger = Ledger(cash=20000, positions=[{"symbol": "600519", "shares": 100, "cost_price": 10.0}])
    prices = pd.DataFrame({"symbol": ["600519"], "close": [10.0]})
    plan = generate_plan(
        ledger,
        prices,
        _candidates(),
        weights=WEIGHTS,
        max_positions=3,
        neutralize=False,
        plan_day="2026-12-14",
    )
    assert all(buy["symbol"] != "600519" for buy in plan["buys"])
    assert plan["slots"] == 2


def test_candidates_require_close_column():
    candidates = _candidates().drop(columns="close")
    with pytest.raises(ValueError, match="close"):
        generate_plan(
            Ledger(cash=20000),
            pd.DataFrame({"symbol": [], "close": []}),
            candidates,
            weights=WEIGHTS,
            neutralize=False,
        )


def test_missing_price_for_holding_raises():
    with pytest.raises(ValueError, match="Missing prices"):
        generate_plan(
            _held_ledger(),
            pd.DataFrame({"symbol": ["600519"], "close": [10.0]}),
            plan_day="2026-12-14",
        )


def test_no_candidates_only_snapshot_and_sells():
    plan = generate_plan(_held_ledger(), _prices(9.0), plan_day="2026-12-14", neutralize=False)
    assert not plan["snapshot"].empty
    assert plan["buys"] == []
    assert plan["sells"][0]["shares"] == 1000


def _candidates_with_held(roe):
    return pd.concat(
        [
            _candidates(),
            pd.DataFrame(
                {"symbol": ["600031"], "industry": ["工程机械"], "roe": [roe], "close": [10.0]}
            ),
        ],
        ignore_index=True,
    )


def test_quality_sell_flags_weak_holding():
    """持仓评分排名后 50% → 提示卖出,释放槽位并参与买入预算。"""
    ledger = _held_ledger(buy_day="2026-12-11")
    plan = generate_plan(
        ledger,
        _prices(10.5),
        _candidates_with_held(0.02),
        weights=WEIGHTS,
        neutralize=False,
        plan_day="2026-12-14",
        quality_sell_pct=0.5,
    )
    assert len(plan["sells"]) == 1
    sell = plan["sells"][0]
    assert sell["symbol"] == "600031"
    assert sell["shares"] == 1000
    assert "评分偏弱" in sell["reason"]
    assert "5/5" in sell["reason"]
    assert plan["slots"] == 5
    assert plan["buys"][0]["symbol"] == "600519"


def test_quality_sell_keeps_strong_holding():
    ledger = _held_ledger(buy_day="2026-12-11")
    plan = generate_plan(
        ledger,
        _prices(10.5),
        _candidates_with_held(0.35),
        weights=WEIGHTS,
        neutralize=False,
        plan_day="2026-12-14",
        quality_sell_pct=0.5,
    )
    assert plan["sells"] == []


def test_quality_sell_t1_locked_does_not_release_slot():
    ledger = _held_ledger(buy_day="2026-12-14")
    plan = generate_plan(
        ledger,
        _prices(10.5),
        _candidates_with_held(0.02),
        weights=WEIGHTS,
        max_positions=1,
        neutralize=False,
        plan_day="2026-12-14",
        quality_sell_pct=0.5,
    )
    assert plan["sells"][0]["shares"] == 0
    assert "T+1" in plan["sells"][0]["reason"]
    assert plan["slots"] == 0
    assert plan["buys"] == []


def test_quality_sell_skips_holding_without_factor_data():
    """持仓不在横截面内或因子缺失 → 无法评判,不做评分卖出。"""
    ledger = _held_ledger(buy_day="2026-12-11")
    for candidates in (_candidates(), _candidates_with_held(None)):
        plan = generate_plan(
            ledger,
            _prices(10.5),
            candidates,
            weights=WEIGHTS,
            neutralize=False,
            plan_day="2026-12-14",
            quality_sell_pct=0.5,
        )
        assert plan["sells"] == []


def test_quality_sell_pct_validation():
    with pytest.raises(ValueError, match="quality_sell_pct"):
        generate_plan(
            _held_ledger(),
            _prices(10.5),
            _candidates_with_held(0.02),
            weights=WEIGHTS,
            neutralize=False,
            plan_day="2026-12-14",
            quality_sell_pct=0,
        )


def test_buys_skip_nan_score_candidates():
    """因子缺失无法打分的候选不参与买入(哪怕买得起)。"""
    candidates = _candidates()
    candidates.loc[len(candidates)] = {
        "symbol": "999999",
        "industry": "其他",
        "roe": None,
        "close": 1.0,
    }
    plan = generate_plan(
        Ledger(cash=20000),
        pd.DataFrame({"symbol": [], "close": []}),
        candidates,
        weights=WEIGHTS,
        max_positions=5,
        neutralize=False,
        plan_day="2026-12-14",
    )
    assert len(plan["buys"]) == 3
    assert all(buy["symbol"] != "999999" for buy in plan["buys"])
