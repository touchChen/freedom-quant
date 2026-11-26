from __future__ import annotations

import pandas as pd


class AkShareProvider:
    """Market-data adapter backed by AkShare."""

    def daily_history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        try:
            import akshare as ak
        except ImportError as exc:
            raise ImportError('Install the data extra: pip install -e ".[data]"') from exc

        if not symbol.isdigit() or len(symbol) != 6:
            raise ValueError("A-share symbol must contain exactly 6 digits")
        if len(start) != 8 or len(end) != 8:
            raise ValueError("Dates must use YYYYMMDD format")

        try:
            frame = ak.stock_zh_a_hist(
                symbol=symbol, period="daily", start_date=start, end_date=end, adjust="qfq"
            )
        except Exception as exc:
            raise RuntimeError(f"AkShare request failed: {exc}") from exc

        if frame.empty:
            return pd.DataFrame(columns=["date", "open", "close", "high", "low", "volume"])

        rename = {
            "日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
            "最低": "low", "成交量": "volume", "成交额": "amount",
            "涨跌幅": "change_pct", "换手率": "turnover_rate",
        }
        frame = frame.rename(columns=rename)
        return frame[[column for column in rename.values() if column in frame.columns]].copy()
