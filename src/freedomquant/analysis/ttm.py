from __future__ import annotations

import pandas as pd

_VALUE_COLUMNS = ("revenue", "net_profit")
_PREV_QUARTER = {"06-30": "03-31", "09-30": "06-30", "12-31": "09-30"}


def _prepare(financials: pd.DataFrame, value_columns: tuple[str, ...]) -> pd.DataFrame:
    missing = {"report_period", *value_columns} - set(financials.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")
    result = financials.copy()
    result["report_period"] = result["report_period"].astype(str)
    result["_group"] = result["symbol"].astype(str) if "symbol" in result.columns else ""
    for column in value_columns:
        result[column] = pd.to_numeric(result[column], errors="coerce")
    return result.sort_values(["_group", "report_period"]).reset_index(drop=True)


def _join_period(
    base: pd.DataFrame, periods: pd.Series, value_columns: tuple[str, ...], suffix: str
) -> pd.DataFrame:
    lookup = base[["_group", "report_period", *value_columns]].drop_duplicates(
        subset=["_group", "report_period"], keep="last"
    )
    rename = {"report_period": "_key", **{c: f"{c}{suffix}" for c in value_columns}}
    lookup = lookup.rename(columns=rename)
    merged = base.assign(_key=periods).merge(lookup, on=["_group", "_key"], how="left")
    return merged.drop(columns="_key")


def _single_quarter(base: pd.DataFrame, value_columns: tuple[str, ...]) -> pd.DataFrame:
    year = base["report_period"].str[:4]
    month_day = base["report_period"].str[5:]
    prev_period = year + "-" + month_day.map(_PREV_QUARTER)
    merged = _join_period(base, prev_period, value_columns, "_prev")
    is_first_quarter = month_day == "03-31"
    for column in value_columns:
        delta = merged[column] - merged[f"{column}_prev"]
        merged[f"{column}_single"] = merged[column].where(is_first_quarter, delta)
    return merged.drop(columns=[f"{column}_prev" for column in value_columns])


def single_quarter(
    financials: pd.DataFrame, value_columns: tuple[str, ...] = _VALUE_COLUMNS
) -> pd.DataFrame:
    """Split cumulative A-share reports into single-quarter values (`<col>_single`).

    Q1 cumulative equals the single quarter; other periods subtract the previous
    quarter's cumulative within the same year. A missing predecessor yields NaN.
    Input must use the provider's cumulative format; output is sorted ascending
    by symbol/report_period.
    """
    base = _prepare(financials, value_columns)
    return _single_quarter(base, value_columns).drop(columns="_group")


def add_ttm(
    financials: pd.DataFrame, value_columns: tuple[str, ...] = _VALUE_COLUMNS
) -> pd.DataFrame:
    """Add trailing-twelve-month sums (`<col>_ttm`) for cumulative reports.

    TTM = current cumulative + prior-year annual - prior-year same-period
    cumulative; an annual report is its own TTM. Missing prior-year data yields
    NaN. Output is sorted ascending by symbol/report_period.
    """
    base = _prepare(financials, value_columns)
    year = base["report_period"].str[:4]
    month_day = base["report_period"].str[5:]
    prev_year = (year.astype(int) - 1).astype(str)
    merged = _join_period(base, prev_year + "-" + month_day, value_columns, "_prev_year")
    merged = _join_period(merged, prev_year + "-12-31", value_columns, "_prev_fy")
    is_annual = month_day == "12-31"
    for column in value_columns:
        ttm = merged[column] + merged[f"{column}_prev_fy"] - merged[f"{column}_prev_year"]
        merged[f"{column}_ttm"] = ttm.where(~is_annual, merged[column])
    drop = ["_group"]
    drop += [f"{column}_prev_year" for column in value_columns]
    drop += [f"{column}_prev_fy" for column in value_columns]
    return merged.drop(columns=drop)


def add_yoy_qoq(
    financials: pd.DataFrame, value_columns: tuple[str, ...] = _VALUE_COLUMNS
) -> pd.DataFrame:
    """Add year-over-year (`<col>_yoy`) and quarter-over-quarter (`<col>_qoq`) growth.

    YoY compares cumulative values with the same period last year; QoQ compares
    single-quarter values (Q1 against prior-year Q4). Growth is decimal; zero
    denominators yield NaN. Negative-base growth rates are mathematically defined
    but hard to interpret. Output is sorted ascending by symbol/report_period.
    """
    base = _prepare(financials, value_columns)
    year = base["report_period"].str[:4]
    month_day = base["report_period"].str[5:]
    prev_year = (year.astype(int) - 1).astype(str)
    merged = _join_period(base, prev_year + "-" + month_day, value_columns, "_prev_year")

    quarters = _single_quarter(base, value_columns)
    prev_quarter = year + "-" + month_day.map(_PREV_QUARTER)
    prev_quarter = prev_quarter.where(month_day != "03-31", prev_year + "-12-31")
    single_columns = [f"{column}_single" for column in value_columns]
    merged = merged.assign(**{column: quarters[column] for column in single_columns})
    lookup = quarters[["_group", "report_period", *single_columns]].rename(
        columns={"report_period": "_key", **{c: f"{c}_prev_q" for c in single_columns}}
    )
    merged = (
        merged.assign(_key=prev_quarter)
        .merge(lookup, on=["_group", "_key"], how="left")
        .drop(columns="_key")
    )
    for column in value_columns:
        base_prev = merged[f"{column}_prev_year"].replace(0, pd.NA)
        merged[f"{column}_yoy"] = merged[column] / base_prev - 1
        quarter_prev = merged[f"{column}_single_prev_q"].replace(0, pd.NA)
        merged[f"{column}_qoq"] = merged[f"{column}_single"] / quarter_prev - 1
    drop = ["_group", *[f"{column}_prev_year" for column in value_columns]]
    drop += [f"{column}_single_prev_q" for column in value_columns]
    return merged.drop(columns=drop)
