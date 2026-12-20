# 设计说明

> 本文整合三份设计,按"观点 → 执行 → 数据细节"的顺序分三篇:
>
> - **第一篇 策略抽象接口**:买卖观点的可插拔来源(算法/历史数据/AI/新闻/美股);
> - **第二篇 实盘台账与每日决策计划**:现金与持仓记录、风控与执行、成交回填;
> - **第三篇 股息率 TTM 在线推导**:dv_ttm 数据口径与实现细节。
>
> 本地数据库与策略历史验证的设计见 `docs/DATABASE_VALIDATION.md`。
> 本版已吸收两轮外部评审:新增决策审计(DecisionResult)、三维评分、
> 市场环境风险预算、批次持仓与交易日历、组合级风控、费用口径修正、
> 四种运行模式与 MVP 优先的开发顺序。

## 实施顺序总览:五阶段与 MVP

核心判断(采纳评审):**不做"每天推荐几只股票的工具",做"能持续验证
投资决策正确性的系统"**。先让一个简单策略形成完整闭环,再增加复杂策略;
真实资金入场前,核心策略必须经历一段完整的模拟实盘验证。

| 阶段 | 内容 | 验收 |
|---|---|---|
| **一 数据与基础选股** | DATABASE_VALIDATION M1(**已落地**:Store/ingest/CLI/Web);股票列表与快照逐日归档;质量/估值/动量因子与横截面排名;point-in-time 约束 | 每天能稳定生成一份 A 股候选排名 |
| **二 策略接口与历史回测** | S1 接口拆分(Strategy/Context/Advice/DecisionResult + registry);FactorRankStrategy;RiskOverlay;Planner;M2 组合回放与基准对比 | 一套策略可在历史数据中完整模拟买卖,同参数结果可复现 |
| **三 台账与模拟实盘** | ledger 加固(批次/费用口径/交易日历/原子写);组合级风控;每日计划;**paper 模式 + shadow 跟踪**连续运行 | 每个交易日生成计划、记录(模拟)成交、追踪收益 |
| **四 策略与信息源扩展** | momentum/breakout/high_dividend;news/overseas adapter;ai_model(辅助研究定位);composite | 不同策略可独立运行、比较与组合 |
| **五 投资分析平台** | analytics/attribution、benchmark 模块、决策解释、Web 完整页签、风险监控 | 形成完整的个人 A 股研究与决策平台 |
| 独立推进 | 第三篇 dv_ttm 已实现且有测试锚定,随时可作估值因子增强 | — |

说明:ledger/planner 领域层已有初版实现(见第二篇 §10),阶段三在其上
加固而非重写;阶段一、二期间它已可用于手工 CSV 闭环。

### MVP:FreedomQuant 1.0

初始目标:**10 万元模拟资金(paper 模式),每个交易日生成一份投资决策计划**。

- [ ] 全 A 股票基础信息与历史日线入库
- [ ] 财务数据与 PE/PB(快照逐日归档)
- [ ] ROE/成长性/估值/动量因子与综合评分排名
- [ ] 选出最多 5 只,按 10 万模拟资金计算买卖计划
- [ ] 止损/止盈/仓位限制生效
- [ ] 每日决策(含审计)与模拟成交留痕
- [ ] 收益率/最大回撤/基准超额统计

暂不做:AI 自动选股、新闻语义分析、美股映射、自动交易、复杂多策略组合。

### 立即修正项(已完成 ✅)

1. **已实现盈亏漏算买入费用(已修复)**:原 `ledger.record_fill` 的
   `realized_pnl = (卖价−成本价)×股数 − 卖出费用`,买入费用未扣,
   与真实资金变化不符(例:买 1000 股@10 费 5 元,卖@11 费 10 元,
   原算 990,实际净赚 985)。已按买入费用随持仓累计、卖出按股数占比
   分摊的口径修正,测试锚定 985 例与部分卖出分摊;
2. **槽位不变式测试锚定(已完成)**:实现只按"当日可执行清仓(shares>0)"
   释放槽位,T+1 锁定的止损股不释放——`test_planner.py::
   test_t1_locked_exit_does_not_release_slot` 已钉死(第二篇 §4.1)。

---

## 第一篇 策略抽象接口(Strategy Interface)

> 目标:把"怎么决定买卖"抽象成**可插拔的接口**。实现可以是写死的
> 规则算法、基于历史数据的因子模型、AI 模型给出的研究观点、
> 某条新闻事件的解读、美股隔夜行情的映射,或它们的组合。
> 本篇定义接口契约、分层边界、各类策略的接入形态与**可验证性**。

### 1. 分层:观点 → 审核 → 执行,全程可审计

核心决策:**策略只给观点,风控负责审核,执行层管落地;
策略的建议 ≠ 系统最终的交易决定**。

```
┌─ Strategy(观点层,可插拔)──────────────────────────┐
│ 输入 Context:台账只读快照 + point-in-time 数据 + 当日外部信息 │
│ 输出 Advice:买卖"意图与强度",不含股数、不动现金          │
└──────────────────────┬───────────────────────┘
                       ▼
┌─ RiskOverlay(风控层,固定,对所有策略一视同仁)────────┐
│ 输入:Advice + 台账 + MarketRegime 风险预算               │
│ 逐项审核:止损/止盈、黑名单、单票/行业/总仓位、流动性…      │
│ 输出:DecisionResult(通过/否决 + 每条理由,可审计)        │
└──────────────────────┬───────────────────────┘
                       ▼
┌─ Planner(执行层,固定)────────────────────────────┐
│ 槽位与预算分配、整手取整、T+1 可卖、费用估算 → plan(可执行建议)│
└──────────────────────┬───────────────────────┘
                       ▼
        用户人工下单 → ledger.record_fill 回填台账
```

这样分层的理由:

- **换策略不换下游**:无论观点来自因子、AI 还是新闻,都落在同一个
  Advice 结构上,plan/validate/复盘/Web 全部复用;
