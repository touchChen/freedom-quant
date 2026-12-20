"""策略模块层测试:契约/注册表/PIT Context/组合回放不变式(纯本地,不触网)."""

import numpy as np
import pandas as pd
import pytest

from freedomquant.backtest.metrics import max_drawdown, nav_metrics
from freedomquant.backtest.portfolio import replay
from freedomquant.data.store import Store
from freedomquant.strategy.base import Advice, get_strategy, list_strategies, validate_advice
from freedomquant.strategy.context import Context

SYMBOLS = ["600519", "000858", "000651", "601398", "600031"]


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.db") as opened:
        days = pd.bdate_range("2024-01-01", periods=300).strftime("%Y-%m-%d").tolist()
        opened.upsert("trading_calendar", pd.DataFrame({"date": days, "is_trading_day": 1}))
        opened.ensure_symbols({symbol: symbol for symbol in SYMBOLS})
        rng = np.random.default_rng(7)
        for index, symbol in enumerate(SYMBOLS):
            ret = rng.normal(0.0006 * (index + 1), 0.02, len(days))
            close = 10 * np.cumprod(1 + ret)
            frame = pd.DataFrame(
                {
                    "date": days,
                    "open": close * 0.995,
                    "close": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "volume": 1000000,
                    "amount": close * 1e6,
                    "change_pct": ret * 100,
                }
            )
            for adjust in ("", "hfq"):
                part = frame.copy()
                part["symbol"] = symbol
                part["adjust"] = adjust
                part["source"] = "test"
                part["fetched_at"] = "2026-12-15 00:00:00"
                opened.upsert("daily_prices", part)
        opened.upsert(
            "symbol_daily_info",
            pd.DataFrame(
                {
                    "symbol": SYMBOLS,
                    "effective_date": "2024-01-01",
                    "name": SYMBOLS,
                    "industry_name": ["白酒", "白酒", "家电", "银行", "机械"],
                    "is_st": 0,
                    "is_listed": 1,
                }
            ),
        )
        opened.append_reports(
            pd.DataFrame(
                {
                    "symbol": SYMBOLS,
                    "report_period": "2023-12-31",
                    "announcement_date": "2024-03-20",
                    "available_at": "2024-03-20 18:00:00",
                    "roe": [0.30, 0.22, 0.20, 0.10, 0.05],
                    "revenue_yoy": [0.15, 0.10, 0.08, 0.05, 0.02],
                    "revenue": 1e10,
                    "net_profit": 1e9,
                }
            )
        )
        yield opened


def test_registry_lists_and_instantiates():
    names = {item["name"] for item in list_strategies()}
    assert {"factor_rank", "momentum", "ma_cross"} <= names
    strategy = get_strategy("factor_rank", {"top": 3})
    assert strategy.params["top"] == 3
    with pytest.raises(ValueError, match="未知策略"):
        get_strategy("nope")


def test_validate_advice_rejects_forbidden_and_sorts():
    advice = Advice(
        day="2026-12-15",
        entries=[
            {"symbol": "600519", "score": 1.0},
            {"symbol": "600031", "score": 2.0, "target_price": 20},
            {"symbol": "bad", "score": 3.0},
            {"symbol": "000858", "score": 0.5, "confidence": 1.5},
        ],
        exits=[{"symbol": "600031", "reason": "弱"}, {"symbol": "600519"}],
    )
    result = validate_advice(advice)
    assert [item["symbol"] for item in result.entries] == ["600519"]
    assert [item["symbol"] for item in result.exits] == ["600031"]
    assert len(result.meta["rejected"]) == 4


def test_context_pit_no_lookahead(store):
    before = Context(store, "2024-03-19")
    assert before.cross_section().empty  # 公告日前看不到财报
    after = Context(store, "2024-03-20")
    assert len(after.cross_section()) == len(SYMBOLS)
    history = after.history("600519")
    assert history["date"].max() <= "2024-03-20"


def test_factor_rank_entries_and_quality_exits(store):
    strategy = get_strategy("factor_rank", {"top": 2, "neutralize": False})
    ctx = Context(store, "2024-06-03", holdings=("600031",))
    advice = strategy.evaluate(ctx)
    assert [item["symbol"] for item in advice.entries] == ["600519", "000858"]
    assert advice.exits and advice.exits[0]["symbol"] == "600031"


