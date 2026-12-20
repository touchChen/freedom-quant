"""数据入库编排层:provider 取数 -> 标准化 -> Store 落库.

CLI(`quant ingest`)与 API(`POST /api/ingest/{dataset}`)共用这里的函数,
保证两条入口同一套标准化与质量校验逻辑。每个函数返回摘要 dict
(行数/成功失败计数/job_id),展示交给调用方。

约定:

- 日期统一 YYYY-MM-DD 文本;报告期/公告日来自 provider 的 YYYYMMDD 或日期列;
- 财务比率保持 provider 的小数口径;快照缺 pe_ttm/ps_ttm/dividend_yield
  等字段时留 NULL,绝不造数;
- 单股失败重试一次后跳过并记 data_quality_issues,任务级计数进 ingestion_jobs。
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timedelta

import pandas as pd

from freedomquant.data.store import Store


def _today() -> str:
    return date.today().strftime("%Y-%m-%d")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalize_dates(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce").dt.strftime("%Y-%m-%d")


def quarter_periods(years: range | list[int]) -> list[str]:
    """把年份区间展开成逐季报告期 YYYYMMDD(升序)。"""
    return [f"{year}{suffix}" for year in years for suffix in ("0331", "0630", "0930", "1231")]


def ingest_stocks(store: Store, provider, *, archive: bool = False, day: str | None = None) -> dict:
    """股票列表入库:身份表 + 当日属性;--archive 同时归档当日股票池。"""
    day = day or _today()
    frame = provider.stock_list()
    if frame.empty:
        raise ValueError("股票列表为空,数据源可能限流,稍后重试")
    job_id = store.start_job("stocks", start_date=day, end_date=day, total_count=len(frame))
    created = store.ensure_symbols(dict(zip(frame["symbol"], frame["name"], strict=True)))
    info = pd.DataFrame(
        {
            "symbol": frame["symbol"],
            "effective_date": day,
            "name": frame["name"],
            "is_st": frame["name"].str.upper().str.contains("ST").astype(int),
            "is_listed": 1,
            "source": "akshare",
        }
    )
    store.upsert("symbol_daily_info", info)
    archived = 0
    if archive:
        history = pd.DataFrame({"date": day, "symbol": frame["symbol"], "name": frame["name"]})
        archived = store.upsert("symbols_history", history)
    store.finish_job(job_id, "done", success_count=len(frame))
    return {"total": len(frame), "new_symbols": created, "archived": archived, "job_id": job_id}


def ingest_calendar(store: Store, provider) -> dict:
    """交易日历入库(T+1 与缺口检查的基准)。"""
    frame = provider.trading_calendar()
    if frame.empty:
        raise ValueError("交易日历为空,数据源可能限流,稍后重试")
    count = store.upsert("trading_calendar", frame)
    return {"total": count, "start": frame["date"].min(), "end": frame["date"].max()}


def ingest_earnings(store: Store, provider, periods: list[str]) -> dict:
    """按报告期整批入库财务横截面(一次请求全市场,版本化追加)。

    东财业绩报表混有新三板/B 股,按 A 股范围过滤:主板/创业板/科创板
    代码模式(60/00/30/68,含已退市个股)保留;北交所等其余代码仅保留
    出现在股票池归档中的(归档来自交易所官方 A 股列表)。
    """
    archived = set(store.archived_symbols())
    job_id = store.start_job(
        "earnings", start_date=periods[0], end_date=periods[-1], total_count=len(periods)
    )
    inserted = 0
    empty_periods: list[str] = []
    failed: list[str] = []
    for period in periods:
        try:
            frame = provider.earnings_cross_section(period)
        except (RuntimeError, ValueError) as exc:
            failed.append(period)
            store.log_issue(
                {
                    "dataset": "financial_reports",
                    "trade_date": period,
                    "issue_type": "fetch_failed",
                    "severity": "error",
                    "description": str(exc),
                }
            )
            continue
        if frame.empty:
            empty_periods.append(period)
            continue
        frame = frame[
            frame["symbol"].str[:2].isin(("60", "00", "30", "68")) | frame["symbol"].isin(archived)
        ].reset_index(drop=True)
        if frame.empty:
            empty_periods.append(period)
            continue
        store.ensure_symbols(dict(zip(frame["symbol"], frame["name"], strict=True)))
        reports = pd.DataFrame(
            {
                "symbol": frame["symbol"],
                "report_period": f"{period[:4]}-{period[4:6]}-{period[6:]}",
                "announcement_date": _normalize_dates(frame["announcement_date"]),
                "available_at": _now(),
                "source": "akshare",
                "fetched_at": _now(),
            }
        )
        for column in (
            "eps",
            "revenue",
            "net_profit",
            "bps",
            "cashflow_ps",
            "roe",
            "gross_margin",
            "revenue_yoy",
            "revenue_qoq",
            "net_profit_yoy",
            "net_profit_qoq",
        ):
            if column in frame.columns:
                reports[column] = frame[column]
        # 行业归属随时间变化,写进当日属性表(历史行业中性化的依据)
        if "industry" in frame.columns:
            info = pd.DataFrame(
                {
                    "symbol": frame["symbol"],
                    "effective_date": _today(),
                    "industry_name": frame["industry"],
                    "source": "akshare",
                }
            )
            store.upsert("symbol_daily_info", info)
        inserted += store.append_reports(reports)
    status = "done" if not failed else ("partial" if inserted or empty_periods else "failed")
    store.finish_job(
        job_id, status, success_count=len(periods) - len(failed), failed_count=len(failed)
    )
    return {
        "periods": len(periods),
        "inserted": inserted,
        "empty_periods": empty_periods,
        "failed_periods": failed,
        "job_id": job_id,
    }


def ingest_snapshot(store: Store, provider, *, day: str | None = None) -> dict:
    """当日收盘快照入库(估值/换手率等日线之外的横截面字段)。"""
    day = day or _today()
    frame = provider.market_snapshot()
    if frame.empty:
        raise ValueError("行情快照为空,数据源可能限流,稍后重试")
    job_id = store.start_job("snapshot", start_date=day, end_date=day, total_count=len(frame))
    store.ensure_symbols(dict(zip(frame["symbol"], frame["name"], strict=True)))
    snapshot = frame.copy()
    snapshot["date"] = day
    snapshot["snapshot_type"] = "close"
    snapshot["snapshot_time"] = _now()
    snapshot["source"] = "akshare"
    snapshot["fetched_at"] = _now()
    # 停牌/无成交标的最新价为 NaN:close 留 NULL,trade_status 由日线层判断
    count = store.upsert("snapshots", snapshot)
    store.finish_job(job_id, "done", success_count=count)
    return {"total": count, "date": day, "job_id": job_id}


def ingest_dividends(
    store: Store,
    provider,
    symbols: list[str],
    *,
    pause: float = 0.3,
    sleep=time.sleep,
) -> dict:
    """逐股分红送转事件入库:全史一次拉取,(symbol, source_event_id) 幂等。

    单股失败重试一次后跳过并记 issue;重跑 --all 时未变化的事件直接跳过,
    方案推进(预案→实施)原地更新 event_version+1,不会重复计分红。
    """
    job_id = store.start_job("dividends", total_count=len(symbols))
    store.ensure_symbols({symbol: None for symbol in symbols})
    rows_written = 0
    succeeded: list[str] = []
    failed: list[str] = []
    interrupted = False
    try:
        for index, symbol in enumerate(symbols):
            if index and pause:
                sleep(pause)
            try:
                frame = _fetch_dividends(provider, symbol)
                if not frame.empty:
                    frame["fetched_at"] = _now()
                    rows_written += store.append_dividends(frame)
                succeeded.append(symbol)
                store.resolve_issues("dividends", symbol, "fetch_failed")
            except (RuntimeError, ValueError, TypeError, KeyError) as exc:
                failed.append(symbol)
                store.log_issue(
                    {
                        "dataset": "dividends",
                        "symbol": symbol,
                        "issue_type": "fetch_failed",
                        "severity": "error",
                        "description": str(exc),
                    }
                )
            store.update_job_progress(job_id, len(succeeded), len(failed))
    except KeyboardInterrupt:
        interrupted = True
    if interrupted:
        status = "partial"
    else:
        status = "done" if not failed else ("partial" if succeeded else "failed")
    store.finish_job(
        job_id,
        status,
        success_count=len(succeeded),
        failed_count=len(failed),
        error_message="用户中断(Ctrl-C),重跑自动续传" if interrupted else None,
    )
    return {
        "symbols": len(symbols),
        "rows": rows_written,
        "succeeded": succeeded,
        "failed": failed,
        "job_id": job_id,
        "interrupted": interrupted,
    }


def _fetch_dividends(provider, symbol: str) -> pd.DataFrame:
    """单股分红取数,失败重试一次(限流常见,二次仍败才记失败)。"""
    try:
        return provider.dividend_events(symbol)
    except RuntimeError:
        return provider.dividend_events(symbol)


def ingest_daily(
    store: Store,
    provider,
    symbols: list[str],
    *,
    start: str | None = None,
    end: str | None = None,
    adjust: str = "both",
    pause: float = 0.3,
    recheck_days: int = 5,
    sleep=time.sleep,
) -> dict:
    """日线增量入库:latest_date 定追加起点,并重校验最近几个交易日。

    adjust: 'raw' / 'hfq' / 'both'(默认双口径:raw 供交易/股息率,hfq 供收益)。
    断点按"每股 × 每口径"分别计算:某口径缺失时用另一口径的最早日期
    推断上市起点补齐,不会因另一口径已完整而永远漏掉。
    单股失败重试一次后跳过并记 issue;成功则自动解决该股历史 fetch_failed;
    逐股刷新任务进度;Ctrl-C 中断会把任务标记 partial,重跑自动续传。
    """
    if adjust not in ("raw", "hfq", "both"):
        raise ValueError("adjust 只支持 raw / hfq / both")
    adjusts = ["", "hfq"] if adjust == "both" else ["" if adjust == "raw" else "hfq"]
    end = end or date.today().strftime("%Y%m%d")
    end_iso = f"{end[:4]}-{end[4:6]}-{end[6:]}"
    job_id = store.start_job("daily", start_date=start, end_date=end, total_count=len(symbols))
    store.ensure_symbols({symbol: None for symbol in symbols})
    rows_written = 0
    succeeded: list[str] = []
    failed: list[str] = []
    interrupted = False
    try:
        for index, symbol in enumerate(symbols):
            if index and pause:
                sleep(pause)
            if start is None and store.latest_date("daily_prices", symbol) is None:
                failed.append(symbol)
                store.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": symbol,
                        "issue_type": "missing_start",
                        "severity": "error",
                        "description": "库内无历史且未指定 --start,无法确定拉取起点",
                    }
                )
                store.update_job_progress(job_id, len(succeeded), len(failed))
                continue
            try:
                written = 0
                for adjust_value in adjusts:
                    fetch_start = daily_fetch_start(
                        store, symbol, adjust_value, start, recheck_days
                    )
                    frame = _fetch_daily(provider, symbol, fetch_start, end, adjust_value)
                    if frame.empty:
                        continue
                    written += write_daily(store, symbol, frame, adjust_value)
                rows_written += written
                succeeded.append(symbol)
                store.resolve_issues("daily_prices", symbol, "fetch_failed")
            except (RuntimeError, ValueError) as exc:
                failed.append(symbol)
                store.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": symbol,
                        "issue_type": "fetch_failed",
                        "severity": "error",
                        "description": str(exc),
                    }
                )
            store.update_job_progress(job_id, len(succeeded), len(failed))
    except KeyboardInterrupt:
        interrupted = True
    if interrupted:
        status = "partial"
    else:
        status = "done" if not failed else ("partial" if succeeded else "failed")
    store.finish_job(
        job_id,
        status,
        success_count=len(succeeded),
        failed_count=len(failed),
        error_message="用户中断(Ctrl-C),重跑自动续传" if interrupted else None,
    )
    return {
        "symbols": len(symbols),
        "rows": rows_written,
        "succeeded": succeeded,
        "failed": failed,
        "end": end_iso,
        "job_id": job_id,
        "interrupted": interrupted,
    }


def _fetch_daily(provider, symbol: str, start: str, end: str, adjust: str) -> pd.DataFrame:
    """单股单口径取数,失败重试一次(限流常见,二次仍败才记失败)。"""
    try:
        return provider.daily_history(symbol, start, end, adjust=adjust)
    except RuntimeError:
        return provider.daily_history(symbol, start, end, adjust=adjust)


def daily_fetch_start(
    store: Store, symbol: str, adjust_value: str, start: str | None, recheck_days: int
) -> str | None:
    """按"股 × 口径"计算增量拉取起点(YYYYMMDD);无任何历史且无 --start 返回 None。

    有历史:重校验最近 recheck_days 个交易日(往前多取自然日覆盖周末/长假);
    该口径缺失:用 --start,否则以另一口径最早日期推断上市起点补齐。
    """
    latest = store.latest_date("daily_prices", symbol, adjust=adjust_value)
    if latest is not None:
        recheck_from = (
            datetime.strptime(latest, "%Y-%m-%d") - timedelta(days=recheck_days * 2 + 2)
        ).strftime("%Y%m%d")
        return max(start or recheck_from, recheck_from)
    hint = start or store.earliest_date("daily_prices", symbol)
    return hint.replace("-", "") if hint else None


def daily_prices_frame(symbol: str, frame: pd.DataFrame, adjust_value: str) -> pd.DataFrame:
    """provider 日线 -> daily_prices 表行(统一日期/口径/来源/抓取时间)。

    剔除违反表约束的坏行(close<=0、负成交量/额、缺日期/收盘),
    避免个别脏数据触发 CHECK 约束把整个任务打断;剔除由调用方留痕。
    """
    prices = pd.DataFrame(
        {
            "symbol": symbol,
            "date": _normalize_dates(frame["date"]),
            "adjust": adjust_value,
            "source": "akshare",
            "fetched_at": _now(),
        }
    )
    for column in ("open", "high", "low", "close", "volume", "amount", "change_pct"):
        if column in frame.columns:
            prices[column] = frame[column].values
    prices = prices.dropna(subset=["date", "close"])
    valid = prices["close"] > 0
    for column in ("volume", "amount"):
        if column in prices.columns:
            valid &= prices[column].isna() | (prices[column] >= 0)
    return prices[valid]


def write_daily(store: Store, symbol: str, frame: pd.DataFrame, adjust_value: str) -> int:
    """标准化并写入单股单口径日线;剔除坏行时记 invalid_rows 留痕(不静默)。"""
    prices = daily_prices_frame(symbol, frame, adjust_value)
    dropped = len(frame) - len(prices)
    if dropped:
        store.log_issue(
            {
                "dataset": "daily_prices",
                "symbol": symbol,
                "issue_type": "invalid_rows",
                "severity": "warning",
                "description": f"剔除 {dropped} 行非法日线(close<=0/负量额/缺日期或收盘)",
            }
        )
    if prices.empty:
        return 0
    return store.upsert("daily_prices", prices)


def sync_ledger(store: Store, ledger, account_name: str) -> dict:
    """ledger.json -> fills 镜像重建(幂等):JSON 仍是第一版真源。

    external_fill_id 由账户名 + 流水内容哈希生成,重复 sync 不产生重复行;
    资金按整数分入库,账户现金以 JSON 为准更新。
    """
    account_id = store.ensure_account(account_name, kind="live")
    store.ensure_symbols({position["symbol"]: None for position in ledger.positions})
    store.ensure_symbols({transaction["symbol"]: None for transaction in ledger.transactions})
    synced = 0
    skipped = 0
    for transaction in ledger.transactions:
        payload = json.dumps(transaction, sort_keys=True, ensure_ascii=False)
        external_id = hashlib.sha256(f"{account_name}|{payload}".encode()).hexdigest()[:32]
        fill = {
            "external_fill_id": external_id,
            "account_id": account_id,
            "symbol": transaction["symbol"],
            "side": transaction["side"],
            "shares": int(transaction["shares"]),
            "price": float(transaction["price"]),
            "fee_fen": round(float(transaction.get("fee", 0.0)) * 100),
            "cash_after_fen": round(float(transaction["cash_after"]) * 100),
            "filled_at": transaction["date"],
            "source": "ledger_sync",
        }
        if "buy_fee_allocated" in transaction:
            fill["buy_fee_allocated_fen"] = round(float(transaction["buy_fee_allocated"]) * 100)
        if "realized_pnl" in transaction:
            fill["realized_pnl_fen"] = round(float(transaction["realized_pnl"]) * 100)
        if not store.fill_exists(external_id):
            store.record_fill(fill)
            synced += 1
        else:
            skipped += 1
    store.set_account_cash(account_id, round(float(ledger.cash) * 100))
    return {
        "account_id": account_id,
        "synced": synced,
        "skipped": skipped,
        "cash_fen": round(float(ledger.cash) * 100),
    }