- **安全边界清晰**:AI/新闻是"建议来源",永远越不过风控与 A 股硬约束;
- **回测即实盘**:四种运行模式(研究/回测/模拟实盘/实盘,见
  DATABASE_VALIDATION §5.5)共用同一条链路,不分叉;
- **决策可解释**:例如 AI 建议买茅台、因子排名靠前、新闻提示负面、
  风控发现消费行业敞口已高——最终 DecisionResult 能回答
  "为什么买/不买/卖,是哪条规则否决了哪个策略"。复盘时不仅看到
  推荐了什么,还看到**为什么没买某只股票**。

### 2. 接口契约

#### 2.1 Strategy 协议

```python
class Strategy(Protocol):
    name: str                      # 注册名,如 "factor_rank" / "ai_model"
    params: dict                   # 全部参数,进 plans/backtest_runs 留痕

    def evaluate(self, ctx: Context) -> Advice: ...
```

#### 2.2 Context — 策略能看到什么(只读)

| 字段 | 内容 | 备注 |
|---|---|---|
| `day` | 决策日 YYYY-MM-DD | 历史回放时为回放日 |
| `ledger` | 现金、持仓批次(symbol/shares/cost_price/available) | 只读视图,策略不得改账 |
| `data` | Store 的 point-in-time 视图:`prices(≤day)`、`earnings_asof(day)`、`snapshot(day)` | DATABASE_VALIDATION §4 的原语,**天然防未来函数** |
| `external` | 当日外部信息:新闻事件、美股隔夜收盘、AI 观点等 | 由 adapter 取数并归档后注入,策略不自行发网络请求 |
| `regime` | MarketRegime 当日判断(§3.5) | 供策略参考;风险预算由风控层强制执行 |
| `params` | 策略参数 | 来自 CLI/配置,冻结后哈希留痕 |

关键约束:**策略的全部输入都经过 Context**。禁止策略内部私拉数据
——否则历史回放时无法复现"当时它看到了什么",验证就失去意义。

#### 2.3 Advice — 策略输出什么(统一 schema)

```json
{
  "day": "2026-12-14",
  "exits":  [{"symbol": "600031", "reason": "新闻:立案调查", "urgency": "high"}],
  "entries": [
    {"symbol": "600519", "score": 1.8, "confidence": 0.7,
     "opinion": "positive", "risk_factors": ["估值处于历史较高区间"],
     "reason": "三维评分第1"}
  ],
  "meta": {
    "strategy": "composite", "params": {...},
    "inputs_hash": "…",
    "raw": {...},
    "error": null
  }
}
```

(meta 注释:`inputs_hash` 为 Context 摘要哈希,锚定可复现性;
`raw` 存 AI 原始响应/新闻原文等供审计;`error` 失败降级时填原因。)

语义约定:

- `exits` 是**清仓意图**(卖多少股由执行层按 T+1 可卖决定);
  `urgency=high` 表示建议次日开盘优先处理;
- `entries` 按 `score` 降序即买入优先级;`confidence`(0–1,可选)
  供执行层做仓位倾斜(默认不用,等额分槽);
- **禁止输出目标价/预期收益**(如 `target_price`、`expected_return`)
  ——此类预测无法建立可靠统计基础;AI 类只允许 `opinion`
  (positive/neutral/negative)+ `confidence` + `risk_factors` 定性观点,
  最终评分与仓位由经过验证的规则决定;
- **不含股数、价格、现金操作**——那些是执行层的职责;
- 任何策略(含 AI)输出都要过 schema 校验:非法 symbol、超范围
  confidence、未知字段 → 拒收该条并记入 meta,不中断整体流程。

#### 2.4 DecisionResult — 风控审核结果(决策审计,新增)

Advice 与 plan 之间必须有明确的审核留痕:

```json
{
  "advice": {...},
  "risk_decisions": [
    {"symbol": "600519", "check": "industry_cap", "passed": false,
     "detail": "消费行业敞口 38% > 上限 30%"}
  ],
  "approved_entries": [...], "approved_exits": [...],
  "rejected_entries": [...], "rejection_reasons": {...},
  "regime": {"regime": "bearish", "position_limit": 0.4},
  "plan": {...}
}
```

- 每条否决必须带规则名与量化理由,人可读、SQL 可查;
- DecisionResult 整体写入 plans 表的 `decision_json`
  (DATABASE_VALIDATION §3.5),是复盘"策略在哪个环节出问题"的原始依据;
- Web 计划页展示"决策说明"块:策略观点 → 风控逐项 → 执行计划 → 结论。

#### 2.5 失败与降级契约

- 策略内部失败(LLM 超时、新闻源断连)→ 返回**空 Advice + meta.error**;
- 执行层收到空 Advice 时退化为"当日只做风控退出,不新增买入";
- 风控层永不降级:止损止盈、黑名单、T+1、现金约束无条件生效。

### 3. 内置策略形态

原则(采纳评审):**不是策略越多越好**。先解决"哪些公司值得投资、
当前价格是否合理、什么时候买卖"三个问题,把可靠的传统量化基础做扎实,
再扩展信息源。

| 注册名 | 观点来源 | 定位 | 历史可回放性 |
|---|---|---|---|
| `factor_rank` | 三维评分(§3.1) | **核心策略,优先完善** | ✅ 完全 |
| `breakout` | 规则算法(复用 strategy.breakout) | 第二阶段 | ✅ 完全 |
| `momentum` | 库内动量/均线趋势 | 第二阶段 | ✅ 完全 |
| `high_dividend` | 股息+质量(§3.4) | 第二阶段 | ✅ 完全(依赖分红归档) |
| `overseas` | 美股隔夜 → 行业倾斜 | 后续增加 | ⚠️ 映射规则须先冻结 |
| `news_event` | 新闻事件 | 后续增加 | ⚠️ 仅归档积累期之后 |
| `ai_model` | AI **辅助研究**(§3.3) | 暂不作为核心 | ❌ 历史回放无效(§5) |
| `composite` | 加权投票/一票否决 | 基础策略成熟后增加 | 取决于最弱一环 |

