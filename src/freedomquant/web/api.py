"""FastAPI 接口层:把数据源与分析模块包装为 JSON 端点,供 React 工作台调用.

运行方式: ``quant serve --port 8000``(需安装 web extra: pip install -e ".[web]")。
表格类端点统一返回 {"columns": [...], "rows": [[...]]}(NaN -> null),
前端用通用 DataTable 渲染。

数据读路径 DB 优先(repository 层):默认只读本地 SQLite,库内无数据或
显式 refresh=true 时才走 provider 抓取并落库;入库/采集端点为写路径。
估值分位(valuation)依赖长周期 PE/PB 历史,仍为在线专用端点。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from freedomquant.analysis.factors import composite_score
from freedomquant.analysis.fundamentals import add_revenue_growth, calculate_ratios
from freedomquant.analysis.screening import screen_stocks
from freedomquant.analysis.ttm import add_ttm, add_yoy_qoq, single_quarter
from freedomquant.analysis.valuation import valuation_percentiles
from freedomquant.backtest.engine import extract_trades, simulate
from freedomquant.backtest.moving_average import run_moving_average_backtest
from freedomquant.backtest.portfolio import replay as portfolio_replay
from freedomquant.data import collect_service, repository
from freedomquant.data import ingest as ingest_ops
from freedomquant.data import verify as verify_ops
from freedomquant.data.akshare_provider import AkShareProvider
from freedomquant.data.store import Store
from freedomquant.portfolio.ledger import Ledger
from freedomquant.portfolio.planner import generate_plan
from freedomquant.portfolio.tracker import portfolio_snapshot, risk_report
from freedomquant.strategy.base import get_strategy, list_strategies
from freedomquant.strategy.breakout import (
    generate_signals,
    price_limit_pct,
    scan_candidates,
)
from freedomquant.strategy.picks import PICK_STRATEGIES, current_picks
from freedomquant.strategy.picks import strategy_picks as compute_picks
from freedomquant.strategy.signals import append_signals, evaluate_signals, summarize

_DATA_DIR = Path(__file__).resolve().parents[3] / "data"
_DEFAULT_STATE = _DATA_DIR / "processed" / "ledger.json"
_DB_PATH = _DATA_DIR / "processed" / "freedomquant.db"


def _db_path() -> Path:
    """运行时解析库路径:FREEDOMQUANT_DB 环境变量优先,其次 _DB_PATH。"""
    override = os.environ.get("FREEDOMQUANT_DB")
    return Path(override) if override else _DB_PATH


def _read_store() -> Store:
    """读路径用库连接:不存在时自动建库迁移(读不到数据会走抓取落库)。"""
    return Store(_db_path())


_SAMPLES = {
    "financials": "sample_financials.csv",
    "prices": "sample_prices.csv",
    "factors": "sample_factors.csv",
    "holdings": "sample_holdings.csv",
    "portfolio_prices": "sample_portfolio_prices.csv",
}


def _table(frame: pd.DataFrame) -> dict[str, Any]:
    clean = frame.astype(object).where(pd.notna(frame), None)
    return {"columns": [str(column) for column in clean.columns], "rows": clean.values.tolist()}


def _provider_call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except ImportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"数据获取失败：{exc}") from exc


def _backtest_summary(result: pd.DataFrame) -> dict[str, float]:
    return {
        "strategy_return": result["strategy_equity"].iloc[-1] - 1,
        "benchmark_return": result["benchmark_equity"].iloc[-1] - 1,
    }


def _clean_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # sells/buys 里的 score 等可能为 NaN,直出 JSON 前先转 None
    return [
        {
            key: (None if isinstance(value, float) and pd.isna(value) else value)
            for key, value in row.items()
        }
        for row in records
    ]


class RankRequest(BaseModel):
    rows: list[dict[str, Any]]
    weights: dict[str, float]
    industry_column: str | None = "industry"
    neutralize: bool = True
    top: int = Field(20, ge=1)


class BacktestRequest(BaseModel):
    rows: list[dict[str, Any]]
    fast_window: int = Field(20, ge=1)
    slow_window: int = Field(60, ge=2)
    commission_rate: float = Field(0.00025, ge=0)
    stamp_duty_rate: float = Field(0.0005, ge=0)
    slippage_rate: float = Field(0.001, ge=0)
    price_limit_pct: float | None = Field(10.0, gt=0)


class PortfolioRequest(BaseModel):
    holdings: list[dict[str, Any]]
    prices: list[dict[str, Any]]


class ScreenRequest(BaseModel):
    rows: list[dict[str, Any]]
    min_roe: float | None = None
    max_debt_to_assets: float | None = None
    min_revenue_growth: float | None = None


class AccountInitRequest(BaseModel):
    cash: float = Field(..., ge=0)
    force: bool = False


class AccountFillRequest(BaseModel):
    side: str
    symbol: str
    shares: float = Field(..., gt=0)
    price: float = Field(..., gt=0)
    date: str | None = None
    fee: float | None = Field(None, ge=0)


class PlanRequest(BaseModel):
    prices: list[dict[str, Any]]
    candidates: list[dict[str, Any]] | None = None
    weights: dict[str, float] | None = None
    max_positions: int = Field(5, ge=1)
    stop_loss: float = Field(0.08, gt=0)
    take_profit: float = Field(0.20, gt=0)
    industry_column: str = "industry"
    neutralize: bool = True
    plan_day: str | None = None


class AccountPlanRequest(BaseModel):
    period: str | None = None
    weights: dict[str, float] | None = None
    max_positions: int = Field(5, ge=1)
    stop_loss: float = Field(0.08, gt=0)
    take_profit: float = Field(0.20, gt=0)
    neutralize: bool = True
    quality_sell_pct: float | None = Field(0.5, gt=0, le=1)
    top: int = Field(10, ge=1)
    plan_day: str | None = None


class StrategyEvaluateRequest(BaseModel):
    name: str
    params: dict[str, Any] | None = None
    start: str
    end: str
    cash: float = Field(100000, gt=0)
    max_positions: int = Field(5, ge=1)
    stop_loss: float = Field(0.08, gt=0)
    take_profit: float = Field(0.20, gt=0)
    rebalance_days: int = Field(5, ge=1)
    universe: list[str] | None = None
    benchmark: str | None = None
    dividends: bool = True


class StrategyPicksRequest(BaseModel):
    top: int = Field(10, ge=1, le=100)
    weights: dict[str, float] | None = None
    lookback: int = Field(120, ge=21)
    universe: list[str] | None = None
    strategy: str | None = None
    refresh: bool = False


def create_app() -> FastAPI:
    app = FastAPI(title="FreedomQuant API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/samples/{name}")
    def samples(name: str) -> dict[str, Any]:
        if name not in _SAMPLES:
            raise HTTPException(status_code=404, detail=f"未知示例: {name}")
        path = _DATA_DIR / _SAMPLES[name]
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"示例文件缺失: {path.name}")
        return _table(pd.read_csv(path, dtype={"symbol": str}))

    @app.get("/api/stocks")
    def stocks(
        refresh: bool = False,
        q: str | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
    ) -> dict[str, Any]:
        """股票列表:代码/名称/行业子串查询与分页,附最新现价与总市值。

        total 为过滤后行数,universe 为全库行数;行情仅对本页股票联查(纯读库)。
        """
        with _read_store() as store:
            frame = _provider_call(repository.stock_list, store, refresh=refresh)
            universe = len(frame)
            needle = (q or "").strip().lower()
            if needle:
                mask = pd.Series(False, index=frame.index)
                for column in ("symbol", "name", "industry"):
                    if column in frame.columns:
                        mask |= frame[column].astype(str).str.contains(
                            needle, case=False, regex=False, na=False
                        )
                frame = frame[mask]
            total = len(frame)
            page = frame.iloc[offset : offset + limit]
            if not page.empty:
                quotes = repository.stock_quotes(store, page["symbol"].astype(str).tolist())
                page = page.merge(quotes, on="symbol", how="left")
        return {**_table(page), "total": total,
                "universe": universe, "offset": offset, "limit": limit}

    @app.get("/api/cross-section")
    def cross_section(period: str, refresh: bool = False) -> dict[str, Any]:
        with _read_store() as store:
            frame = _provider_call(repository.cross_section, store, period, refresh=refresh)
        if frame.empty:
            raise HTTPException(status_code=404, detail=f"{period} 没有获取到业绩报表数据")
        return _table(frame)

    @app.get("/api/market-snapshot")
    def market_snapshot(refresh: bool = False) -> dict[str, Any]:
        with _read_store() as store:
            frame = _provider_call(repository.market_snapshot, store, refresh=refresh)
        if frame.empty:
            raise HTTPException(status_code=404, detail="没有获取到行情快照")
        return _table(frame)

    @app.get("/api/history/{symbol}")
    def history(
        symbol: str, start: str, end: str, adjust: str = "hfq", refresh: bool = False
    ) -> dict[str, Any]:
        with _read_store() as store:
            if adjust == "all":
                variants = _provider_call(
                    repository.daily_variants, store, symbol, start, end, refresh=refresh
                )
                payload = {
                    name: _table(frame) for name, frame in variants.items() if not frame.empty
                }
                if not payload:
                    raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到行情数据")
                return {"variants": payload}
            frame = _provider_call(
                repository.daily_history,
                store,
                symbol,
                start,
                end,
                adjust=adjust,
                refresh=refresh,
            )
        if frame.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到行情数据")
        return _table(frame)

    @app.get("/api/financials/{symbol}")
    def financials(
        symbol: str, yearly: bool = False, limit: int = Query(8, ge=1), refresh: bool = False
    ) -> dict[str, Any]:
        with _read_store() as store:
            frame = _provider_call(
                repository.financials, store, symbol, yearly=yearly, limit=limit, refresh=refresh
            )
        if frame.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到财务数据")
        return _table(frame)

    @app.get("/api/fundamentals/{symbol}")
    def fundamentals(
        symbol: str,
        yearly: bool = False,
        limit: int = Query(8, ge=0, description="0 表示全部报告期"),
        refresh: bool = False,
    ) -> dict[str, Any]:
        with _read_store() as store:
            frame = _provider_call(
                repository.financials, store, symbol, yearly=yearly, limit=limit, refresh=refresh
            )
        if frame.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到财务数据")
        return _table(add_revenue_growth(calculate_ratios(frame)))

    @app.get("/api/growth/{symbol}")
    def growth(
        symbol: str,
        limit: int = Query(12, ge=0, description="0 表示全部报告期"),
        refresh: bool = False,
    ) -> dict[str, Any]:
        with _read_store() as store:
            frame = _provider_call(
                repository.financials, store, symbol, yearly=False, limit=limit, refresh=refresh
            )
        if frame.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到财务数据")
        result = add_yoy_qoq(add_ttm(single_quarter(frame)))
        columns = [
            "report_period",
            "report_type",
            "revenue_single",
            "net_profit_single",
            "revenue_ttm",
            "net_profit_ttm",
            "revenue_yoy",
            "net_profit_yoy",
            "revenue_qoq",
            "net_profit_qoq",
        ]
        columns = [column for column in columns if column in result.columns]
        return _table(result[columns])

    @app.get("/api/valuation/{symbol}")
    def valuation(symbol: str, years: float | None = Query(None, gt=0)) -> dict[str, Any]:
        indicators = _provider_call(AkShareProvider().valuation_indicators, symbol)
        if indicators.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到估值数据")
        min_date = None
        if years is not None:
            last = pd.to_datetime(indicators["date"]).max()
            # years 允许小数,DateOffset 只收 int;与 CLI 同源,用日均 Timedelta 折算
            min_date = (last - pd.Timedelta(days=years * 365.25)).strftime("%Y-%m-%d")
        percentiles = valuation_percentiles(indicators, min_date=min_date)
        return {"indicators": _table(indicators), "percentiles": _table(percentiles)}

    @app.get("/api/backtest/{symbol}")
    def backtest_online(
        symbol: str,
        start: str,
        end: str,
        fast: int = Query(20, ge=1),
        slow: int = Query(60, ge=2),
        commission: float = Query(0.00025, ge=0),
        stamp_duty: float = Query(0.0005, ge=0),
        slippage: float = Query(0.001, ge=0),
        price_limit: float = Query(10.0, ge=0),
        refresh: bool = False,
    ) -> dict[str, Any]:
        if fast >= slow:
            raise HTTPException(status_code=400, detail="fast must be smaller than slow")
        with _read_store() as store:
            prices = _provider_call(
                repository.daily_history,
                store,
                symbol,
                start,
                end,
                adjust="hfq",
                refresh=refresh,
            )
        if prices.empty:
            raise HTTPException(status_code=404, detail=f"{symbol} 没有获取到行情数据")
        result = run_moving_average_backtest(
            prices,
            fast_window=fast,
            slow_window=slow,
            commission_rate=commission,
            stamp_duty_rate=stamp_duty,
            slippage_rate=slippage,
            price_limit_pct=price_limit or None,
        )
        return {"table": _table(result), "summary": _backtest_summary(result)}

    @app.post("/api/rank")
    def rank(request: RankRequest) -> dict[str, Any]:
        frame = pd.DataFrame(request.rows)
        try:
            scored = composite_score(
                frame,
                request.weights,
                industry_column=request.industry_column if request.neutralize else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _table(scored.head(request.top))

    # ---- 策略模块:注册表 + 历史回放评估(与 CLI strategy 同源) ----

    @app.get("/api/strategies")
    def strategies() -> dict[str, Any]:
        return {"strategies": list_strategies()}

    @app.post("/api/strategy/picks")
    def strategy_picks(request: StrategyPicksRequest) -> dict[str, Any]:
        """按策略选股:strategy 指定单策略独立刷新;同日同参数命中归档直接返回。"""
        if request.strategy is not None and request.strategy not in PICK_STRATEGIES:
            raise HTTPException(
                status_code=400,
                detail=f"未知选股策略: {request.strategy}(可选: {', '.join(PICK_STRATEGIES)})",
            )
        with _read_store() as store:
            try:
                if request.strategy is not None:
                    single = compute_picks(
                        store,
                        request.strategy,
                        top=request.top,
                        weights=request.weights,
                        lookback=request.lookback,
                        universe=request.universe,
                        refresh=request.refresh,
                    )
                    result = {
                        "day": single["day"],
                        "universe_size": single["universe_size"],
                        "strategies": [single],
                    }
                else:
                    result = current_picks(
                        store,
                        top=request.top,
                        weights=request.weights,
                        lookback=request.lookback,
                        universe=request.universe,
                        refresh=request.refresh,
                    )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        for item in result["strategies"]:
            item["entries"] = _clean_records(item["entries"])
        return result

    @app.get("/api/strategy/picks/history")
    def strategy_picks_history(
        strategy: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = Query(200, ge=1, le=2000),
    ) -> dict[str, Any]:
        """逐日归档的历史选股记录(strategy_picks),供再分析与策略对比。"""
        with _read_store() as store:
            frame = store.picks_history(strategy, start, end, limit)
        return _table(frame)

    @app.post("/api/strategy/evaluate")
    def strategy_evaluate(request: StrategyEvaluateRequest) -> dict[str, Any]:
        try:
            strategy = get_strategy(request.name, request.params)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with _read_store() as store:
            try:
                result = portfolio_replay(
                    store,
                    strategy,
                    start=request.start,
                    end=request.end,
                    cash=request.cash,
                    max_positions=request.max_positions,
                    stop_loss=request.stop_loss,
                    take_profit=request.take_profit,
                    rebalance_days=request.rebalance_days,
                    universe=request.universe,
                    benchmark=request.benchmark,
                    dividends=request.dividends,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        metrics = {
            key: (None if isinstance(value, float) and pd.isna(value) else value)
            for key, value in result["metrics"].items()
        }
        return {
            "strategy": result["strategy"],
            "params": result["params"],
            "universe_size": result["universe_size"],
            "metrics": metrics,
            "nav": _table(result["nav"]),
            "trades": _table(result["trades"]),
            "dividends": _table(result["dividends"]),
        }

    @app.post("/api/backtest")
    def backtest(request: BacktestRequest) -> dict[str, Any]:
        if request.fast_window >= request.slow_window:
            raise HTTPException(status_code=400, detail="fast must be smaller than slow")
        result = run_moving_average_backtest(
            pd.DataFrame(request.rows),
            fast_window=request.fast_window,
            slow_window=request.slow_window,
            commission_rate=request.commission_rate,
            stamp_duty_rate=request.stamp_duty_rate,
            slippage_rate=request.slippage_rate,
            price_limit_pct=request.price_limit_pct,
        )
        return {"table": _table(result), "summary": _backtest_summary(result)}

    @app.post("/api/portfolio")
    def portfolio(request: PortfolioRequest) -> dict[str, Any]:
        holdings = pd.DataFrame(request.holdings)
        prices = pd.DataFrame(request.prices)
        try:
            if "date" in prices.columns:
                latest = prices.sort_values("date").drop_duplicates("symbol", keep="last")
                snapshot = portfolio_snapshot(holdings, latest)
                summary, detail = risk_report(holdings, prices)
                return {
                    "snapshot": _table(snapshot),
                    "summary": summary,
                    "attribution": _table(detail),
                }
            snapshot = portfolio_snapshot(holdings, prices)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"snapshot": _table(snapshot), "summary": None, "attribution": None}

    @app.post("/api/screen")
    def screen(request: ScreenRequest) -> dict[str, Any]:
        if request.min_roe is None and request.max_debt_to_assets is None:
            if request.min_revenue_growth is None:
                raise HTTPException(status_code=400, detail="provide at least one filter")
        frame = pd.DataFrame(request.rows)
        try:
            enriched = add_revenue_growth(calculate_ratios(frame))
            result = screen_stocks(
                enriched,
                min_roe=request.min_roe,
                max_debt_to_assets=request.max_debt_to_assets,
                min_revenue_growth=request.min_revenue_growth,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _table(result)

    # ---- 实盘台账与每日计划(与 CLI account/plan 同源,复用 portfolio 模块) ----

    def _load_ledger() -> Ledger:
        try:
            return Ledger.load(_DEFAULT_STATE)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _account_view(ledger: Ledger) -> dict[str, Any]:
        positions = pd.DataFrame(
            ledger.positions, columns=["symbol", "shares", "cost_price", "buy_fee"]
        )
        if not positions.empty:
            positions["cost_value"] = positions["shares"] * positions["cost_price"]
        return {
            "cash": ledger.cash,
            "positions": _table(positions),
            "transactions": _table(pd.DataFrame(ledger.transactions)),
            "state_path": str(_DEFAULT_STATE),
        }

    @app.get("/api/account")
    def account() -> dict[str, Any]:
        return _account_view(_load_ledger())

    @app.post("/api/account/init")
    def account_init(request: AccountInitRequest) -> dict[str, Any]:
        if _DEFAULT_STATE.exists() and not request.force:
            raise HTTPException(
                status_code=400, detail=f"台账已存在：{_DEFAULT_STATE}，覆盖请加 force"
            )
        ledger = Ledger(cash=request.cash)
        ledger.save(_DEFAULT_STATE)
        return _account_view(ledger)

    @app.post("/api/account/fill")
    def account_fill(request: AccountFillRequest) -> dict[str, Any]:
        ledger = _load_ledger()
        try:
            transaction = ledger.record_fill(
                side=request.side,
                symbol=request.symbol,
                shares=request.shares,
                price=request.price,
                day=request.date,
                fee=request.fee,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ledger.save(_DEFAULT_STATE)
        return {"transaction": transaction, "account": _account_view(ledger)}

    @app.post("/api/plan")
    def plan(request: PlanRequest) -> dict[str, Any]:
        ledger = _load_ledger()
        prices = pd.DataFrame(request.prices)
        if "date" in prices.columns:
            prices = prices.sort_values("date").drop_duplicates("symbol", keep="last")
        candidates = pd.DataFrame(request.candidates) if request.candidates is not None else None
        try:
            result = generate_plan(
                ledger,
                prices,
                candidates,
                weights=request.weights,
                max_positions=request.max_positions,
                stop_loss=request.stop_loss,
                take_profit=request.take_profit,
                industry_column=request.industry_column,
                neutralize=request.neutralize,
                plan_day=request.plan_day,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "plan_day": result["plan_day"],
            "snapshot": _table(result["snapshot"]),
            "sells": _clean_records(result["sells"]),
            "buys": _clean_records(result["buys"]),
            "cash_before": result["cash_before"],
            "cash_after_estimate": result["cash_after_estimate"],
            "slots": result["slots"],
        }

    @app.post("/api/account/plan")
    def account_plan(request: AccountPlanRequest) -> dict[str, Any]:
        """今日计划(真实数据):服务端自动读库内财务横截面+最新报价并打分。

        与 /api/plan 的区别:前端不再传示例数据,候选与价格全部来自本地库;
        报价优先收盘快照,无快照用全市场最新不复权日线兜底;持仓不在报价
        内时按单股最新日线兜底估值;默认启用"评分偏弱"卖出。
        """
        ledger = _load_ledger()
        weights = request.weights or {"roe": 0.6, "revenue_yoy": 0.4}
        with _read_store() as store:
            period = request.period or repository.latest_report_period(store)
            if period is None:
                raise HTTPException(
                    status_code=404, detail="库内暂无财务数据:请先 quant ingest earnings"
                )
            candidates = _provider_call(repository.cross_section, store, period)
            if candidates.empty:
                raise HTTPException(status_code=404, detail=f"{period} 没有获取到业绩报表数据")
            snapshot = _provider_call(repository.plan_quotes, store)
            quote_columns = [
                column
                for column in ["symbol", "close", "pe_dynamic", "pb", "turnover_rate"]
                if column in snapshot.columns
            ]
            quotes = snapshot[quote_columns].drop_duplicates("symbol", keep="last")
            if "close" not in quotes.columns:
                raise HTTPException(
                    status_code=404, detail="库内暂无行情快照:请先 quant ingest snapshot"
                )
            held = [position["symbol"] for position in ledger.positions]
            prices = quotes.loc[quotes["symbol"].isin(held), ["symbol", "close"]]
            missing = [symbol for symbol in held if symbol not in set(prices["symbol"])]
            if missing:
                prices = pd.concat([prices, repository.latest_closes(store, missing)])
        candidates = candidates.merge(quotes, on="symbol", how="left")
        if request.neutralize and "industry" in candidates.columns:
            candidates["industry"] = candidates["industry"].fillna("未分类")
        try:
            result = generate_plan(
                ledger,
                prices,
                candidates,
                weights=weights,
                max_positions=request.max_positions,
                stop_loss=request.stop_loss,
                take_profit=request.take_profit,
                neutralize=request.neutralize,
                plan_day=request.plan_day,
                quality_sell_pct=request.quality_sell_pct,
            )
            scored = composite_score(
                candidates,
                weights,
                industry_column="industry" if request.neutralize else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        display = [
            column
            for column in ["symbol", "name", "industry", "close", *weights, "score", "rank"]
            if column in scored.columns
        ]
        return {
            "plan_day": result["plan_day"],
            "snapshot": _table(result["snapshot"]),
            "sells": _clean_records(result["sells"]),
            "buys": _clean_records(result["buys"]),
            "cash_before": result["cash_before"],
            "cash_after_estimate": result["cash_after_estimate"],
            "slots": result["slots"],
            "period": period,
            "universe": len(candidates),
            "top_candidates": _table(scored.head(request.top)[display]),
        }

    # ---- 数据库链路:db status / issues / ingest(与 CLI 共用 ingest 编排层) ----

    def _open_db() -> Store:
        # 运行时解析库路径,测试可整体重定向到临时库
        path = _db_path()
        if not path.exists():
            raise HTTPException(
                status_code=404,
                detail="数据库不存在:请先点击「建库建表」或 quant db init",
            )
        return Store(path)

    @app.get("/api/db/status")
    def db_status() -> dict[str, Any]:
        with _open_db() as store:
            return store.status()

    @app.get("/api/db/issues")
    def db_issues(
        symbol: str | None = None,
        status: str | None = None,
        limit: int = Query(50, ge=1),
    ) -> dict[str, Any]:
        with _open_db() as store:
            frame = store.issues(symbol=symbol, status=status)
        return _table(frame.head(limit))

    @app.post("/api/db/issues/ignore")
    def db_issues_ignore(
        issue_type: str | None = None,
        symbol: str | None = None,
        symbol_prefix: str | None = None,
        dataset: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """批量忽略匹配的未解决质量问题(至少一个过滤条件);dry_run 只预览。"""
        with _open_db() as store:
            try:
                count = store.ignore_issues(
                    issue_type=issue_type,
                    symbol=symbol,
                    symbol_prefix=symbol_prefix,
                    dataset=dataset,
                    dry_run=dry_run,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ignored": 0 if dry_run else count, "matched": count, "dry_run": dry_run}

    @app.get("/api/db/tables")
    def db_tables() -> list[dict[str, Any]]:
        """全部表及行数(浏览器的表选择列表)。"""
        with _open_db() as store:
            counts = store.status()["row_counts"]
        return [{"table": name, "rows": count} for name, count in counts.items()]

    @app.get("/api/db/table/{name}")
    def db_table(
        name: str,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """分页浏览任意表(最新写入在前);有 symbol 列的表可按代码过滤。"""
        with _open_db() as store:
            if name not in store.table_names():
                raise HTTPException(status_code=404, detail=f"未知数据表: {name}")
            try:
                frame, total = store.read_table(name, limit=limit, offset=offset, symbol=symbol)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"table": _table(frame), "total": total, "limit": limit, "offset": offset}

    @app.post("/api/db/init")
    def db_init() -> dict[str, Any]:
        """建库建表(幂等):创建文件并执行全部迁移,不联网。"""
        existed = _DB_PATH.exists()
        with Store(_DB_PATH) as store:
            status = store.status()
        return {"created": not existed, "status": status}

    @app.post("/api/db/backup")
    def db_backup() -> dict[str, Any]:
        """在线备份(Backup API);产物路径与 CLI 默认一致。"""
        stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
        dest = _DB_PATH.parent.parent / "backtest" / "backups" / f"backup_{stamp}.db"
        with _open_db() as store:
            store.backup(dest)
        return {"path": str(dest), "size_bytes": dest.stat().st_size}

    @app.post("/api/db/manifest")
    def db_manifest(snapshot: bool = False) -> dict[str, Any]:
        """数据版本指纹;snapshot=true 同时保留整库可复现副本。"""
        with _open_db() as store:
            manifest_id = store.make_manifest(snapshot=snapshot)
            return store.manifest(manifest_id)

    @app.post("/api/db/sync-ledger")
    def db_sync_ledger() -> dict[str, Any]:
        """ledger.json → fills 镜像(幂等);台账在「实盘账户」页维护。"""
        if not _DEFAULT_STATE.exists():
            raise HTTPException(status_code=404, detail="台账不存在:请先在「实盘账户」开户")
        try:
            ledger = Ledger.load(_DEFAULT_STATE)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with _open_db() as store:
            return ingest_ops.sync_ledger(store, ledger, _DEFAULT_STATE.stem)

    @app.post("/api/db/verify")
    def db_verify(
        online: bool = False,
        sample: int = Query(10, ge=0, le=50),
        repair: bool = False,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """日线完整性校验并打"完整至某日"标记;在线比对限小样本,全市场走 CLI。"""
        if repair and not online:
            raise HTTPException(status_code=400, detail="repair 需要 online=true")
        if online and sample == 0:
            raise HTTPException(
                status_code=400,
                detail="全市场在线比对耗时数小时,请用 CLI:quant db verify --online --sample 0",
            )
        for label, value in (("start", start), ("end", end)):
            if value is not None and (len(value) != 8 or not value.isdigit()):
                raise HTTPException(status_code=400, detail=f"{label} 需要 YYYYMMDD")
        store = _open_db()
        try:
            return verify_ops.verify_daily(
                store,
                AkShareProvider() if online else None,
                start=start,
                end=end,
                online=online,
                sample=sample,
                repair=repair,
            )
        except ImportError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=f"校验失败：{exc}") from exc
        finally:
            store.close()

    @app.post("/api/ingest/{dataset}")
    def ingest(
        dataset: str, period: str | None = None, symbol: str | None = None
    ) -> dict[str, Any]:
        """轻量入库(stocks/calendar/earnings/snapshot/dividends);全市场批量走 CLI。"""
        if dataset == "daily":
            raise HTTPException(
                status_code=400,
                detail="全市场日线耗时数小时,请用 CLI:quant ingest daily --all",
            )
        if dataset not in ("stocks", "calendar", "earnings", "snapshot", "dividends"):
            raise HTTPException(status_code=404, detail=f"未知数据集: {dataset}")
        if dataset == "earnings" and (period is None or len(period) != 8 or not period.isdigit()):
            raise HTTPException(status_code=400, detail="earnings 需要 period=YYYYMMDD")
        if dataset == "dividends" and (
            symbol is None or len(symbol) != 6 or not symbol.isdigit()
        ):
            raise HTTPException(
                status_code=400,
                detail="dividends 需要 symbol=6 位代码;全市场请用 CLI:quant ingest dividends --all",
            )
        provider = AkShareProvider()
        store = Store(_db_path())
        try:
            if dataset == "stocks":
                summary = ingest_ops.ingest_stocks(store, provider, archive=True)
            elif dataset == "calendar":
                summary = ingest_ops.ingest_calendar(store, provider)
            elif dataset == "earnings":
                summary = ingest_ops.ingest_earnings(store, provider, [period])
            elif dataset == "dividends":
                summary = ingest_ops.ingest_dividends(store, provider, [symbol], pause=0)
            else:
                summary = ingest_ops.ingest_snapshot(store, provider)
        except ImportError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=f"入库失败：{exc}") from exc
        finally:
            store.close()
        return summary

    # ---- 一键更新今日数据:后台采集进程管理(与 quant collect 同源) ----

    @app.post("/api/collect")
    def collect_start(
        once: bool = True,
        interval: int = Query(1800, ge=1),
        workers: int = Query(4, ge=1, le=16),
        pause: float = Query(0.3, ge=0),
        catchup_days: int | None = Query(None, ge=1, le=365),
        verify_sample: int | None = Query(None, ge=0),
        verify_repair: bool = False,
        dividends: bool = False,
    ) -> dict[str, Any]:
        """启动后台采集(默认跑一轮);catchup_days 只补窗口内缺口;
        verify_sample 改跑全量在线校验(0=全市场,verify_repair 同时修复);
        dividends=true 改跑全市场分红送转事件入库(约 1 小时);已在运行 409。
        """
        try:
            pid = collect_service.start(
                _db_path(),
                interval=interval,
                workers=workers,
                pause=pause,
                once=once,
                catchup_days=catchup_days,
                verify_sample=verify_sample,
                verify_repair=verify_repair,
                dividends=dividends,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        result: dict[str, Any] = {"started": True, "pid": pid, "once": once}
        if dividends:
            result["dividends"] = True
        if catchup_days is not None:
            result["catchup_days"] = catchup_days
        if verify_sample is not None:
            result["verify_sample"] = verify_sample
            result["verify_repair"] = verify_repair
        return result

    @app.get("/api/collect/status")
    def collect_status() -> dict[str, Any]:
        """采集进程状态 + 最近日志 + 最新日线任务进度(供前端轮询)。"""
        return collect_service.status(_db_path())

    @app.post("/api/collect/stop")
    def collect_stop() -> dict[str, Any]:
        """SIGTERM 干净停止后台采集,进度保存。"""
        return collect_service.stop(_db_path())

    # ---- 短线链路:scan / replay / track(与 CLI 同源,复用 strategy 模块) ----

    def _signals_log() -> Path:
        # 运行时读取 _DATA_DIR,测试可整体重定向数据目录
        return _DATA_DIR / "processed" / "signals_log.csv"

    @app.get("/api/scan")
    def scan(
        max_candidates: int = Query(15, ge=1, le=60),
        high_window: int = Query(20, ge=5),
        min_vol_ratio: float = Query(2.0, ge=0),
        hold_days: int = Query(5, ge=1),
        atr_mult: float = Query(2.0, ge=0),
        min_change: float = Query(2.0),
        max_change: float = Query(7.0),
        min_turnover: float = Query(3.0, ge=0),
        max_turnover: float = Query(15.0, gt=0),
        min_mv: float = Query(50.0, ge=0, description="市值下限,单位亿"),
        no_alignment: bool = False,
        lookback_days: int = Query(120, ge=45, le=500),
        pause: float = Query(0.3, ge=0, le=5),
        record: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """两段漏斗扫描:快照粗筛 + 候选日线精筛;record 写入信号日志."""
        today = pd.Timestamp.now()
        end = today.strftime("%Y%m%d")
        start = (today - pd.Timedelta(days=lookback_days)).strftime("%Y%m%d")
        with _read_store() as store:
            snapshot = _provider_call(repository.market_snapshot, store, refresh=refresh)
            if snapshot.empty:
                raise HTTPException(status_code=404, detail="行情快照为空,请稍后重试")

            def load_daily(symbol: str) -> pd.DataFrame:
                return repository.daily_history(
                    store, symbol, start, end, pause=pause, refresh=refresh
                )

            report, skipped = scan_candidates(
                snapshot,
                load_daily,
                max_candidates=max_candidates,
                hold_days=hold_days,
                atr_mult=atr_mult,
                coarse={
                    "min_change_pct": min_change,
                    "max_change_pct": max_change,
                    "min_turnover": min_turnover,
                    "max_turnover": max_turnover,
                    "min_total_mv": min_mv * 1e8,
                },
                entry={
                    "high_window": high_window,
                    "min_vol_ratio": min_vol_ratio,
                    "require_alignment": not no_alignment,
                    "max_change_pct": max_change,
                },
            )
        recorded = False
        if record and not report.empty:
            append_signals(_signals_log(), report, today.strftime("%Y-%m-%d"))
            recorded = True
        return {"table": _table(report), "skipped": skipped, "recorded": recorded}

    @app.get("/api/replay/{symbol}")
    def replay(
        symbol: str,
        start: str,
        end: str,
        high_window: int = Query(20, ge=5),
        min_vol_ratio: float = Query(2.0, ge=0),
        hold_days: int = Query(5, ge=1),
        atr_mult: float = Query(2.0, ge=0),
        max_change: float = Query(7.0, ge=0),
        no_alignment: bool = False,
        commission: float = Query(0.00025, ge=0),
        stamp_duty: float = Query(0.0005, ge=0),
        slippage: float = Query(0.001, ge=0),
        price_limit: float = Query(0, ge=0),
        refresh: bool = False,
    ) -> dict[str, Any]:
        """单票回放突破规则:逐日净值 + 买卖回合 + 统计(口径同 quant replay)."""
        with _read_store() as store:
            daily = _provider_call(
                repository.daily_history,
                store,
                symbol,
                start,
                end,
                adjust="hfq",
                refresh=refresh,
            )
        if len(daily) < high_window + 10:
            raise HTTPException(status_code=404, detail=f"{symbol} 区间日线过短({len(daily)} 根)")
        frame = generate_signals(
            daily,
            hold_days=hold_days,
            atr_mult=atr_mult,
            high_window=high_window,
            min_vol_ratio=min_vol_ratio,
            require_alignment=not no_alignment,
            max_change_pct=max_change or None,
        )
        used_limit = price_limit if price_limit > 0 else price_limit_pct(symbol)
        result = simulate(
            frame,
            frame["signal"],
            commission_rate=commission,
            stamp_duty_rate=stamp_duty,
            slippage_rate=slippage,
            price_limit_pct=used_limit,
        )
        trades = extract_trades(result)
        stats: dict[str, Any] = {
            "bars": len(result),
            "signals": int(frame["entry"].sum()),
            "trades": len(trades),
            "price_limit_used": used_limit,
            "win_rate": None,
            "avg_net": None,
            "avg_holding": None,
            "strategy_return": float(result["strategy_equity"].iloc[-1] - 1),
            "benchmark_return": float(result["benchmark_equity"].iloc[-1] - 1),
        }
        if not trades.empty:
            fee_load = 2 * (commission + slippage) + stamp_duty
            net = trades["gross_return"] - fee_load
            stats["win_rate"] = float((net > 0).mean())
            stats["avg_net"] = float(net.mean())
            stats["avg_holding"] = float(trades["holding_days"].mean())
        return {"table": _table(result), "trades": _table(trades), "stats": stats}

    @app.get("/api/track")
    def track(
        hold_days: int = Query(5, ge=1),
        atr_mult: float = Query(2.0, ge=0),
        commission: float = Query(0.00025, ge=0),
        stamp_duty: float = Query(0.0005, ge=0),
        slippage: float = Query(0.001, ge=0),
        max_symbols: int = Query(0, ge=0),
        pause: float = Query(0.3, ge=0, le=5),
        refresh: bool = False,
    ) -> dict[str, Any]:
        """跟踪信号日志:按 scan 同款退出规则统计月度胜率(口径同 quant track)."""
        log_path = _signals_log()
        if not log_path.exists():
            raise HTTPException(status_code=404, detail="信号日志不存在:请先扫描并勾选「记录信号」")
        log = pd.read_csv(log_path, dtype={"symbol": str})
        if log.empty or "scan_date" not in log.columns:
            raise HTTPException(status_code=400, detail="信号日志为空或缺少 scan_date 列")
        first_scan = pd.to_datetime(log["scan_date"], errors="coerce").min()
        if pd.isna(first_scan):
            raise HTTPException(status_code=400, detail="scan_date 列无法解析为日期")
        start = (first_scan - pd.Timedelta(days=40)).strftime("%Y%m%d")
        end = pd.Timestamp.now().strftime("%Y%m%d")
        with _read_store() as store:

            def load_daily(symbol: str) -> pd.DataFrame:
                return repository.daily_history(
                    store, symbol, start, end, pause=pause, refresh=refresh
                )

            results = evaluate_signals(
                log,
                load_daily,
                hold_days=hold_days,
                atr_mult=atr_mult,
                fee_load=2 * (commission + slippage) + stamp_duty,
                max_symbols=max_symbols,
            )
        monthly, overall = summarize(results)
        # 无 completed 样本时 overall 含 NaN,须转 None,否则 JSON 非法
        overall_clean = {
            key: (None if isinstance(value, float) and pd.isna(value) else value)
            for key, value in overall.items()
        }
        return {"results": _table(results), "monthly": _table(monthly), "overall": overall_clean}

    return app


app = create_app()
