from __future__ import annotations

import numpy as np
import pandas as pd


def portfolio_snapshot(holdings: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Value current holdings against the latest price per symbol.

    holdings requires symbol, shares, cost_price; prices requires symbol, close
    (one latest row per symbol). Returns symbol, shares, cost_price, close,
    market_value, weight, pnl, pnl_pct sorted by market value descending.
    Missing prices raise ValueError; weights use total market value (no cash).
    """
    missing_holdings = {"symbol", "shares", "cost_price"} - set(holdings.columns)
    if missing_holdings:
        raise ValueError(f"Missing holdings columns: {', '.join(sorted(missing_holdings))}")
    missing_prices = {"symbol", "close"} - set(prices.columns)
    if missing_prices:
        raise ValueError(f"Missing prices columns: {', '.join(sorted(missing_prices))}")

    latest = prices.drop_duplicates(subset="symbol", keep="last")
    merged = holdings.merge(latest[["symbol", "close"]], on="symbol", how="left")
    unmatched = merged.loc[merged["close"].isna(), "symbol"].tolist()
    if unmatched:
        raise ValueError(f"Missing prices for: {', '.join(map(str, unmatched))}")

    merged["market_value"] = merged["shares"] * merged["close"]
    total = merged["market_value"].sum()
    merged["weight"] = merged["market_value"] / total if total else np.nan
    cost_value = merged["shares"] * merged["cost_price"]
    merged["pnl"] = merged["market_value"] - cost_value
    merged["pnl_pct"] = merged["pnl"] / cost_value.replace(0, pd.NA)
    columns = [
        "symbol",
        "shares",
        "cost_price",
        "close",
        "market_value",
        "weight",
        "pnl",
        "pnl_pct",
    ]
    return merged[columns].sort_values("market_value", ascending=False).reset_index(drop=True)


def risk_report(
    holdings: pd.DataFrame, history: pd.DataFrame
) -> tuple[dict[str, float], pd.DataFrame]:
    """Fixed-share portfolio risk and return attribution from daily history.

    history requires date, symbol, close (long format). The portfolio equity is
    sum(shares * close) with no cash or trading; missing prices are forward
    filled. Returns (summary, contribution): summary holds cumulative_return,
    annual_volatility (sqrt(252)), max_drawdown and concentration_hhi (sum of
    squared latest weights); contribution lists each symbol's arithmetic
    return contribution sum(w_{t-1} * r_t) and latest weight. Contributions
    sum to the cumulative return up to a compounding residual.
    """
    missing_holdings = {"symbol", "shares"} - set(holdings.columns)
    if missing_holdings:
        raise ValueError(f"Missing holdings columns: {', '.join(sorted(missing_holdings))}")
    missing_history = {"date", "symbol", "close"} - set(history.columns)
    if missing_history:
        raise ValueError(f"Missing history columns: {', '.join(sorted(missing_history))}")

    wide = history.pivot_table(index="date", columns="symbol", values="close", aggfunc="last")
    wide.index = pd.to_datetime(wide.index)
    wide = wide.sort_index().ffill().dropna()
    symbols = holdings["symbol"].tolist()
    unmatched = [symbol for symbol in symbols if symbol not in wide.columns]
    if unmatched:
        raise ValueError(f"Missing history for: {', '.join(map(str, unmatched))}")
    wide = wide[symbols]
    shares = holdings.set_index("symbol")["shares"].reindex(symbols)

    market_values = wide.mul(shares, axis="columns")
    equity = market_values.sum(axis=1)
    returns = equity.pct_change().fillna(0.0)
    asset_returns = wide.pct_change()
    previous_weights = market_values.shift(1).div(equity.shift(1), axis="index")
    contribution = (previous_weights * asset_returns).sum(skipna=True)
    latest_weights = market_values.iloc[-1] / equity.iloc[-1]

    summary = {
        "cumulative_return": equity.iloc[-1] / equity.iloc[0] - 1,
        "annual_volatility": returns.std(ddof=0) * np.sqrt(252),
        "max_drawdown": (equity / equity.cummax() - 1).min(),
        "concentration_hhi": (latest_weights**2).sum(),
    }
    detail = pd.DataFrame(
        {
            "symbol": symbols,
            "contribution": contribution.reindex(symbols).to_numpy(),
            "weight": latest_weights.reindex(symbols).to_numpy(),
        }
    )
    return summary, detail.sort_values("contribution", ascending=False).reset_index(drop=True)
