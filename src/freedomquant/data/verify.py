"""日线完整性校验:交易日历缺口检查 + 可选接口在线比对 + 完整性标记.

两档口径:

- 离线(calendar):逐股对照交易日历找"已有历史内部的洞 + 最近没跟上",
  库内完全无数据的股票单列 no_history(需先补全历史,不算内部缺口);
- 在线(online):对缺口股 + 抽样干净股拉取接口同窗口数据逐日比对——
  库缺且接口有 → 确认缺失(--repair 直接补写);
  库缺且接口也无 → 停牌等真实无数据,解除该缺口;
  同日收盘价不一致 / 库比接口多行 → 记 value_mismatch / extra_rows
  质量问题(--repair 用接口值覆盖收盘价差异,多出的行保留留痕)。

全部通过时写入 data_verifications 的 status='complete' 标记,即
"日线已核验完整至 end_date";db status 与 Web 数据页展示该标记。
"""

from __future__ import annotations

import random
import time
from datetime import date, datetime

import pandas as pd

from freedomquant.data.ingest import write_daily
from freedomquant.data.store import Store

# detail_json 与返回结果里各类明细的记录上限,防止全市场校验产生巨型 JSON
_DETAIL_CAP = 200


def _fetch_raw(provider, symbol: str, start: str, end: str) -> pd.DataFrame:
    """单股不复权取数,失败重试一次(与 ingest 同节奏)。"""
    try:
        return provider.daily_history(symbol, start, end, adjust="")
    except RuntimeError:
        return provider.daily_history(symbol, start, end, adjust="")


