from __future__ import annotations

import pandas as pd


def screen_stocks(
    fundamentals: pd.DataFrame,
    *,
    min_roe: float | None = None,
    max_debt_to_assets: float | None = None,
    min_revenue_growth: float | None = None,
) -> pd.DataFrame:
    """Filter normalized fundamentals (calculate_ratios output); ratios use decimals.

    ``min_roe`` tests the ``roe_simple`` column produced by ``calculate_ratios``;
    ``min_revenue_growth`` requires ``revenue_growth`` from ``add_revenue_growth``.
    Rows with NaN in a filtered column never pass.
    """
    result = fundamentals.copy()
    filters = [
        ("roe_simple", min_roe, lambda s, v: s >= v, "min_roe"),
        ("debt_to_assets", max_debt_to_assets, lambda s, v: s <= v, "max_debt_to_assets"),
        ("revenue_growth", min_revenue_growth, lambda s, v: s >= v, "min_revenue_growth"),
    ]
    for column, threshold, predicate, label in filters:
        if threshold is not None:
            if column not in result:
                raise ValueError(f"Missing column '{column}' required by {label}")
            result = result[predicate(result[column], threshold)]
    return result.reset_index(drop=True)