#### 3.1 factor_rank — 三维评分(核心策略的结构化升级)

单纯按 PE/PB 或 ROE 排名,容易选出"表面便宜、经营持续恶化"的公司。
第一版把打分拆成三个维度,分别评分后加权:

| 维度 | 回答的问题 | 因子(初始集) |
|---|---|---|
| **质量 quality** | 什么公司值得投资 | ROE、净利润/营收增速、经营现金流、资产负债率、毛利率 |
| **估值 valuation** | 当前价格是否有吸引力 | PE/PB、股息率 TTM、历史估值分位、行业相对比较 |
| **时机 timing** | 什么时候买合适 | 均线趋势、动量、成交量变化、波动率 |

```
total_score = 0.40 × quality + 0.35 × valuation + 0.25 × timing
```

- 各维度内部仍是横截面 z-score 加权(复用 `composite_score`,
  可选行业中性化),维度分再线性合成;
- **0.40/0.35/0.25 只是初始研究参数,不代表已验证有效**——
  必须经历史回测 + 样本外 + 影子验证,权重进 params 留痕;
- timing 维度数据来自日线(可补历史);valuation 的历史分位依赖
  快照归档,归档期之前降级为纯财务+价格因子(诚实标注)。

#### 3.2 breakout / momentum — 数据类技术策略

复用现有 `strategy.breakout` 信号规则与库内日线,转为 entries;
与 factor_rank 共用同一风控与执行,用于对比"选股"与"择时"两类逻辑。

#### 3.3 ai_model — AI 辅助研究适配器(定位收窄)

AI 做**研究信息**,不做价格预测:

- 读财报提取经营变化;分析公告识别重大风险;读新闻识别利好利空;
  解释因子评分与策略冲突;定性分析;发现量化指标表达不了的风险;
- 输出限定为 `opinion/confidence/risk_factors/reason`(§2.3),
  **禁止 target_price/expected_return**;评分与仓位仍由规则决定;
- 输入组装:台账摘要 + 候选 Top N + 当日新闻/美股概览,全部来自
  Context(已归档);temperature 默认 0,结构化输出,解析失败重试
  一次后降级空 Advice;
- 审计留痕:prompt/response/model/token 全量写 advice 表;
- 成本与时限:单次超时(默认 30s)与每日调用预算;confidence 上限
  可配(如 ≤0.6),风控可否决任何 AI 建议。

#### 3.4 high_dividend — 高股息策略(股息必须结合质量)

股息率不能单独成为买入信号:8% 股息率 + 经营现金流持续为负,
可能是不可持续分红;4% + 现金流稳定 + 分红持续增长可能更好。
因子集:`dividend_yield + dividend_stability(近三年)+ payout_ratio
+ operating_cashflow + debt_ratio`,数据口径见第三篇 §8。

#### 3.5 market_regime — 市场环境(风险预算输入,非选股策略)

A 股牛熊/轮动/风险偏好变化明显,同一选股策略在不同环境下表现迥异。
增加独立评估器:

```python
market_regime.evaluate(ctx) -> MarketState
# {"regime": "bearish", "risk_level": "high",
#  "position_limit": 0.4, "cash_reserve": 0.6}
```

- v1 用简单可验证规则:宽基指数均线趋势 + 波动率 + 回撤分档
  (牛市/熊市/震荡/高波动),不用 AI;
- **不代替个股策略,只影响整体风险预算**:熊市里选出五只好股票,
  也不意味着必须满仓;position_limit/cash_reserve 由 RiskOverlay
  强制执行,策略只能看到 regime 作参考;
- regime 判断本身进 DecisionResult 留痕,历史回放逐日重算(只用
  ≤T 的指数数据),规则参数冻结后才允许回测。

#### 3.6 news_event / overseas — 外部信息适配器

- news:adapter 定时抓取(财联社/东财公告/RSS)落 external_events 表
  (标题/摘要/来源/**发布时间戳**/关联 symbol);**先关键词规则跑通**
  (立案/减持/中标/超预期…),再上 LLM 语义打分(复用 ai_model 留痕);
  回放只允许 `published_at ≤ 决策时点` 的事件;
- overseas:开盘前取美股三大指数/行业 ETF/中概 ADR 隔夜收盘,映射为
  行业倾斜分,只调 score 不直接下单;映射表是参数,**先冻结再回测**,
  否则本身就是过拟合。

#### 3.7 composite — 组合策略

子策略各自 evaluate,entries 按 `Σ wᵢ × scoreᵢ` 融合,exits 取并集;
支持一票否决(news 对某票 high urgency exit 时,其他策略的 entry 作废);
权重进 params。推荐形态:**算法打底 + AI/新闻做增量修正**。

### 4. 注册与配置

```python
# strategy/registry.py(设计)
register("factor_rank", FactorRankStrategy)
get_strategy(name, params) -> Strategy      # CLI/API/回放统一入口
```

```bash
quant plan --from-db --strategy composite \
    --param quality.weight=0.4 --param ai.confidence_cap=0.6
quant validate --strategy momentum --start 20200101 --end 20251231
quant strategy list                          # 已注册策略与参数说明
```

- 参数可写 YAML:`configs/strategy_*.yaml` 与 **`configs/risk.yaml`**
  (风控阈值独立配置,不随策略变动),整份文件哈希进 plans/runs 留痕;
- 第三方扩展:后续支持 Python entry-point 注册,不动核心代码。

### 5. 可验证性矩阵(诚实声明,最重要的表)

| 策略类型 | 历史回放 | 原因与替代验证方式 |
|---|---|---|
| 规则/因子/动量/高股息 | ✅ 可信 | 输入数据可补历史,point-in-time 过滤后无前视 |
| overseas | ⚠️ 有条件 | 美股历史可补;映射规则若是看着历史定的,本身就是过拟合 |
| news_event | ⚠️ 有限 | 免费新闻源无完整历史;只能回放归档期之后 |
| **ai_model** | ❌ **基本无效** | LLM 训练语料包含"未来",即使 RAG 只喂当日归档数据,模型自身知识仍污染判断。**唯一可信的验证是前向影子运行** |
| composite | 取最弱一环 | 含 AI 子策略即整体只能前向验证 |

