"""净值序列统一评价指标:策略好坏的可比口径.

所有策略回放/影子跟踪共用这套指标,避免"各算各的"导致比较失真。
年化按 252 个交易日;夏普为日收益均值/标准差×√252(无风险利率近似 0)。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def max_drawdown(nav: pd.Series) -> float:
    """最大回撤(正数,0.2 = 曾从高点跌 20%)。"""
    if nav.empty:
        return float("nan")
    peak = nav.cummax()
    drawdown = (nav - peak) / peak
    return float(-drawdown.min())


def nav_metrics(nav: pd.Series, *, periods_per_year: int = 252) -> dict[str, float]:
    """total/annual_return、max_drawdown、sharpe、volatility(年化)。"""
    if len(nav) < 2 or nav.iloc[0] <= 0:
        return {
            "total_return": float("nan"),
            "annual_return": float("nan"),
            "max_drawdown": float("nan"),
            "sharpe": float("nan"),
            "volatility": float("nan"),
        }
    total = float(nav.iloc[-1] / nav.iloc[0] - 1)
    years = len(nav) / periods_per_year
    annual = float((nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1) if years > 0 else float("nan")
    daily = nav.pct_change().dropna()
    std = float(daily.std(ddof=0))
    sharpe = float(daily.mean() / std * np.sqrt(periods_per_year)) if std > 0 else float("nan")
    return {
        "total_return": total,
        "annual_return": annual,
        "max_drawdown": max_drawdown(nav),
        "sharpe": sharpe,
        "volatility": std * float(np.sqrt(periods_per_year)),
    }
