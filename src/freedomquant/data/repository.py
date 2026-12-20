"""DB 优先读服务:CLI / Web 的数据读取统一走这里.

契约(与 ingest/collect 的"写路径"互补):

- 默认只读本地 SQLite,不触网;
- 库内无数据(或调用方显式 refresh)时才走 provider 抓取,
  抓取结果立即标准化落库,再从库中读出返回——读到的永远是库里的数据;
- 返回帧形状与 provider 对应方法一致(列序/小数口径),下游分析模块无感;
- 估值分位(valuation_indicators)依赖长周期 PE/PB 历史,本地库无法回补,
  仍为在线专用接口,不在本层范围内。
"""

from __future__ import annotations

import os
import time
from datetime import date
from pathlib import Path

import pandas as pd

from freedomquant.data import ingest as ingest_ops
from freedomquant.data.store import Store

_DAILY_READ_COLUMNS = ["date", "open", "close", "high", "low", "volume", "amount", "change_pct"]
_FINANCIAL_READ_COLUMNS = [
    "symbol",
    "report_period",
    "report_type",
    "revenue",
    "net_profit",
    "total_assets",
    "total_equity",
    "total_liabilities",
]
_SNAPSHOT_READ_COLUMNS = [
    "symbol",
    "name",
    "close",
    "change_pct",
    "volume",
    "amount",
    "turnover_rate",
    "pe_dynamic",
    "pb",
    "total_mv",
    "float_mv",
]
_EARNINGS_READ_COLUMNS = [
    "symbol",
    "name",
    "industry",
    "eps",
    "revenue",
    "revenue_yoy",
    "revenue_qoq",
    "net_profit",
    "net_profit_yoy",
    "net_profit_qoq",
    "bps",
    "roe",
    "cashflow_ps",
    "gross_margin",
    "announcement_date",
]


def default_db_path() -> Path:
    """默认库路径;FREEDOMQUANT_DB 环境变量可整体重定向(测试/多库)。"""
    return Path(os.environ.get("FREEDOMQUANT_DB") or "data/processed/freedomquant.db")


def _provider(provider):
    if provider is None:
        from freedomquant.data.akshare_provider import AkShareProvider

        return AkShareProvider()
    return provider


def _iso(day: str) -> str:
    return f"{day[:4]}-{day[4:6]}-{day[6:]}" if len(day) == 8 and day.isdigit() else day