**前向影子运行(shadow tracking)**:AI/新闻类策略每日照常产出
**完整 Advice** 并归档(advice 表,含 raw 与 inputs_hash),但先不
真金执行;用 track 同款口径统计"它建议的组合"的胜率与超额,
独立模块化(见 DATABASE_VALIDATION §5.5)。`quant validate` 对
`ai_model` 直接拒绝历史回放并提示改用 shadow,防止自欺。
影子期同时记录"建议价 vs 次日实际可成交价",量化执行率与滑点。
**真实资金入场前,核心策略至少经历一段完整的模拟实盘验证。**

### 6. 与其他部分的衔接

- **第二篇(台账与计划)**:`generate_plan` 定位为"风控+执行层";
  内置打分升级为 factor_rank 三维评分,止损止盈上收为风控层;
  新增 DecisionResult 审计与组合级风控;现有实现保持兼容封装;
- **DATABASE_VALIDATION.md**:advice/external_events/plans(含
  decision_json)留痕;组合回放调 `Strategy.evaluate`;四种运行
  模式与 shadow 模块见其 §5.5。

### 7. 分期与测试(对齐五阶段)

- **S1(阶段二)接口落地**:Protocol/Context/Advice/DecisionResult
  + registry;把现 `generate_plan` 拆为 factor_rank + RiskOverlay
  + Planner,行为与拆分前逐字段一致(回归测试锚定);
- **S2(阶段二/四)数据类策略**:factor_rank 三维化、momentum、
  breakout、high_dividend,历史回放打通;
- **S3(阶段四)外部信息**:external_events + news/overseas adapter;
- **S4(阶段四)AI 与组合**:ai_model(辅助研究定位)、composite;
- market_regime 随 S1 落地 v1 规则版,参数冻结后纳入回放。

测试要点:Advice/DecisionResult schema 校验拒收非法条目;禁止
target_price 字段;失败降级空 Advice;风控否决优先于任何策略输出;
同 Context 同 params 重放一致(AI 类以归档 response 重放);
regime 只用 ≤T 数据;留痕完整性。

### 8. 实施状态

- [x] 本设计文档(含评审修订)
- [x] S1 策略模块层落地:`strategy/base.py`(Advice schema 校验 +
      Strategy 协议 + registry)、`strategy/context.py`(PIT 只读 Context,
      可预载价格面板)、`backtest/portfolio.py`(组合回放,T+1 次日开盘
      撮合 + 整手/费用/止损止盈/涨跌停停牌)、`backtest/metrics.py`(统一
      指标);CLI `strategy list/evaluate/compare` + Web「策略评估」页签
- [x] S2 数据类策略模块:factor_rank / momentum / ma_cross(每个策略一个
      模块,经 register 注册;breakout 保留为短线扫描专用)
- [ ] S1 余项:DecisionResult 风控审计、regime v1、generate_plan 拆分兼容封装
- [ ] S2 余项:factor_rank 三维评分、high_dividend
- [ ] S3 外部信息 adapter
- [ ] S4 AI 与组合策略

> 策略模块的开发与评估流程见 `docs/STRATEGY_GUIDE.md`。

---

## 第二篇 实盘台账与每日决策计划(account / plan)

> 目标场景:手里有 10 万元现金(初期为 paper 模拟资金),每天对 A 股
> 做一次评估,系统给出"可以买什么、该卖什么"的**建议**;实际成交由
> 用户手动录入;收盘后复盘调参。买卖观点来自可插拔策略接口(第一篇);
> 本篇的 planner 定位为"风控 + 执行层"。

### 1. 背景与总体思路

项目已有"研究侧"能力:横截面取数、多因子打分、组合快照、信号跟踪。
缺的是"实盘侧"三件事:**账本**(现金/持仓/成本/流水)、**每日计划**
(今天买卖什么、各多少股)、**成交回填**(券商 App 下单后录回系统)。

设计原则:

- **建议与执行分离**:系统只产出 plan,绝不自动下单;成交永远由
  用户手动录入,以真实成交为准,避免纸面持仓与真实账户漂移;
- **状态本地化**:台账默认 `data/processed/ledger.json`(已 gitignore);
  涉及真实资金,可靠性机制见 §3.2,正式版迁 SQLite;
- **A 股约束两侧生效**:整手、T+1、佣金、印花税在录入与计划两侧
  同时校验,保证"建议可执行、录入可校验"。

每日闭环:

```
quant cross-section / rank        (准备候选横截面)
        ▼
quant plan --from-db              ← 读取 ledger.json + MarketRegime
        │  输出:DecisionResult(审计) + 卖出/买入建议 + 预估现金变动
        ▼
用户在券商 App 实际下单(可只执行部分建议;paper 模式则模拟成交)
        ▼
quant account fill buy/sell ...   → 更新台账
        ▼
收盘复盘:account show / history + shadow evaluate,
对照"建议 vs 成交 vs 收益",调整参数,次日重复
```

### 2. 模块划分

| 层 | 文件 | 职责 |
|---|---|---|
| 领域层 | `portfolio/ledger.py` | 台账模型、批次持仓、成交校验、费用、持久化 |
| 领域层 | `data/calendar.py`(新) | 交易日历:is_trading_day / next_trading_day / is_sellable |
| 观点层 | `strategy/`(第一篇) | 可插拔策略 → Advice;market_regime → 风险预算 |
| 风控层 | `risk/overlay.py`(新) | 逐项审核 Advice → DecisionResult;组合级风控 |
| 执行层 | `portfolio/planner.py` | DecisionResult + 台账 → 可执行建议(股数/预算/T+1) |
| 分析层 | `portfolio/analytics.py`、`attribution.py`(阶段五) | 资产/回撤/行业分布;收益归因(扩展现有 tracker) |
| 验证层 | `shadow/`(DATABASE_VALIDATION §5.5) | 影子跟踪与评估 |
| CLI | `cli.py` | `quant account` / `plan` / `shadow` |
| API | `web/api.py` | `/api/account*`、`/api/plan`(含 decision) |
| Web | `tabs/AccountTab.jsx` | 开户、持仓、录入成交、计划与决策说明 |