def test_momentum_ranks_by_return(store):
    strategy = get_strategy("momentum", {"lookback": 120, "top": 2, "exclude_recent": 20})
    advice = strategy.evaluate(Context(store, "2024-09-02"))
    assert len(advice.entries) == 2
    assert advice.entries[0]["score"] >= advice.entries[1]["score"]


def test_replay_t1_and_slot_invariant(store):
    strategy = get_strategy("factor_rank", {"top": 5, "neutralize": False})
    result = replay(
        store, strategy, start="2024-06-03", end="2024-12-31", universe=SYMBOLS, max_positions=2
    )
    assert (result["nav"]["positions"] <= 2).all()
    for trade in result["trades"].to_dict("records"):
        assert trade["sell_day"] > trade["buy_day"]  # T+1:不可能当日买卖
    assert result["metrics"]["round_trips"] == len(result["trades"])


def test_replay_benchmark_excess(store):
    strategy = get_strategy("ma_cross", {"symbol": "600519"})
    result = replay(
        store,
        strategy,
        start="2024-06-03",
        end="2024-12-31",
        universe=["600519"],
        benchmark="600519",
    )
    assert "benchmark_return" in result["metrics"]
    assert result["metrics"]["excess_return"] == pytest.approx(
        result["metrics"]["total_return"] - result["metrics"]["benchmark_return"]
    )


def test_replay_requires_calendar(tmp_path):
    with Store(tmp_path / "empty.db") as empty:
        with pytest.raises(ValueError, match="交易日历"):
            replay(empty, get_strategy("factor_rank"), start="2024-01-01", end="2024-06-01")


def test_metrics_drawdown_and_sharpe():
    nav = pd.Series([1.0, 1.2, 0.9, 1.1])
    assert max_drawdown(nav) == pytest.approx(0.25)
    metrics = nav_metrics(nav)
    assert metrics["total_return"] == pytest.approx(0.1)
    assert max_drawdown(pd.Series([1.0, 1.1, 1.2])) == 0.0


def test_current_picks_three_strategies(store):
    from freedomquant.strategy.picks import current_picks

    result = current_picks(store, top=3, universe=SYMBOLS)
    assert [item["name"] for item in result["strategies"]] == [
        "factor_rank",
        "momentum",
        "ma_cross",
    ]
    factor = result["strategies"][0]["entries"]
    assert factor[0]["symbol"] == "600519"
    assert factor[0]["name"] == "600519"
    assert "close" in factor[0] and "industry" in factor[0]
    assert all(len(item["entries"]) <= 3 for item in result["strategies"])


def test_strategy_picks_cache_refresh_and_history(store):
    from freedomquant.strategy.picks import strategy_picks

    first = strategy_picks(store, "factor_rank", top=2, universe=SYMBOLS)
    assert first["cached"] is False
    assert first["entries"][0]["symbol"] == "600519"
    again = strategy_picks(store, "factor_rank", top=2, universe=SYMBOLS)
    assert again["cached"] is True
    assert again["entries"][0]["symbol"] == "600519"
    forced = strategy_picks(store, "factor_rank", top=2, universe=SYMBOLS, refresh=True)
    assert forced["cached"] is False
    other = strategy_picks(store, "factor_rank", top=3, universe=SYMBOLS)
    assert other["cached"] is False  # 参数变 → 新指纹,独立归档
    history = store.picks_history("factor_rank")
    assert len(history) == 5  # top2 两只 + top3 三只,同日两套参数并存
    with pytest.raises(ValueError, match="不支持的选股策略"):
        strategy_picks(store, "nope", universe=SYMBOLS)


def test_dividend_tax_rate_brackets():
    from freedomquant.backtest.portfolio import dividend_tax_rate

    assert dividend_tax_rate(30) == 0.20
    assert dividend_tax_rate(31) == 0.10
    assert dividend_tax_rate(365) == 0.10
    assert dividend_tax_rate(366) == 0.0


