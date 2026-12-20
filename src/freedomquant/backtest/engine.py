"""信号驱动的通用回测执行引擎(A 股交易约束的统一出处).

双均线(moving_average)与短线突破(strategy.breakout)等策略共用本模块的执行语义,
保证"同一套摩擦模型"可被任意 0/1 目标仓位信号驱动:

- 信号(signal)按"当日收盘后决定"理解:成交记在执行日收盘价上,持仓与收益从
  次日起生效(position 由实际成交序列前移一天),与"收盘决策、次日执行"的
  现实节奏一致;
- 停牌(volume == 0)禁止开平仓,持仓顺延至复牌;
- 涨停阻断买入、跌停阻断卖出(change_pct 为百分数口径;缺列时由 close 推导),
  价格四舍五入留 0.1 个百分点容差;
- 成本按成交仓位比例从执行日收益中扣除:佣金与滑点双边,印花税仅卖出
  (与 moving_average 原实现口径完全一致)。

缺省参数(零成本、无限价)退化为无摩擦模型;退市与幸存者偏差仍未建模。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def prepare_prices(prices: pd.DataFrame) -> pd.DataFrame:
    """规整行情帧:校验必需列、日期/收盘转数值、剔除无效行、按日期升序。

    返回重置索引后的副本;volume/change_pct 存在则一并转数值,
    其他未知列(指标、信号等)原样保留。幂等:已规整的帧再跑一遍无副作用。
    """
    missing = {"date", "close"} - set(prices.columns)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")
    result = prices.copy()
    result["date"] = pd.to_datetime(result["date"])
    result["close"] = pd.to_numeric(result["close"], errors="coerce")
    result = result.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
    for column in ("volume", "change_pct"):
        if column in result.columns:
            result[column] = pd.to_numeric(result[column], errors="coerce")
    return result


def simulate(
    prices: pd.DataFrame,
    signal: pd.Series | np.ndarray | list[float],
    *,
    commission_rate: float = 0.0,
    stamp_duty_rate: float = 0.0,
    slippage_rate: float = 0.0,
    price_limit_pct: float | None = None,
) -> pd.DataFrame:
    """按目标仓位序列(0/1)模拟执行,返回含净值曲线的逐日明细.

    prices 可以是原始行情帧(内部先 prepare_prices);signal 必须与规整后的
    行数对齐——先 prepare_prices 再在其结果上构造信号即可保证。
    输出在透传列之后追加:signal/trade/cost/position/daily_return/
    strategy_return/benchmark_equity/strategy_equity。
    """
    if min(commission_rate, stamp_duty_rate, slippage_rate) < 0:
        raise ValueError("Cost rates must be non-negative")
    if price_limit_pct is not None and price_limit_pct <= 0:
        raise ValueError("price_limit_pct must be positive")

    result = prepare_prices(prices)
    target = np.asarray(signal, dtype=float)
    if len(target) != len(result):
        raise ValueError("signal length must match prepared prices rows")
    result["signal"] = target

    # 涨跌停/停牌掩码(与原 moving_average 实现完全一致)
    if "change_pct" in result.columns:
        change = result["change_pct"]
    else:
        change = result["close"].pct_change() * 100
    if "volume" in result.columns:
        suspended = result["volume"].eq(0).to_numpy()
    else:
        suspended = np.zeros(len(result), dtype=bool)
    if price_limit_pct is not None:
        threshold = price_limit_pct - 0.1
        limit_up = (change >= threshold).to_numpy()
        limit_down = (change <= -threshold).to_numpy()
    else:
        limit_up = np.zeros(len(result), dtype=bool)
        limit_down = np.zeros(len(result), dtype=bool)

    trades = np.zeros(len(result))
    costs = np.zeros(len(result))
    position = 0.0
    for index in range(len(result)):
        desired = target[index]
        if desired != position:
            blocked = suspended[index] or (
                (desired > position and limit_up[index])
                or (desired < position and limit_down[index])
            )
            if not blocked:
                delta = desired - position
                cost = abs(delta) * (commission_rate + slippage_rate)
                if delta < 0:
                    cost += stamp_duty_rate
                costs[index] = cost
                trades[index] = delta
                position = desired

    result["trade"] = trades
    result["cost"] = costs
    # 实际持仓 = 累计成交;前移一天得到"当日开盘时已持有"的仓位
    executed = np.cumsum(trades)
    result["position"] = pd.Series(executed).shift(1).fillna(0.0)
    result["daily_return"] = result["close"].pct_change().fillna(0.0)
    result["strategy_return"] = result["position"] * result["daily_return"] - result["cost"]
    result["benchmark_equity"] = (1 + result["daily_return"]).cumprod()
    result["strategy_equity"] = (1 + result["strategy_return"]).cumprod()
    return result


def extract_trades(result: pd.DataFrame) -> pd.DataFrame:
    """从逐日明细中还原成对的买卖回合,估算每笔毛收益(未扣成本).

    买入 = trade 转正的交易日(收盘价成交),卖出 = 其后 trade 转负日。
    期末仍未平仓的买入不计入(没有对手日);simulate 的摩擦成本体现在
    strategy_equity 曲线里,单笔净收益 = gross_return - 双边费率合计 - 印花税。
    """
    required = {"date", "close", "trade"} - set(result.columns)
    if required:
        raise ValueError(f"Missing required columns: {', '.join(sorted(required))}")
    rows: list[dict] = []
    entry_index: int | None = None
    for index in range(len(result)):
        delta = result["trade"].iloc[index]
        if entry_index is None:
            if delta > 0:
                entry_index = index
        elif delta < 0:
            entry = float(result["close"].iloc[entry_index])
            exit_ = float(result["close"].iloc[index])
            rows.append(
                {
                    "entry_date": result["date"].iloc[entry_index],
                    "entry_close": entry,
                    "exit_date": result["date"].iloc[index],
                    "exit_close": exit_,
                    "holding_days": index - entry_index,
                    "gross_return": exit_ / entry - 1 if entry else np.nan,
                }
            )
            entry_index = None
    return pd.DataFrame(rows)