领域层不依赖 Typer/FastAPI;CLI/API 只做参数解析、错误映射与展示。
模块随阶段落地逐步创建,不一次性铺开(目标结构见附录)。

### 3. 数据模型:台账

#### 3.1 持仓批次与三种成本口径(评审修正)

持仓从"总股数+均价"升级为**批次(lots)管理**,精确区分可卖与成本:

```json
{
  "schema_version": 2,
  "cash": 89995.0,
  "positions": [
    {"symbol": "600031", "lots": [
      {"buy_date": "2026-12-11", "shares": 1000, "cost_price": 10.0, "buy_fee": 5.0},
      {"buy_date": "2026-12-14", "shares": 500,  "cost_price": 10.5, "buy_fee": 5.0}
    ]}
  ],
  "transactions": [...]
}
```

- 批次按买入日记录;`available_shares` 由交易日历推导
  (`buy_date` 的下一交易日才可卖),不再存冗余字段;
- 部分卖出按 **FIFO** 消耗批次,买入费用按卖出股数占比分摊;
- **三种成本口径,分开保存、分开使用**:

| 口径 | 计算 | 用途 |
|---|---|---|
| 持仓价格成本 | 不含费用的加权均价 | 展示、与券商对价 |
| 持仓实际成本 | 买入金额 + 买入费用 | 资金一致性 |
| **已实现净利润** | 卖出净额 − 对应批次买入金额 − 分摊买入费用 − 卖出费用 | 绩效统计 |

例:买 1000 股@10(费 5),卖 1000 股@11(费 10)→ 净利润
`11000−10000−5−10 = 985`。现实现算 990(漏买入费),列为立即修正项。
流水继续 append-only,每笔含 `cash_after`;卖出记 `realized_pnl`
(新口径)与 `fee_breakdown`;持仓清零移除,流水永不删除。

#### 3.2 持久化可靠性(真实资金要求)

JSON 第一版必须补齐:

1. 写入前备份(`ledger.json.bak`,保留最近 N 份);
2. **临时文件写入 + 原子替换**(os.replace),杜绝半截文件;
3. `schema_version` 字段 + 迁移函数;
4. 文件锁(fcntl/portalocker),避免 CLI 与 API 并发写;
5. 启动时校验:结构合法 + **资金一致性**(现金 + 流水净额可对账);
6. 定期导出流水 CSV 备份。

演进:**JSON(第一版)→ SQLite(正式实盘版,与行情库同库不同表,
账户/批次/流水天然需要关系与历史追溯)→ PostgreSQL(未来多用户
再说)**。迁移时 JSON 导出导入工具保留。

#### 3.3 A 股约束(录入时强制校验)

| 规则 | 实现 |
|---|---|
| 代码格式 | 6 位数字字符串 |
| 买入整手 | 100 股整数倍(卖出不限,可卖零股) |
| **T+1(交易日历)** | `is_sellable(buy_date, today)`:buy_date 的**下一交易日**起可卖;日历模块基于交易所日历(akshare `tool_trade_date_hist_sina`,本地缓存),正确处理周末/春节/调休。v1 自然日近似仅作为日历不可用时的降级,并显式告警 |
| 现金充足 | 买入 `成交额+费用 ≤ cash` |
| 持仓充足 | 卖出股数 ≤ 批次可卖合计 |
| 佣金 | `max(5 元, 成交额 × 0.00025)` |
| 印花税 | 卖出单边 `成交额 × 0.0005` |
| 过户费 | 约成交额十万分之一,双向;暂并入 `--fee`,后续显式参数 |

费用默认估算,`--fee` 覆盖为券商实际扣费。校验失败抛 `ValueError`
(CLI → BadParameter,API → 400),**先校验后落账,失败零状态变更**。

### 4. 风控与执行层(generate_plan)

分层定位(第一篇 §1):观点来自 `Strategy.evaluate`;风控审核产出
DecisionResult;本节规则**对所有策略统一生效**,AI/新闻越不过。
当前实现把默认策略内联在 `generate_plan` 中作为兼容封装,拆分后
签名对外不变。

#### 4.1 持仓状态机与槽位不变式(评审修正)

持仓四种状态:**继续持有 / 有退出意图但未卖出 / 当日买入锁定 /
已实际清仓**。槽位规则:

- 只有**当日可执行的清仓建议(shares>0)**才释放槽位;
  T+1 锁定的止损股仍占槽位(现实现已如此,补测试钉死);
- 硬约束:`实际持仓数 + 计划新增数 ≤ max_positions`,
  含不可立即执行的退出时,不得把对应槽位提前分给新股票;
- 已实现清仓以 `record_fill` 为准,计划只是预期。

#### 4.2 卖出建议(先卖后买,回款计入预算)

止损/止盈属风控层,与策略无关;策略 exits 与风控退出取并集。
按最新价算 `pnl_pct`(复用 portfolio_snapshot,价格成本口径):

1. `pnl_pct ≤ −stop_loss`(默认 −8%)→ 止损清仓;
2. `pnl_pct ≥ take_profit`(默认 +20%)→ 止盈清仓;
3. **评分偏弱(可选,`quality_sell_pct`)**:持仓与买入候选用同一套因子
   权重打分,排名落入后 X 比例(如 0.5 = 后 50%)提示换仓;持仓不在
   横截面内或因子缺失(score 为 NaN)时无法评判,跳过;
4. T+1 锁定:列出建议但 `shares=0`,注明锁定,**不释放槽位**;
5. 建议股数 = 可卖批次合计;预估回款 = 成交额 − 卖出费用。

#### 4.3 组合级风控(新增,分档落地)

