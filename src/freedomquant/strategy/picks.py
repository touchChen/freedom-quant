"""按策略选股:每个策略独立出榜单,结果按 (决策日, 策略, 参数) 归档进库.

与历史回放共用 Context/策略模块,但 holdings 置空(纯推荐视角,不掺台账)。
先查 strategy_picks 归档:同日同参数直接返回(省去全市场面板计算);
refresh=True 强制重算并整组替换当日榜单。历史日的记录永久保留,
供"历史选股记录"再分析与多策略对比(docs/STRATEGY_GUIDE.md §4)。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any

from freedomquant.data.store import Store
from freedomquant.strategy.base import get_strategy
from freedomquant.strategy.context import Context, load_panels

PICK_STRATEGIES = ("factor_rank", "momentum", "ma_cross")


def _params_for(name: str, *, top: int, weights: dict | None, lookback: int) -> dict:
    if name == "factor_rank":
        return {"weights": weights or {"roe": 0.6, "revenue_yoy": 0.4}, "top": top}
    if name == "momentum":
        return {"lookback": lookback, "top": top}
    if name == "ma_cross":
        return {"top": top}
    raise ValueError(f"不支持的选股策略: {name}(可选: {', '.join(PICK_STRATEGIES)})")


def params_hash(params: dict) -> str:
    """参数指纹:同参数同日的榜单命中归档,参数一变即视为新榜单。"""
    payload = json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _enrich(entries: list[dict], info: dict, cross: dict) -> list[dict]:
    rows = []
    for item in entries:
        symbol = item["symbol"]
        meta = cross.get(symbol, {})
        rows.append(
            {
                **item,
                "name": info.get(symbol),
                "industry": meta.get("industry"),
                "close": meta.get("close"),
            }
        )
    return rows


def strategy_picks(
    store: Store,
    name: str,
    *,
    top: int = 10,
    weights: dict[str, float] | None = None,
    lookback: int = 120,
    universe: list[str] | None = None,
    day: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """单策略当前选股:归档优先,refresh 强制重算;结果写入 strategy_picks。"""
    day = day or store.latest_date("daily_prices", adjust="")
    if day is None:
        raise ValueError("库内无日线数据,请先 quant ingest daily")
    params = _params_for(name, top=top, weights=weights, lookback=lookback)
    digest = params_hash(params)
    if not refresh:
        cached = store.picks_for(day, name, digest)
        if not cached.empty:
            return {
                "day": day,
                "name": name,
                "universe_size": int(cached["universe_size"].iloc[0] or 0),
                "entries": cached[
                    ["symbol", "score", "reason", "name", "industry", "close"]
                ].to_dict(orient="records"),
                "cached": True,
                "created_at": cached["created_at"].iloc[0],
            }
    symbols = universe or store.universe_asof(day)
    buffer_start = (date.fromisoformat(day) - timedelta(days=400)).isoformat()
    hfq_panel, raw_panel = load_panels(store, symbols, buffer_start, day)
    ctx = Context(store, day, holdings=(), hfq_panel=hfq_panel, raw_panel=raw_panel)
    if name == "ma_cross":
        entries = get_strategy("ma_cross").scan(ctx, symbols, top)
    else:
        entries = get_strategy(name, params).evaluate(ctx).entries
    cross_frame = ctx.cross_section()
    cross = {row["symbol"]: row for row in cross_frame.to_dict(orient="records")}
    info_frame = store.info_asof(day)
    info = (
        dict(zip(info_frame["symbol"], info_frame["name"], strict=True))
        if not info_frame.empty
        else {}
    )
    entries = _enrich(entries, info, cross)
    store.save_picks(
        day,
        name,
        digest,
        entries,
        params_json=json.dumps(params, sort_keys=True, ensure_ascii=False),
        universe_size=len(symbols),
    )
    saved = store.picks_for(day, name, digest)
    return {
        "day": day,
        "name": name,
        "universe_size": len(symbols),
        "entries": entries,
        "cached": False,
        "created_at": saved["created_at"].iloc[0] if not saved.empty else None,
    }


def current_picks(
    store: Store,
    *,
    top: int = 10,
    weights: dict[str, float] | None = None,
    lookback: int = 120,
    universe: list[str] | None = None,
    day: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """三策略同日榜单(逐个独立计算/命中归档),兼容旧的整体返回结构。"""
    strategies = [
        strategy_picks(
            store,
            name,
            top=top,
            weights=weights,
            lookback=lookback,
            universe=universe,
            day=day,
            refresh=refresh,
        )
        for name in PICK_STRATEGIES
    ]
    return {
        "day": strategies[0]["day"],
        "universe_size": max(item["universe_size"] for item in strategies),
        "strategies": strategies,
    }