def verify_daily(
    store: Store,
    provider=None,
    *,
    start: str | None = None,
    end: str | None = None,
    symbols: list[str] | None = None,
    online: bool = False,
    sample: int = 20,
    repair: bool = False,
    pause: float = 0.3,
    seed: int = 42,
    sleep=time.sleep,
    progress=None,
) -> dict:
    """校验日线完整性并写入校验标记;返回摘要(status='complete' 即已标记)。

    start/end 为 YYYYMMDD;默认窗口 = 库内最早日线 ~ 最近交易日。
    online 时比对范围 = 全部缺口股 + sample 只随机干净股(seed 可复现);
    sample=0 表示全市场逐股比对(请求量大,只建议 CLI 使用)。
    progress(done, total, symbol) 可选回调:在线比对每股前调用,供后台任务打印进度。
    """
    if online and provider is None:
        raise ValueError("在线比对需要数据源 provider")
    if repair and not online:
        raise ValueError("--repair 需要在线比对(--online)")
    if sample < 0:
        raise ValueError("sample 不能为负")
    if end is not None:
        end_iso = datetime.strptime(end, "%Y%m%d").date().isoformat()
    else:
        days = store.trading_days("1990-01-01", date.today().isoformat())
        if not days:
            raise ValueError("交易日历为空,请先 quant ingest calendar")
        end_iso = days[-1]
    universe = list(symbols) if symbols else store.universe_asof(end_iso)
    if not universe:
        raise ValueError("库内没有股票池,请先 quant ingest stocks --archive")
    start_iso = (
        datetime.strptime(start, "%Y%m%d").date().isoformat()
        if start is not None
        else store.earliest_date("daily_prices")
    )
    if start_iso is None:
        raise ValueError("库内没有日线数据,请先 quant ingest daily")
    if start_iso > end_iso:
        raise ValueError("起始日期晚于结束日期")

    found = store.daily_gaps(start_iso, end_iso, universe)
    gaps: dict[str, list[str]] = dict(found["gaps"])
    no_history = list(found["no_history"])

    online_checked: list[str] = []
    online_failed: list[str] = []
    mismatches: list[dict] = []
    confirmed_absent: dict[str, list[str]] = {}
    no_history_confirmed: list[str] = []
    repaired: list[str] = []
    if online:
        clean = [s for s in universe if s not in gaps and s not in no_history]
        if sample == 0:
            chosen = list(universe)
        else:
            picked = random.Random(seed).sample(clean, min(sample, len(clean)))
            chosen = sorted(set(gaps) | set(picked))
        for index, symbol in enumerate(chosen):
            if progress is not None:
                progress(index + 1, len(chosen), symbol)
            if index and pause:
                sleep(pause)
            try:
                frame = _fetch_raw(
                    provider, symbol, start_iso.replace("-", ""), end_iso.replace("-", "")
                )
            except (RuntimeError, ValueError) as exc:
                online_failed.append(symbol)
                store.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": symbol,
                        "issue_type": "fetch_failed",
                        "severity": "error",
                        "description": f"完整性校验比对取数失败:{exc}",
                    }
                )
                continue
            online_checked.append(symbol)
            api = pd.DataFrame(
                {
                    "date": pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d"),
                    "close": frame["close"],
                }
            ).dropna()
            api_dates = set(api["date"])
            db = store.prices([symbol], start=start_iso, end=end_iso, adjust="raw")
            db_dates = set(db["date"])
            absent = [day for day in gaps.get(symbol, []) if day not in api_dates]
            if absent:
                confirmed_absent[symbol] = absent
            if symbol in no_history and api.empty:
                no_history_confirmed.append(symbol)
            missing = api_dates - db_dates
            extra = sorted(db_dates - api_dates)
            merged = api.merge(db[["date", "close"]], on="date", suffixes=("_api", "_db"))
            bad = merged[(merged["close_api"] - merged["close_db"]).abs() > 0.001]
            if not bad.empty:
                mismatches.extend(
                    {
                        "symbol": symbol,
                        "date": row.date,
                        "db_close": float(row.close_db),
                        "api_close": float(row.close_api),
                    }
                    for row in bad.itertuples()
                )
                store.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": symbol,
                        "issue_type": "value_mismatch",
                        "severity": "warning",
                        "description": (
                            f"{len(bad)} 天收盘价与接口不一致(首个 {bad.iloc[0]['date']})"
                        ),
                    }
                )
            if extra:
                mismatches.extend(
                    {"symbol": symbol, "date": day, "kind": "extra_rows"} for day in extra
                )
                store.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": symbol,
                        "issue_type": "extra_rows",
                        "severity": "warning",
                        "description": f"库内比接口多 {len(extra)} 天:{', '.join(extra[:5])}",
                    }
                )
            if repair and (missing or not bad.empty):
                write_daily(store, symbol, frame, "")
                repaired.append(symbol)
                store.resolve_issues("daily_prices", symbol, "value_mismatch")
                # 修复是有意的覆盖写,触发的行情修订留痕一并闭环(校验记录本身留痕)
                store.resolve_issues("daily_prices", symbol, "revision")

    remaining = {symbol: list(days) for symbol, days in gaps.items()}
    if repaired:
        after = store.daily_gaps(start_iso, end_iso, repaired)
        for symbol in repaired:
            if symbol in after["gaps"]:
                remaining[symbol] = after["gaps"][symbol]
            else:
                remaining.pop(symbol, None)
        no_history = [s for s in no_history if s not in repaired or s in after["no_history"]]
    for symbol, absent in confirmed_absent.items():
        if symbol in remaining:
            keep = [day for day in remaining[symbol] if day not in set(absent)]
            if keep:
                remaining[symbol] = keep
            else:
                del remaining[symbol]
    no_history = [s for s in no_history if s not in no_history_confirmed]
    unresolved = [
        m for m in mismatches if m.get("kind") == "extra_rows" or m["symbol"] not in repaired
    ]
    gap_count = sum(len(days) for days in remaining.values())
    if gap_count == 0 and not no_history and not unresolved:
        status = "complete"
    elif unresolved:
        status = "mismatch"
    else:
        status = "gaps"
    mode = "online" if online else "calendar"
    detail = {
        "gaps": dict(list(remaining.items())[:_DETAIL_CAP]),
        "no_history": no_history[:_DETAIL_CAP],
        "mismatches": unresolved[:_DETAIL_CAP],
        "confirmed_absent_days": sum(len(days) for days in confirmed_absent.values()),
        "online_checked": online_checked[:_DETAIL_CAP],
        "online_failed": online_failed[:_DETAIL_CAP],
        "repaired": repaired[:_DETAIL_CAP],
        "sample": sample,
        "seed": seed,
    }
    verify_id = store.record_verification(
        dataset="daily_prices",
        start_date=start_iso,
        end_date=end_iso,
        mode=mode,
        status=status,
        symbol=universe[0] if symbols and len(universe) == 1 else None,
        checked_symbols=len(universe),
        gap_count=gap_count,
        mismatch_count=len(unresolved),
        detail=detail,
    )
    return {
        "verify_id": verify_id,
        "status": status,
        "mode": mode,
        "start": start_iso,
        "end": end_iso,
        "checked": len(universe),
        "gap_count": gap_count,
        "gaps": dict(list(remaining.items())[:_DETAIL_CAP]),
        "no_history": no_history[:_DETAIL_CAP],
        "no_history_count": len(no_history),
        "mismatch_count": len(unresolved),
        "mismatches": unresolved[:20],
        "online_checked": len(online_checked),
        "online_failed": online_failed,
        "confirmed_absent_days": sum(len(days) for days in confirmed_absent.values()),
        "repaired": len(repaired),
    }