| 风控项 | 用途 | 落地档 |
|---|---|---|
| 单票最大仓位 | 防单票集中(默认 ≤25%) | v1 |
| **单行业最大仓位** | 五只票全在半导体 ≠ 分散(默认 ≤35%) | v1 |
| 总仓位上限 | 由 market_regime 的 position_limit/cash_reserve 决定 | v1 |
| ST/退市风险/停牌/涨跌停黑名单 | 特殊风险过滤,回测与实盘同口径 | v1(数据依赖快照归档) |
| 流动性下限 | 近 20 日日均成交额低于阈值不可买(如 <5000 万) | v1 |
| 账户回撤降档 | 净值回撤超阈值 → 降总仓位/暂停新增 | v2 |
| 单日换手率上限 | 防频繁交易 | v2 |
| 连续亏损限制 | 连亏 N 笔 → 暂停新增,人工复盘后恢复 | v2 |

每项审核结果(通过/否决+理由)进 DecisionResult;阈值全部在
`configs/risk.yaml`,不随策略参数漂移。

#### 4.4 买入建议

1. 槽位按 §4.1 不变式计算;
2. 候选剔除已持有(当日将清仓的除外)与风控否决项;
3. 按 entries score 排序(默认 factor_rank 三维评分);
4. 每槽预算 `budget = (现金 + 预估回款) × 可用比例 / slots`
   (可用比例受 regime cash_reserve 约束),等额分配;
5. `股数 = ⌊budget / (价格×100)⌋ × 100`,一手买不起跳过看下一名;
6. 取满槽位为止;`est_cost = 成交额 + 买入费用`。

#### 4.5 执行时点与输出

- 计划于 **T 日收盘后**生成,参考价为 T 收盘价,但**执行建议默认
  T+1**(开盘或盘中限价);回测默认按 T+1 开盘价模拟成交
  (DATABASE_VALIDATION §5.1),杜绝"收盘看到信号按收盘成交"的前视;
- 输出:plan_day、snapshot、sells、buys、cash_before/after_estimate、
  slots、**decision(DecisionResult)**;
- 计划是纯函数:不写台账、不落盘;同输入同输出,便于改参重算对比。

### 5. CLI 设计

```bash
quant account init --cash 100000            # 开户(--force 覆盖)
quant account init --cash 100000 --state data/processed/paper.json   # paper 模拟账户
quant account show [--state ...]            # 现金/批次持仓/成本市值
quant account fill buy 600031 1000 10.0 [--date --fee --state]
quant account fill sell 600031 500 11.2 --date 2026-12-15
quant account history --limit 50            # 流水(含费用明细与已实现净利)
quant account adjust --symbol 600031 ...    # 分红送转调整(阶段三后期)

quant plan --from-db [--candidates CSV] [--strategy factor_rank] \
    [--param k=v ...] [--max-positions 5 --stop-loss 0.08 --take-profit 0.2] \
    [--sell-weak 0.5] [--state ...]         # 输出含决策说明

quant shadow run / show / history / evaluate   # 影子跟踪(DATABASE_VALIDATION §5.5)
```

- `--state` 隔离多账户;**paper 模式 = 独立 state 文件 + 模拟成交**,
  与实盘共用全部逻辑,仅资金来源不同;
- plan 无候选时只做持仓体检与卖出建议;有候选必须给权重或策略参数;
- 输出复用 `_print_table`:快照、卖出、买入三表 + 现金摘要 + 决策说明。

### 6. API 设计

| 方法/路径 | 请求体 | 说明 |
|---|---|---|
| `GET /api/account` | — | 现金 + 批次持仓 + 流水;未开户 → 404 |
| `POST /api/account/init` | `{cash, force?, state?}` | 开户;已存在未 force → 400 |
| `POST /api/account/fill` | `{side, symbol, shares, price, date?, fee?}` | 录入成交;校验失败 → 400 |
| `POST /api/plan` | `{prices?, candidates?, strategy?, params?, max_positions?, stop_loss?, take_profit?, state?}` | 生成计划,响应含 `decision`;台账缺失 → 404,列缺失/未知策略 → 400 |
| `POST /api/account/plan` | `{period?, weights?, max_positions?, stop_loss?, take_profit?, neutralize?, quality_sell_pct?, top?}` | 今日计划(真实数据):服务端自动读库内财务横截面 + 最新报价(优先收盘快照,无快照用全市场最新不复权日线兜底;持仓缺报价按单股最新日线兜底);行业取 `industry_asof` 最近非空值,仍缺失归入"未分类"桶;响应另含 `period/universe/top_candidates`;库无财务/报价 → 404 |

表格统一 `{"columns","rows"}` 协议;sells/buys/rejection_reasons 为
原生 JSON;台账路径模块级常量,测试 monkeypatch 隔离;
`ValueError → 400`,数据源错误 → 502/503。

### 7. Web 页面(AccountTab「实盘账户」)

1. **账户概览**:开户表单 / 现金·持仓·成本市值卡片 + 批次持仓表;
2. **录入成交**:side/代码/股数/价格/日期/费用表单,提交后刷新;
3. **今日计划**:一键生成,服务端自动读库内财务横截面 + 最新行情快照
   (`POST /api/account/plan`,不再加载示例数据);参数含报告期/因子
   权重/行业中性化/偏弱卖出比例;输出卖出/买入表 + 策略评分前 N +
   持仓快照;**决策说明块**(策略观点 → 风控逐项通过/否决 → 执行
   计划 → 结论)随 risk/overlay 落地;
4. **成交流水**:倒序 DataTable,含费用与已实现净利。

今日计划默认真实数据(库内横截面 + 快照);samples 端点仅供其他页签演示。

### 8. 边界、近似与不做的事

- **不做自动交易**:无券商接口,计划仅供人工参考,真实交易自担本金风险;
- **AI/新闻类不做历史回测**:只能前向影子验证(第一篇 §5);
- **不含盘中逻辑**:一天一计划,不做分钟级择时;
- **成交现实性分期**:v1 计划未校验涨跌停/停牌(以实际成交回填为准);
  阶段二回放侧先落地拦截与滑点,阶段三 Planner 同步接入
  `price_limit_pct`、volume==0、可选滑点;影子期实测
  "建议价 vs 次日可成交价"校准滑点;
