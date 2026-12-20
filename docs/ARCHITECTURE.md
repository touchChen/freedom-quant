# 架构说明

> 工程原则沿用自初始版本:Provider 隔离、归一化数据、可复现、可测试、
> Web 层无业务逻辑;下文是当前代码对这些原则的展开。

## 1. 分层总览

```text
            CLI (cli.py, 15 个 quant 子命令)      Web (web/api.py + React 工作台)
                 │                                      │
                 └────────────┬─────────────────────────┘
                             │  两个入口共用同一批函数,零业务逻辑复制
        ┌────────────────────┼─────────────────────────┐
        │                    │                         │
   analysis/            strategy/ + backtest/      portfolio/
   纯函数分析层          信号生成与执行引擎          台账 / 计划 / 跟踪
        │                    │                         │
        └──────── data/akshare_provider.py ────────────┘
              唯一外联网关:多源回退链 + 归一化契约
```

- **Provider 隔离**:一切外部 API 只出现在 `src/freedomquant/data/`。
  上层任何模块(包括测试)不 import akshare;替换数据商只动一个文件。
- **归一化数据**:分析代码只认稳定的英文列名(见 §3 数据契约),
  中文列名、单位换算、接口改名兼容全部消化在 provider 内。
- **可复现**:落盘数据(source CSV / 信号日志 / 台账 JSON)记录来源与口径;
  日线默认前复权,股息率推导显式改用不复权价,复权模式是契约的一部分。
- **可测试**:analysis / strategy / backtest / portfolio 全部是吃 DataFrame
  吐 DataFrame 的纯函数,网络在测试里用注入假 `akshare` 模块替代,
  17 个测试文件 0 次真实请求。

## 2. 模块地图

| 模块 | 职责 |
|---|---|
| `data/akshare_provider.py` | 行情、财务、估值、全市场快照/横截面、股票列表;多源回退与归一化 |
| `analysis/fundamentals.py` | 基础比率(净利率 / roe_simple / 资产负债率)、营收环比增速 |
| `analysis/screening.py` | 硬门槛筛选(阈值小数口径,NaN 永不通过) |
| `analysis/ttm.py` | 累计财报 → 单季拆分、TTM、同比 / 环比 |
| `analysis/valuation.py` | 估值指标的历史分位(PE/PB/dv_ttm) |
| `analysis/factors.py` | z-score 标准化、行业中性化、多因子加权打分 |
| `analysis/technical.py` | 日线技术指标:sma / rsi / atr / 量比 / 前高 |
| `strategy/breakout.py` | 短线动量突破:两段漏斗(快照粗筛 → 日线精确认)、退出规则 |
| `strategy/signals.py` | 信号日志落盘与纸面跟踪(scan --record → track) |
| `backtest/engine.py` | 信号驱动的通用回测引擎,A 股摩擦约束的唯一出处 |
| `backtest/moving_average.py` | 双均线示例策略(独立实现,口径与 engine 一致) |
| `portfolio/tracker.py` | 持仓快照、风险指标与收益归因 |
| `portfolio/ledger.py` | 实盘台账:现金 / 持仓 / 成交流水,JSON 持久化(gitignore) |
| `portfolio/planner.py` | 每日决策计划:止损止盈卖出建议 + 候选买入排序 |
| `cli.py` | Typer 入口:参数解析 + 渲染,业务逻辑一律下沉 |
| `web/api.py` | FastAPI:把同一批函数暴露为 /api 路由;`web/`(React)只调 API |

## 3. 数据契约(层间接口即 DataFrame 列集)

模块之间不传对象、不共享状态,只传带约定列的 DataFrame:

- **日线** `_DAILY_COLUMNS`:date / open / close / high / low / volume(手) /
  amount / change_pct(%) / turnover_rate(%)。
- **财务** `_FINANCIAL_COLUMNS`:symbol / report_period(YYYY-MM-DD) /
  report_type / revenue / net_profit / total_assets / total_equity / total_liabilities。
  `report_period` 归一化为纯日期字符串,是跨源连接键。
- **估值** `_VALUATION_COLUMNS`:date / pe_ttm / pb / dv_ttm(% 股息率,
  推导失败时省略该列)。
- **横截面**:earnings_cross_section 每股一行,含 eps / *_yoy / *_qoq / bps /
  roe 以及 `announcement_date`(前视校验用);market_snapshot 为当日快照。