def _lean(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """按规范列序取列,丢弃全 NaN 列,模拟 provider 的输出形状。"""
    present = [
        column for column in columns if column in frame.columns and frame[column].notna().any()
    ]
    return frame[present].reset_index(drop=True)


def _fetch_and_store_daily(store: Store, provider, symbol: str, start: str, end: str) -> None:
    """按请求区间抓双口径日线并落库(失败重试一次,与 ingest 同契约)。"""
    store.ensure_symbols({symbol: None})
    for adjust_value in ("", "hfq"):
        try:
            frame = provider.daily_history(symbol, start, end, adjust=adjust_value)
        except RuntimeError:
            frame = provider.daily_history(symbol, start, end, adjust=adjust_value)
        if not frame.empty:
            ingest_ops.write_daily(store, symbol, frame, adjust_value)


def daily_history(
    store: Store,
    symbol: str,
    start: str,
    end: str,
    *,
    adjust: str = "hfq",
    refresh: bool = False,
    pause: float = 0.0,
    provider=None,
) -> pd.DataFrame:
    """日线 DB 优先读取;miss/refresh 时抓取区间双口径落库后重读。

    adjust: 'hfq'(默认,收益/技术指标口径)或 'raw'(真实交易价)。
    库内已有区间数据时直接返回,增量更新交给 ingest/collect 或 refresh。
    """
    start_iso, end_iso = _iso(start), _iso(end)
    if not refresh:
        rows = store.prices([symbol], start_iso, end_iso, adjust=adjust)
        if not rows.empty:
            return _lean(rows, _DAILY_READ_COLUMNS)
    if pause:
        time.sleep(pause)
    _fetch_and_store_daily(store, _provider(provider), symbol, start, end)
    rows = store.prices([symbol], start_iso, end_iso, adjust=adjust)
    return _lean(rows, _DAILY_READ_COLUMNS)


def daily_variants(
    store: Store,
    symbol: str,
    start: str,
    end: str,
    *,
    refresh: bool = False,
    pause: float = 0.0,
    provider=None,
) -> dict[str, pd.DataFrame]:
    """双口径日线:hfq 走标准读路径(miss/refresh 抓取时双口径落库),raw 只读库不另触网。"""
    hfq = daily_history(
        store, symbol, start, end, adjust="hfq", refresh=refresh, pause=pause, provider=provider
    )
    raw = _lean(store.prices([symbol], _iso(start), _iso(end), adjust="raw"), _DAILY_READ_COLUMNS)
    return {"hfq": hfq, "raw": raw}


def _read_financials(store: Store, symbol: str, yearly: bool, limit: int) -> pd.DataFrame:
    rows = store._query(
        "SELECT * FROM financial_reports WHERE symbol = ? AND total_assets IS NOT NULL"
        " ORDER BY report_period DESC, announcement_date DESC, revision_no DESC",
        (symbol,),
    )
    if rows.empty:
        return pd.DataFrame(columns=_FINANCIAL_READ_COLUMNS)
    rows = rows.drop_duplicates("report_period", keep="first")
    if yearly:
        rows = rows[rows["report_type"] == "年报"]
    return _lean(rows if limit <= 0 else rows.head(limit), _FINANCIAL_READ_COLUMNS)


def financials(
    store: Store,
    symbol: str,
    *,
    yearly: bool = False,
    limit: int = 8,
    refresh: bool = False,
    provider=None,
) -> pd.DataFrame:
    """单股财务报表 DB 优先读取(fundamentals/screen/growth 的数据底座)。

    miss/refresh 时抓 provider.financials 并版本化落库:公告日保守取
    抓取日(该数据自抓取日起才为本地系统所知,PIT 不前视)。
    """
    if not refresh:
        frame = _read_financials(store, symbol, yearly, limit)
        if not frame.empty:
            return frame
    fetched = _provider(provider).financials(symbol, yearly=yearly, limit=limit)
    if not fetched.empty:
        store.ensure_symbols({symbol: None})
        reports = fetched.copy()
        reports["announcement_date"] = date.today().strftime("%Y-%m-%d")
        reports["basis"] = "cumulative"
        reports["source"] = "financials"
        store.append_reports(reports)
    return _read_financials(store, symbol, yearly, limit)


def _read_stock_list(store: Store) -> pd.DataFrame:
    day = date.today().strftime("%Y-%m-%d")
    symbols = store.universe_asof(day)
    if not symbols:
        return pd.DataFrame(columns=["symbol", "name", "industry"])
    info = store.info_asof(day)
    names = dict(zip(info["symbol"], info["name"], strict=True)) if not info.empty else {}
    industries_frame = store.industry_asof(day)
    industries = (
        dict(zip(industries_frame["symbol"], industries_frame["industry_name"], strict=True))
        if not industries_frame.empty
        else {}
    )
    return pd.DataFrame(
        {
            "symbol": symbols,
            "name": [names.get(symbol) for symbol in symbols],
            "industry": [industries.get(symbol) for symbol in symbols],
        }
    )


def stock_list(store: Store, *, refresh: bool = False, provider=None) -> pd.DataFrame:
    """全市场股票列表 DB 优先读取;miss/refresh 时入库并归档当日股票池。"""
    if not refresh:
        frame = _read_stock_list(store)
        if not frame.empty:
            return frame
    ingest_ops.ingest_stocks(store, _provider(provider), archive=True)
    return _read_stock_list(store)


def _read_snapshot(store: Store) -> pd.DataFrame:
    day = store.latest_date("snapshots")
    if day is None:
        return pd.DataFrame(columns=_SNAPSHOT_READ_COLUMNS)
    return _lean(store.snapshot(day), _SNAPSHOT_READ_COLUMNS)


def market_snapshot(store: Store, *, refresh: bool = False, provider=None) -> pd.DataFrame:
    """最近收盘快照 DB 优先读取;miss/refresh 时抓当日快照落库后重读。"""
    if not refresh:
        frame = _read_snapshot(store)
        if not frame.empty:
            return frame
    ingest_ops.ingest_snapshot(store, _provider(provider))
    return _read_snapshot(store)


def _read_cross_section(store: Store, period: str) -> pd.DataFrame:
    rows = store._query(
        "SELECT * FROM financial_reports WHERE report_period = ?"
        " ORDER BY symbol, announcement_date DESC, revision_no DESC",
        (_iso(period),),
    )
    if rows.empty:
        return pd.DataFrame(columns=_EARNINGS_READ_COLUMNS)
    rows = rows.drop_duplicates("symbol", keep="first")
    today = date.today().strftime("%Y-%m-%d")
    info = store.info_asof(today)
    if not info.empty:
        names = dict(zip(info["symbol"], info["name"], strict=True))
        rows["name"] = rows["symbol"].map(names)
    industries_frame = store.industry_asof(today)
    if not industries_frame.empty:
        industries = dict(
            zip(industries_frame["symbol"], industries_frame["industry_name"], strict=True)
        )
        rows["industry"] = rows["symbol"].map(industries)
    return _lean(rows, _EARNINGS_READ_COLUMNS)


def cross_section(
    store: Store, period: str, *, refresh: bool = False, provider=None
) -> pd.DataFrame:
    """按报告期的财务横截面 DB 优先读取;miss/refresh 时整批入库后重读。"""
    if not refresh:
        frame = _read_cross_section(store, period)
        if not frame.empty:
            return frame
    ingest_ops.ingest_earnings(store, _provider(provider), [period])
    return _read_cross_section(store, period)


def latest_report_period(store: Store) -> str | None:
    """库内最新财报报告期(YYYY-MM-DD);无财报数据时返回 None(纯读库,不触网)。"""
    row = store._query("SELECT MAX(report_period) AS period FROM financial_reports")
    value = row["period"].iloc[0] if not row.empty else None
    return value if isinstance(value, str) else None


def latest_closes(store: Store, symbols: list[str]) -> pd.DataFrame:
    """给定股票的最新不复权收盘价(持仓不在快照内时的估值兜底,纯读库)。"""
    if not symbols:
        return pd.DataFrame(columns=["symbol", "close"])
    placeholders = ", ".join("?" for _ in symbols)
    return store._query(
        "SELECT symbol, close FROM daily_prices WHERE adjust = '' AND symbol IN"
        f" ({placeholders}) AND date = (SELECT MAX(date) FROM daily_prices AS latest"
        " WHERE latest.symbol = daily_prices.symbol AND latest.adjust = '')",
        tuple(symbols),
    )


def latest_market_closes(store: Store) -> pd.DataFrame:
    """全市场最新不复权收盘价(取库内最新交易日,单 SQL;无快照时的报价兜底)。"""
    day = store.latest_date("daily_prices", adjust="")
    if day is None:
        return pd.DataFrame(columns=["symbol", "close"])
    return store._query(
        "SELECT symbol, close FROM daily_prices WHERE adjust = '' AND date = ?", (day,)
    )


QUOTE_COLUMNS = ["symbol", "close", "total_mv", "quote_date"]


def stock_quotes(store: Store, symbols: list[str]) -> pd.DataFrame:
    """给定股票的最新现价与总市值(元),纯读库。

    优先最近收盘快照(带 total_mv);快照缺的票回退到各自最新不复权日线收盘,
    此时 total_mv 为空(日线不含股本/市值字段)。
    """
    if not symbols:
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    parts = []
    day = store.latest_date("snapshots")
    if day is not None:
        snap = store.snapshot(day)
        snap = snap[snap["symbol"].isin(symbols)] if not snap.empty else snap
        if not snap.empty:
            parts.append(
                pd.DataFrame(
                    {
                        "symbol": snap["symbol"].tolist(),
                        "close": snap["close"].tolist(),
                        "total_mv": snap["total_mv"].tolist(),
                        "quote_date": [day] * len(snap),
                    }
                )
            )
    got = set(parts[0]["symbol"]) if parts else set()
    missing = [symbol for symbol in symbols if symbol not in got]
    if missing:
        placeholders = ", ".join("?" for _ in missing)
        closes = store._query(
            "SELECT symbol, close, date AS quote_date FROM daily_prices"
            f" WHERE adjust = '' AND symbol IN ({placeholders}) AND date ="
            " (SELECT MAX(date) FROM daily_prices AS latest"
            " WHERE latest.symbol = daily_prices.symbol AND latest.adjust = '')",
            tuple(missing),
        )
        if not closes.empty:
            closes = closes.assign(total_mv=None)[QUOTE_COLUMNS]
            parts.append(closes)
    if not parts:
        return pd.DataFrame(columns=QUOTE_COLUMNS)
    return pd.concat(parts, ignore_index=True)


def plan_quotes(store: Store, *, refresh: bool = False, provider=None) -> pd.DataFrame:
    """今日计划报价横截面:优先最近收盘快照;库内无快照时用最新日线兜底。

    兜底只有 symbol/close(无 PE/PB 等估值列);两者皆空才走 provider 抓快照。
    """
    if not refresh:
        frame = _read_snapshot(store)
        if not frame.empty:
            return frame
        closes = latest_market_closes(store)
        if not closes.empty:
            return closes
    ingest_ops.ingest_snapshot(store, _provider(provider))
    return _read_snapshot(store)