- **T+1 用交易日历**(§3.3),自然日近似仅作降级并告警;
- **除权除息**:v1 手动调整;阶段三后期 `account adjust` 批量改
  cost_price/shares,plan 基于分红明细提示"近期除权",防止把
  除权跳空误判为止损;
- **成本口径**:价格成本不含费用(展示),净利润含双边费用(§3.1);
- **单一账户单一币种**:一个 state 一个人民币账户;多账户靠 --state,
  未来需要再引入账户 ID。

### 9. 测试计划

| 文件 | 覆盖 |
|---|---|
| `tests/test_ledger.py` | 费用(最低 5 元/印花税)、现金增减、**批次 FIFO 与费用分摊**、**已实现净利含双边费用(985 例)**、T+1 当日拒卖次日可卖、整手/现金/持仓校验、save/load 往返、**原子写/备份/schema_version/资金一致性校验** |
| `tests/test_calendar.py` | 周末/节假日/调休的 is_sellable;日历缓存与降级告警 |
| `tests/test_planner.py` | 止损/止盈触发、**评分偏弱卖出(含 T+1 锁定/因子缺失跳过)**、T+1 锁定 shares=0、**锁定股不释放槽位**、`实际+新增 ≤ max_positions` 不变式、行业/单票/总仓位否决与理由、regime 现金预留、整手取整、买不起跳过、剔除已持有、缺价报错 |
| `tests/test_risk.py` | DecisionResult 逐项留痕;否决优先于策略输出;risk.yaml 加载 |
| `tests/test_cli.py`(追加) | account/plan/shadow 参数解析、错误提示、--state 隔离 |
| `tests/test_web_api.py`(追加) | 端点正常流与 400/404,decision 字段存在 |

### 10. 实施状态

- [x] `portfolio/ledger.py`、`portfolio/planner.py` 初版(总股数模型)
- [x] **立即修正:realized_pnl 费用口径(§3.1)+ 槽位不变式测试**
- [x] 单元测试 `tests/test_ledger.py`、`tests/test_planner.py`(30 例)
- [x] CLI `account init/show/fill/history` 与 `plan`(--state 隔离)
- [x] API 四端点(/api/account*、/api/plan)与接口测试
- [x] Web AccountTab「实盘账户」页签 + README 工作流说明
- [x] 今日计划真实数据:`POST /api/account/plan` + 评分偏弱卖出
      (`quality_sell_pct`)+ CLI `plan --sell-weak` + 前端一键生成
- [ ] 批次持仓 + schema_version 迁移 + 原子写/备份/锁/一致性校验
- [ ] 交易日历模块与 T+1 切换
- [ ] risk/overlay.py(DecisionResult + 组合级风控 v1)+ risk.yaml
- [ ] factor_rank 三维评分接入(与第一篇 S1/S2 同步)
- [ ] CLI shadow(随 DATABASE_VALIDATION §5.5)
- [ ] paper 模式连续运行 + shadow 验证(阶段三验收)
- [ ] account adjust 与除权提示;台账迁 SQLite(正式实盘前)

---

## 第三篇 股息率 TTM(dv_ttm)在线推导

### 1. 背景

原方案直接取乐咕乐股单票估值接口 `stock_a_indicator_lg`(自带 dv_ttm 列),
该接口已被 akshare 1.20.x 移除,且其余免费源均不提供"按股票的股息率历史"
(东财/百度估值接口无此字段;`stock_a_gxl_lg` 只到市场级)。
因此改为**自算**:`估值序列 × 分红明细 × 不复权收盘价` 三者联立,
在 `AkShareProvider._add_dividend_yield` 中推导,契约列名与口径保持与乐咕一致。

### 2. 数学定义

对交易日 d:

```
dv_ttm(d) = Σ { DPS_i | d − 365 天 < 除权日ᵢ ≤ d } / close_raw(d) × 100
```

- **窗口为左开右闭** `(d−365, d]`:恰好在一年前当天除权的分红不计入
  (满一年才滚出),恰好今天除权的计入(除权后股价已不含该股息,收益率立即可见)。
- DPS = 每股现金分红(元,税前)。东财与新浪接口均按"每 10 股派 X 元"报价,
  统一 **÷10** 折算。
- 结果为百分数口径(1.5 即 1.5%),与旧乐咕列一致,`valuation_percentiles`
  对 dv_ttm 的解读方向是"分位越高越便宜"。

### 3. 数据源与清洗

| 环节 | 首选 | 回退 | 说明 |
|---|---|---|---|
| 分红明细 | 东财 `stock_fhps_detail_em` | 新浪 `stock_history_dividend_detail(indicator="分红")` | 取 `除权除息日` + `现金分红-现金分红比例` / `派息` 两列 |
| 收盘价 | 日线回退链(东财 → 腾讯 → 新浪) | — | **必须 `adjust=""` 不复权** |

清洗规则(`_cash_dividends`):

- 日期列 `to_datetime(errors="coerce")`、数值列 `to_numeric(errors="coerce")` 后 `dropna`:
  **未实施的分红预案没有除权除息日,天然被剔除**,无需解析"方案进度"字段。
- 同一除权日多条记录(如年度+中期权益分派撞日)`groupby(除权日).sum()` 合并。

**为什么必须不复权价**:前复权已把历史分红除权效应摊进价格(历史价被下调),
再除以未调整的分红金额相当于把分红扣两遍,股息率会被系统性低估;
后复权方向相反,同样错。收益率类"现金流 ÷ 价格"指标,分子分母必须同用真实发生值。

### 4. 实现算法(as-of 差分)

暴力法对每个交易日扫一遍分红列表是 O(N×M);实现采用**累计阶梯曲线差分**,O(N+M):