- **信号日志**(scan --record 追加):scan_date + 榜单列,track 消费。
- **比率口径**:全项目小数(0.15 = 15%);百分数只出现在行情列
  (change_pct / turnover_rate / dv_ttm)——这是唯一的双口径处,列名即口径。

未来若建规范数据集,应统一带 symbol / trade_date / report_period /
announcement_date / source / retrieved_at / adjustment 元数据列(见
`docs/DATABASE_VALIDATION.md` 的设计展开)。

## 4. 数据层:多源回退与降级

免费行情源对同一 IP 限流严厉,单源即单点。Provider 内每条链按优先级逐个
尝试,**任一源异常或返回空都记录并切换下一源;全部失败时抛出聚合各源错误
的 RuntimeError**,便于区分网络问题与接口变更:

| 数据 | 回退链 | 归一化要点 |
|---|---|---|
| 日线 | 东财 → 腾讯 → 新浪 | 列名;成交量股→手;换手率小数→百分数 |
| 财务报表 | 东财三表 → 新浪两表 | 报告日紧凑格式→YYYY-MM-DD;report_type 推导;归母口径优先 |
| 估值历史 | 东财 stock_value_em → 百度分指标 | 百度按指标外连接合并;历史较短 |
| 股息率 dv_ttm | 分红明细:东财 → 新浪;价格走日线链 | 每10股÷10;**必须不复权收盘价**;失败静默省略列(见 DESIGN.md 第三篇) |
| 股票列表 / 快照 / 横截面 | 东财单源(无可替代) | "-" 转 NaN;代码补零 |
| 全市场股票列表缓存 | 本地 CSV + 新鲜度(max-age-days) | 降低重复大请求 |

`daily_history` 的 `adjust` 参数(默认 "qfq")把复权模式提为调用方显式意图,
股息率推导传 `""` 取真实历史价。

## 5. 执行层:摩擦模型唯一出处

`backtest/engine.simulate` 是所有 0/1 目标仓位策略共用的执行语义:
收盘后出信号、次日成交(T+1)、停牌(volume=0)冻结持仓、涨停禁买 / 跌停禁卖
(阈值按代码段推断,可覆盖)、佣金+滑点双边、印花税单边。
`moving_average` 保持独立实现但口径一致;`strategy/breakout` 直接喂引擎。
**新增策略只写信号,不复制摩擦逻辑**——回测可比性的根基。

## 6. 研究闭环:从榜单到台账

```text
cross-section(横截面取数) → rank(因子排名) → screen/growth/valuation(单票体检)
        │
scan(每日榜单) ──record──▶ 信号日志 ──▶ track(纸面胜率/均值)
        │                                  ▲
        └────── replay(全约束历史回放) ───┴── 同一规则,两种验证
plan(台账+最新价 → 买卖建议) ──人工成交──▶ ledger(成交流水) ──▶ portfolio(归因/风险)
```

- **规则一致性**:scan / track / replay 共享 `breakout` 的信号与退出函数及默认
  参数,"榜单规则 = 回放规则";track 是单笔净收益的纸面统计(不复现停牌/
  涨跌停阻断,真实成交只会更差),replay 才是带全部约束的历史回测。
- **偏差纪律**:回测只用模拟日可获得的信息——`announcement_date` 用于校验
  财报前视,信号从"当天起只跟踪自己发布过的记录"(point-in-time),
  退市与幸存者偏差尚未建模(README 研究原则已声明)。
- 台账状态持久化为 JSON,目录在 gitignore 内,个人持仓不入库。

## 7. 接口层

- **CLI**(`quant`):参数解析 + 双数据源约定(CSV / --symbol)+ rich 渲染;
  错误路径统一:数据失败 `[red]` 提示 + 退出码 1,参数错误 BadParameter + 2,
  shell 可编排。
- **Web**:`quant serve` 起 FastAPI(需要 web extra),路由与 CLI 命令一一对应;
  React 工作台(`web/`,Vite)只消费 `/api`,构建产物在 `web/dist`。
  Web 层禁止出现业务逻辑,发现重复即下沉 analysis/engine。

## 8. 已知边界与设计预留

- 退市/幸存者偏差、红利税、北交所细分类未覆盖;
- 本地数据库与历史数据验证体系处于设计阶段(`docs/DATABASE_VALIDATION.md`);
- 策略注册表 / regime 过滤 / AI 信号为设计稿(`docs/DESIGN.md` 第一、二篇);
- ledger/planner 模块已实现并有测试,CLI 命令接线尚未提供。
