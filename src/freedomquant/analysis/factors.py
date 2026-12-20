from __future__ import annotations

import pandas as pd


def composite_score(
    frame: pd.DataFrame,
    weights: dict[str, float],
    *,
    industry_column: str | None = None,
) -> pd.DataFrame:
    """Cross-sectional multi-factor scoring with optional industry neutralization.

    One row per stock. Each factor column is converted to numeric; when
    `industry_column` is given, the industry mean is subtracted first (industry
    neutralization), then the cross-section is z-scored. The score is the
    weighted sum of z-scores; negative weights favor small values (e.g. PE).
    Rows with NaN in any weighted factor get NaN score/rank and sort last.
    Returns original columns plus `score` and `rank` (1-based, descending).
    """
    if not weights:
        raise ValueError("Provide at least one factor weight")
    missing = set(weights) - set(frame.columns)
    if missing:
        raise ValueError(f"Missing factor columns: {', '.join(sorted(missing))}")
    if industry_column is not None and industry_column not in frame.columns:
        raise ValueError(f"Missing industry column '{industry_column}'")

    result = frame.copy()
    score = pd.Series(0.0, index=result.index)
    for column, weight in weights.items():
        values = pd.to_numeric(result[column], errors="coerce")
        if industry_column is not None:
            values = values - values.groupby(result[industry_column]).transform("mean")
        deviation = values.std(ddof=0)
        zscore = (values - values.mean()) / deviation if deviation else values * 0.0
        score = score + weight * zscore
    result["score"] = score
    result["rank"] = score.rank(ascending=False, method="min")
    return result.sort_values("score", ascending=False, na_position="last").reset_index(drop=True)
