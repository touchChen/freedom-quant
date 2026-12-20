"""策略层:把 analysis(指标)与 backtest(执行)组装成可交易的选股规则.

每个策略一个模块,经 base.register 注册;导入本包即完成注册,
CLI/Web/回放经 base.get_strategy(name, params) 统一实例化。
"""

from freedomquant.strategy import breakout, factor_rank, ma_cross, momentum, signals

__all__ = ["breakout", "factor_rank", "ma_cross", "momentum", "signals"]
