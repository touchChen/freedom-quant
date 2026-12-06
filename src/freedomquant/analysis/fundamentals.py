from __future__ import annotations

import pandas as pd


def calculate_ratios(financials: pd.DataFrame) -> pd.DataFrame:
    """Calculate basic ratios from normalized financial statement columns.

    Required columns: revenue, net_profit, total_assets, total_equity,
    total_liabilities. Values must use consistent currency and reporting periods.
    ROE is simplified end-period-equity ROE, not weighted-average ROE.
    """
    required = {"revenue", "net_profit", "total_assets", "total_equity", "total_liabilities"}
    missing = required - set(financials.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")

    result = financials.copy()
    result["net_margin"] = result["net_profit"] / result["revenue"].replace(0, pd.NA)
    result["roe_simple"] = result["net_profit"] / result["total_equity"].replace(0, pd.NA)
    result["debt_to_assets"] = (
        result["total_liabilities"] / result["total_assets"].replace(0, pd.NA)
    )
    return result


def add_revenue_growth(financials: pd.DataFrame) -> pd.DataFrame:
    """Add period-over-period revenue growth (decimal) as `revenue_growth`.

    Requires `revenue`; sorts ascending by `report_period` (and groups by
    `symbol` when present) so growth compares each period with its predecessor.
    The oldest period of each group has no base and stays NaN.
    """
    if "revenue" not in financials.columns:
        raise ValueError("Missing required column 'revenue'")
    result = financials.copy()
    order = [column for column in ("symbol", "report_period") if column in result.columns]
    if order:
        result = result.sort_values(order)
    if "symbol" in result.columns:
        result["revenue_growth"] = result.groupby("symbol", sort=False)["revenue"].pct_change()
    else:
        result["revenue_growth"] = result["revenue"].pct_change()
    return result.reset_index(drop=True)
