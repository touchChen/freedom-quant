"""Context — 策略的唯一只读输入(point-in-time).

策略禁止私拉数据:全部输入经 Context,历史回放时"当时它看到了什么"
可复现。cross_section 用 earnings_asof(day)(公告日 ≤ day)+ 历史行业 +
≤day 最新不复权收盘;history 用后复权日线(收益/技术指标口径)。
回放引擎可预载价格面板(hfq_panel/raw_panel)避免逐日逐股查库,
切片 ≤day 与逐日查库等价,天然防未来函数。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from freedomquant.data.store import Store

_LEAN_DAILY = ["date", "open", "close", "high", "low", "volume", "amount", "change_pct"]


def load_panels(
    store: Store, symbols: list[str], start: str, end: str
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """一次性预载 hfq/raw 价格面板(按代码分组),供 Context 切片防未来函数。"""
    columns = ["symbol", "date", "open", "close", "volume", "change_pct"]

    def split(adjust: str) -> dict[str, pd.DataFrame]:
        frame = store.prices(symbols, start, end, adjust=adjust)
        if frame.empty:
            return {}
        present = [column for column in columns if column in frame.columns]
        frame = frame[present]
        return {symbol: part.reset_index(drop=True) for symbol, part in frame.groupby("symbol")}

    return split("hfq"), split("raw")


class Context:
    def __init__(
        self,
        store: Store,
        day: str,
        *,
        holdings: tuple[str, ...] = (),
        hfq_panel: dict[str, pd.DataFrame] | None = None,
        raw_panel: dict[str, pd.DataFrame] | None = None,
    ):
        self.store = store
        self.day = day
        self.holdings = tuple(holdings)
        self._hfq_panel = hfq_panel
        self._raw_panel = raw_panel
        self._cross_section: pd.DataFrame | None = None

    def _latest_raw(self, symbols: list[str]) -> pd.DataFrame:
        if self._raw_panel is not None:
            rows = []
            for symbol in symbols:
                frame = self._raw_panel.get(symbol)
                if frame is None:
                    continue
                visible = frame[frame["date"] <= self.day]
                if not visible.empty:
                    rows.append({"symbol": symbol, "close": visible.iloc[-1]["close"]})
            return pd.DataFrame(rows, columns=["symbol", "close"])
        frame = self.store.prices(symbols, end=self.day, adjust="raw")
        if frame.empty:
            return pd.DataFrame(columns=["symbol", "close"])
        return frame.drop_duplicates("symbol", keep="last")[["symbol", "close"]]

    def cross_section(self) -> pd.DataFrame:
        """决策日可见的财务横截面 + 行业 + 最新收盘价(每股最新公告版本)。"""
        if self._cross_section is not None:
            return self._cross_section
        reports = self.store.earnings_asof(self.day)
        if reports.empty:
            self._cross_section = pd.DataFrame(columns=["symbol", "industry", "close"])
            return self._cross_section
        industries = self.store.industry_asof(self.day)
        if not industries.empty:
            mapping = dict(zip(industries["symbol"], industries["industry_name"], strict=True))
            reports["industry"] = reports["symbol"].map(mapping)
        closes = self._latest_raw(reports["symbol"].tolist())
        frame = reports.merge(closes, on="symbol", how="left")
        self._cross_section = frame
        return frame

    def history(self, symbol: str) -> pd.DataFrame:
        """≤day 的后复权日线(升序);预载面板切片或查库。"""
        if self._hfq_panel is not None:
            frame = self._hfq_panel.get(symbol, pd.DataFrame(columns=_LEAN_DAILY))
            return frame[frame["date"] <= self.day].reset_index(drop=True)
        frame = self.store.prices([symbol], end=self.day, adjust="hfq")
        present = [column for column in _LEAN_DAILY if column in frame.columns]
        return frame[present].reset_index(drop=True)

    def universe(self) -> list[str]:
        return self.store.universe_asof(self.day)

    def snapshot(self) -> dict[str, Any]:
        return {"day": self.day, "holdings": list(self.holdings)}
