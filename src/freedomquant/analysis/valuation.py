from __future__ import annotations

import pandas as pd

_METRICS = ("pe_ttm", "pb", "dv_ttm")
_RESULT_COLUMNS = ["metric", "current", "percentile", "samples", "start", "end"]


def valuation_percentiles(indicators: pd.DataFrame, *, min_date: str | None = None) -> pd.DataFrame:
    """Rank current PE_TTM / PB / dividend yield within their own history.

    Requires a `date` column plus at least one of pe_ttm, pb, dv_ttm (the
    provider's `valuation_indicators` format). Percentile is the share of
    historical samples strictly below the latest value (0~1): low PE/PB
    percentiles mean cheap, while a HIGH dividend-yield percentile means cheap.
    `min_date` (YYYY-MM-DD) limits the history window. Returns one row per
    metric: metric, current, percentile, samples, start, end.
    """
    if "date" not in indicators.columns:
        raise ValueError("Missing required column 'date'")
    available = [metric for metric in _METRICS if metric in indicators.columns]
    if not available:
        raise ValueError(f"Need at least one metric column: {', '.join(_METRICS)}")

    frame = indicators.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = frame.dropna(subset=["date"]).sort_values("date")
    if min_date is not None:
        frame = frame[frame["date"] >= pd.Timestamp(min_date)]

    rows = []
    for metric in available:
        samples = frame[["date", metric]].copy()
        samples[metric] = pd.to_numeric(samples[metric], errors="coerce")
        samples = samples.dropna()
        if samples.empty:
            continue
        current = samples[metric].iloc[-1]
        rows.append(
            {
                "metric": metric,
                "current": current,
                "percentile": (samples[metric] < current).mean(),
                "samples": len(samples),
                "start": samples["date"].iloc[0].strftime("%Y-%m-%d"),
                "end": samples["date"].iloc[-1].strftime("%Y-%m-%d"),
            }
        )
    return pd.DataFrame(rows, columns=_RESULT_COLUMNS)