class _BuyHold:
    """测试桩:首日建议买入 600031,到达 sell_day 后建议退出。"""

    name = "buy_hold"
    params: dict = {}

    def __init__(self, sell_day: str | None = None):
        self.sell_day = sell_day

    def evaluate(self, ctx):
        advice = Advice(day=ctx.day)
        if self.sell_day and ctx.day >= self.sell_day:
            advice.exits = [{"symbol": "600031", "reason": "测试退出"}]
        else:
            advice.entries = [{"symbol": "600031", "score": 1.0}]
        return advice


def _flat_store(tmp_path, *, ex_date, dps=0.0, transfer=0.0, drop_price=False):
    """单股平价库:10 元横盘 40 个交易日,除权日可降价模拟真实除权。"""
    opened = Store(tmp_path / "flat.db")
    days = pd.bdate_range("2024-01-01", periods=40).strftime("%Y-%m-%d").tolist()
    opened.upsert("trading_calendar", pd.DataFrame({"date": days, "is_trading_day": 1}))
    opened.ensure_symbols({"600031": "600031"})
    price = [
        10.0 if (not drop_price or day < ex_date) else 10.0 / (1 + transfer) for day in days
    ]
    frame = pd.DataFrame(
        {
            "date": days,
            "open": price,
            "close": price,
            "high": price,
            "low": price,
            "volume": 1e6,
            "amount": 1e7,
            "change_pct": 0.0,
        }
    )
    for adjust in ("", "hfq"):
        part = frame.copy()
        part["symbol"] = "600031"
        part["adjust"] = adjust
        part["source"] = "test"
        part["fetched_at"] = "2026-12-15 00:00:00"
        opened.upsert("daily_prices", part)
    opened.append_dividends(
        pd.DataFrame(
            {
                "symbol": ["600031"],
                "source_event_id": ["600031:2023-12-31:2024-04-01"],
                "announcement_date": ["2024-04-01"],
                "ex_date": [ex_date],
                "cash_dividend_per_share": [dps],
                "bonus_shares": [0.0],
                "transfer_shares": [transfer],
                "status": ["implemented"],
                "fetched_at": ["2026-12-15 00:00:00"],
            }
        )
    )
    return opened


def test_replay_dividend_cash_and_tax(tmp_path):
    days = pd.bdate_range("2024-01-01", periods=40).strftime("%Y-%m-%d").tolist()
    with _flat_store(tmp_path, ex_date=days[10], dps=0.5) as store:
        result = replay(
            store,
            _BuyHold(sell_day=days[20]),
            start=days[0],
            end=days[30],
            universe=["600031"],
            max_positions=2,
        )
        assert result["metrics"]["dividend_income"] == 2500.0  # 5000 股 × 0.5 元
        assert result["metrics"]["dividend_tax"] == 500.0  # 持股 28 天 ≤1 月 → 20%
        trade = result["trades"].iloc[0]
        assert trade["shares"] == 5000
        assert trade["dividend"] == 2500.0
        assert trade["dividend_tax"] == 500.0
        assert trade["pnl"] == pytest.approx(1950.0)  # 分红净额 - 双边费用
        assert len(result["dividends"]) == 1
    with _flat_store(tmp_path, ex_date=days[10], dps=0.5) as store:
        off = replay(
            store,
            _BuyHold(sell_day=days[20]),
            start=days[0],
            end=days[30],
            universe=["600031"],
            max_positions=2,
            dividends=False,
        )
        assert off["metrics"]["dividend_income"] == 0.0
        assert off["dividends"].empty


def test_replay_bonus_shares_dilute_cost(tmp_path):
    days = pd.bdate_range("2024-01-01", periods=40).strftime("%Y-%m-%d").tolist()
    with _flat_store(tmp_path, ex_date=days[10], transfer=0.5, drop_price=True) as store:
        result = replay(
            store,
            _BuyHold(sell_day=days[20]),
            start=days[0],
            end=days[30],
            universe=["600031"],
            max_positions=2,
        )
    trade = result["trades"].iloc[0]
    assert trade["shares"] == 7500  # 10 转 5:5000 → 7500
    assert trade["buy_price"] == pytest.approx(10 / 1.5)  # 成本同比例摊薄
    assert result["dividends"].iloc[0]["bonus_transfer_ratio"] == 0.5