```python
cum  = dividends.sort_index().cumsum()                 # 累计分红阶梯线
curve = cum.reindex(cum.index.union(targets)).ffill()  # as-of 取值(见下方坑)
ttm  = curve.reindex(dates) - curve.reindex(dates - 365d)
yield = ttm / close × 100                              # numpy 按位置运算
```

三个实现坑,均有测试锚定:

1. **`reindex(method="ffill")` 在 pandas 3.0 已移除**(2.1 起弃用)。
   直觉迁移 `.reindex(目标).ffill()` 是**错的**:ffill 只在目标轴内前向传播,
   而交易日目标轴上原本没有非空值可继承,结果退化为全 NaN。
   正确姿势:先 reindex 到"源 ∪ 目标"的完整轴,ffill 后再回取目标标签。
2. **两条 as-of 曲线(今天 / 一年前)标签轴不同**,Series 减法会按索引外并、
   行数翻倍造成错位,必须 `to_numpy()` 按位置相减。
3. **dtype 泛化**:`pd.Series(...)` 构造后 `.index` 在类型 stub 中泛化为
   `Index[Any]`,日期减法与 `strftime` 需用显式 `pd.DatetimeIndex` 局部变量固化。

结果以 `YYYY-MM-DD` 字符串索引映射回估值 frame;估值日期在日线序列中缺失的
个别交易日,dv_ttm 为 NaN,`valuation_percentiles` 自动跳过。

### 5. 降级策略

股息率是**尽力而为的增强列**,不参与主链路成败判定:

- `_dividends`:两源各自独立 try/except,东财限流仍会尝试新浪;
- `_add_dividend_yield`:整体 try/except,分红、日线任一环节异常(含接口变更、
  新股无分红史)都静默返回原 frame——PE/PB 分位照常输出,只是少一行 dv_ttm;
- CSV 模式不受影响:文件自带 dv_ttm 列时直接进分位计算。

### 6. 已知近似

- 税前口径:现金分红比例按公告的税前派息计,未扣红利税;
  若做税费敏感性,需在 DPS 侧乘 0.8~1.0,不影响分位排序(整列同乘)。
- 365 天窗口以自然日计,不按"最近 4 个报告期"的严格 TTM 分红定义;
  对年度分红节奏稳定的公司两者等价,对突击特别分红会多算一年。
- 送转股不进入分子(不构成现金现金流),但除权已压低真实股价,分母天然正确;
  无需像价格复权那样对送转做额外处理。

### 7. 测试锚定(tests/test_valuation.py)

| 用例 | 钉住的行为 |
|---|---|
| `test_provider_dv_ttm_derivation` | 窗口边界(恰滚出的分红不计)、每10股÷10、未实施预案剔除、`adjust=""` 路由 |
| `test_provider_dividends_sina_fallback` | 东财失败切新浪;`datetime.date` 型除权日;窗口内多笔求和 |
| `test_provider_dv_enrich_failure_omits_column` | 分红+日线全挂时静默降级,PE/PB 不受影响 |
| `test_daily_history_adjust_passthrough`(provider 测试) | 日线默认保持 qfq,显式空串透传 |

### 8. 演进方向(评审采纳,随阶段四 high_dividend 落地)

#### 8.1 区分"历史滚动股息率"与"未来股息预期"

dv_ttm 是**过去 365 天已发生**的现金分红 ÷ 现价,不代表未来一年
还会派这么多。估值页应同时展示:dv_ttm、最近一次年度分红、
近三年分红稳定性(次数与金额方差)、近三年平均股息率、
分红支付率(payout)、经营现金流对分红的覆盖倍数。
**稳定可持续的分红比单纯高股息率更重要**——高股息策略必须
结合质量因子(第一篇 §3.4)。

#### 8.2 分红事件多日期建模(严格历史时点)

按除权日算的是"历史实际股息率";若要研究"当时投资者预期的股息",
必须区分公告日与除权日。分红入库升级为完整事件
(DATABASE_VALIDATION dividends 表):

```
DividendEvent: announcement_date / record_date / ex_date /
               payment_date / cash_dividend_per_share / status / source
```

两种口径分开使用,不混算:历史实际股息率按 ex_date;
历史时点预期股息只用 `announcement_date ≤ T` 的已公开方案。

#### 8.3 缺失原因分类(dividend_status)

整体 try/except 降级保留,但**记录缺失原因**,避免把"取数失败"
误当"股息率为零":

```
dividend_status = {"available": false, "reason": "source_unavailable"}
# reason ∈ no_dividend_history / listed_too_short / source_unavailable /
#          schema_changed / missing_raw_price
```

Web 估值页与因子计算区分展示"无分红"与"数据缺失"。

---

## 附录:目标模块结构(逐步演进,不一次性创建)

与现有代码对齐的目标结构(保留既有 `analysis/` 命名,不做无谓改名):

```
src/freedomquant/
├── data/            # provider(多源回退)+ store.py(SQLite)+ calendar.py
├── analysis/        # 现有因子分析,逐步按 quality/valuation/timing 组织
├── strategy/        # base/context/advice/registry + 各策略实现 + regime.py
├── risk/            # overlay.py(DecisionResult)+ portfolio_risk.py + risk.yaml
├── portfolio/       # ledger/planner/analytics/attribution(tracker 演进)
├── backtest/        # engine(单票)+ portfolio_sim(组合)+ metrics
├── shadow/          # tracker/evaluator(前向验证)
├── benchmark/       # 指数基准与超额(DATABASE_VALIDATION §5.2)
├── web/             # api.py + React 工作台
└── cli.py
configs/             # strategy_*.yaml / risk.yaml
data/                # raw / processed(库与台账)/ 样本
docs/                # DESIGN.md(本文)+ DATABASE_VALIDATION.md + CONCEPTS + ARCHITECTURE
```

数据分层职责(源 → 原始 → 标准化 → 策略可用)见
DATABASE_VALIDATION §4;价格口径由 Store 统一管理,
禁止各模块自行选择复权方式(其 §3.2)。
