"""多线程后台采集器:并行取数 + 数据源轮询 + 全局限速 + 断点续传.

与 ``ingest_daily`` 的顺序路径互补:本模块面向全市场常驻采集,
worker 线程只做网络请求,所有 Store 读写仍在主线程完成
(Store 底层是单条 SQLite 连接,不可跨线程共享)。

三层防限流设计:

- 全局限速:RateLimiter 保证任意两次请求间隔 >= interval 秒,
  多线程共享同一个令牌节奏,不会因并行放大请求频率;
- 源轮询:逐任务轮换 em→tx→sina 的起始源,把压力摊到三家,
  单源失败仍走 provider 内部的回退链;
- 熔断协同:东财 push2 限流冷却由 provider 层维护,冷却期内
  自动跳过东财,不会反复撞墙。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

import pandas as pd

from freedomquant.data.ingest import daily_fetch_start, write_daily
from freedomquant.data.store import Store

_SOURCE_BASE = ("em", "tx", "sina")


class RateLimiter:
    """线程安全的全局限速器:相邻两次 acquire 至少间隔 min_interval 秒。

    锁内只预约时间片,睡眠在锁外进行:多个 worker 可以各自
    "排队等自己的时刻",互不阻塞预约,整体请求节奏仍然恒定。
    """

    def __init__(self, min_interval: float, *, sleep=time.sleep, monotonic=time.monotonic):
        self._min_interval = max(0.0, float(min_interval))
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._next_at = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = self._monotonic()
            slot = max(now, self._next_at)
            self._next_at = slot + self._min_interval
            wait = slot - now
        if wait > 0:
            self._sleep(wait)


def _rotated_sources(index: int) -> tuple[str, ...]:
    """按任务序号轮换起始数据源:0→em tx sina,1→tx sina em,2→sina em tx。"""
    offset = index % len(_SOURCE_BASE)
    return _SOURCE_BASE[offset:] + _SOURCE_BASE[:offset]


def collect_daily(
    store: Store,
    provider,
    symbols: list[str],
    *,
    workers: int = 4,
    interval: float = 0.3,
    start: str | None = None,
    end: str | None = None,
    adjust: str = "both",
    recheck_days: int = 5,
    rotate: bool = True,
    sleep=time.sleep,
) -> dict:
    """并行日线增量入库,摘要结构与 ingest_daily 完全一致。

    - 断点/重校验/缺失口径补齐规则与顺序版相同(daily_fetch_start);
    - worker 只取数,主线程统一写库,单股全部口径就绪后一次性 upsert;
    - 单任务失败重试一次(重试同样过限速器),仍败记 fetch_failed;
    - Ctrl-C / SIGTERM:取消未开始的任务,任务标记 partial,重跑续传。
    """
    if adjust not in ("raw", "hfq", "both"):
        raise ValueError("adjust 只支持 raw / hfq / both")
    if workers < 1:
        raise ValueError("workers 至少为 1")
    adjusts = ["", "hfq"] if adjust == "both" else ["" if adjust == "raw" else "hfq"]
    end = end or date.today().strftime("%Y%m%d")
    end_iso = f"{end[:4]}-{end[4:6]}-{end[6:]}"
    job_id = store.start_job("daily", start_date=start, end_date=end, total_count=len(symbols))
    store.ensure_symbols({symbol: None for symbol in symbols})
    rows_written = 0
    succeeded: list[str] = []
    failed: list[str] = []
    interrupted = False

    tasks: list[tuple[str, str, str]] = []
    for symbol in symbols:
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
        for adjust_value in adjusts:
            fetch_start = daily_fetch_start(store, symbol, adjust_value, start, recheck_days)
            tasks.append((symbol, adjust_value, fetch_start))

    limiter = RateLimiter(interval, sleep=sleep)

    def _fetch(task_index: int, symbol: str, adjust_value: str, fetch_start: str):
        """worker 主体:只碰网络,不碰 Store;异常原样带回主线程处理。"""
        sources = _rotated_sources(task_index) if rotate else None
        try:
            limiter.acquire()
            try:
                frame = provider.daily_history(
                    symbol, fetch_start, end, adjust=adjust_value, sources=sources
                )
            except RuntimeError:
                limiter.acquire()
                frame = provider.daily_history(
                    symbol, fetch_start, end, adjust=adjust_value, sources=sources
                )
            return symbol, adjust_value, frame, None
        except BaseException as exc:  # KeyboardInterrupt 在 worker 里不会自动传播
            return symbol, adjust_value, None, exc

    pending = {symbol: len(adjusts) for symbol, _, _ in tasks}
    frames: dict[str, dict[str, pd.DataFrame]] = {}
    errors: dict[str, BaseException] = {}
    executor = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [
            executor.submit(_fetch, index, symbol, adjust_value, fetch_start)
            for index, (symbol, adjust_value, fetch_start) in enumerate(tasks)
        ]
        try:
            for future in as_completed(futures):
                symbol, adjust_value, frame, exc = future.result()
                if exc is not None:
                    if not isinstance(exc, (RuntimeError, ValueError)):
                        raise exc
                    errors.setdefault(symbol, exc)
                elif frame is not None and not frame.empty:
                    frames.setdefault(symbol, {})[adjust_value] = frame
                pending[symbol] -= 1
                if pending[symbol]:
                    continue
                if symbol in errors:
                    failed.append(symbol)
                    store.log_issue(
                        {
                            "dataset": "daily_prices",
                            "symbol": symbol,
                            "issue_type": "fetch_failed",
                            "severity": "error",
                            "description": str(errors[symbol]),
                        }
                    )
                else:
                    for value, part in frames.get(symbol, {}).items():
                        rows_written += write_daily(store, symbol, part, value)
                    succeeded.append(symbol)
                    store.resolve_issues("daily_prices", symbol, "fetch_failed")
                store.update_job_progress(job_id, len(succeeded), len(failed))
        except KeyboardInterrupt:
            interrupted = True
    finally:
        executor.shutdown(wait=not interrupted, cancel_futures=interrupted)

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


def collect_catchup(
    store: Store,
    provider,
    symbols: list[str],
    *,
    days: int = 10,
    end: str | None = None,
    workers: int = 4,
    interval: float = 0.3,
    sleep=time.sleep,
) -> dict:
    """补齐最近 days 个自然日窗口内的日线缺口:只取有缺口的股票。

    与 collect_daily 的差别:后者每轮对全部股票重取校验窗口,本函数
    先对照交易日历批量找洞,已跟上的股票直接跳过——漏更几天后补数、
    或上次部分股票取数失败时,请求量只与缺口成正比。
    窗口内仍缺的日期(停牌/取数失败)在 remaining 里列出,
    可用 quant db verify --online 与接口比对确认是否真实无数据。
    """
    if days < 1:
        raise ValueError("days 至少为 1")
    end_date = date.today() if end is None else datetime.strptime(end, "%Y%m%d").date()
    start_date = end_date - timedelta(days=days - 1)
    start_iso, end_iso = start_date.isoformat(), end_date.isoformat()
    found = store.daily_gaps(start_iso, end_iso, symbols)
    gap_symbols = sorted(found["gaps"])
    summary: dict = {
        "window": [start_iso, end_iso],
        "checked": len(symbols),
        "gap_symbols": gap_symbols,
        "no_history": found["no_history"],
        "fetch": None,
        "remaining": {},
    }
    if not gap_symbols:
        return summary
    # recheck_days=days 保证重校验起点早于窗口起点,缺口股整窗重取
    summary["fetch"] = collect_daily(
        store,
        provider,
        gap_symbols,
        workers=workers,
        interval=interval,
        start=start_iso.replace("-", ""),
        end=end_iso.replace("-", ""),
        recheck_days=days,
        sleep=sleep,
    )
    summary["remaining"] = store.daily_gaps(start_iso, end_iso, gap_symbols)["gaps"]
    return summary
