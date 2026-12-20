# 策略模块开发与评估指南

> 目标:项目最终会有**很多个策略**,每个策略一个模块;用历史数据统一
> 评估、横向对比、再调整。本文给出契约、新增模块的步骤与评估流程。
> 架构定位见 `docs/DESIGN.md` 第一篇(观点层 / 风控层 / 执行层分离)。

## 1. 一个策略模块长什么样

每个策略是 `src/freedomquant/strategy/` 下的一个文件,实现统一协议并注册:

```python
from freedomquant.strategy.base import Advice, register, validate_advice
from freedomquant.strategy.context import Context

@register
class MyStrategy:
    name = "my_strategy"            # 注册名,CLI/Web/回放用它引用

    def __init__(self, lookback: int = 60, top: int = 5):
        self.params = {"lookback": lookback, "top": top}   # 全部参数留痕

    def evaluate(self, ctx: Context) -> Advice:
        advice = Advice(day=ctx.day, meta={"strategy": self.name, "params": self.params})
        # 只读 ctx 取数,禁止私拉网络/数据库
        frame = ctx.cross_section()          # 公告日 ≤ day 的财务横截面 + 行业 + 最新收盘
        # history = ctx.history(symbol)      # ≤ day 的后复权日线
        # held = ctx.holdings                # 当前持仓代码(只读)
        ...
        advice.entries = [{"symbol": "600519", "score": 1.2, "reason": "..."}]
        advice.exits = [{"symbol": "600031", "reason": "..."}]
        return validate_advice(advice)       # 必须过 schema 校验
```

契约要点(`strategy/base.py`):

- **只输出意图与强度**:`entries` 按 `score` 降序即买入优先级;`exits` 是
  清仓意图。**不含股数/价格/现金**——那些是执行层(回放引擎/planner)的职责。
- **禁止目标价/预期收益**:`target_price`、`expected_return`、`shares`、
  `price` 等字段会被 `validate_advice` 拒收并记入 `meta.rejected`。
- **失败降级**:取数失败/历史不足时返回空 Advice + `meta.error`,执行层
  退化为"当日只做风控退出,不新增买入"。
- 新增模块后在 `strategy/__init__.py` 的导入列表里加上它,导入即完成注册。

## 2. Context:策略能看到什么(防未来函数)

`strategy/context.py` 是策略的**唯一只读输入**,全部 point-in-time:

| 方法 | 内容 | 口径 |
|---|---|---|
| `cross_section()` | 财务横截面 + 行业 + 最新收盘 | `earnings_asof(day)`(公告日 ≤ day)+ `industry_asof` + ≤day 不复权收盘 |
| `history(symbol)` | 单股日线 | ≤day 的**后复权**(收益/技术指标口径) |
| `holdings` | 当前持仓代码 | 只读元组 |
| `universe()` | 当时可交易股票池 | `universe_asof(day)` |

回放引擎会预载价格面板(`hfq_panel`/`raw_panel`)注入 Context,切片 ≤day
与逐日查库等价,全市场回放只查一次库。**策略不得绕过 Context 私拉数据**,
否则历史回放无法复现"当时它看到了什么",验证就失去意义。

## 3. 历史回放与统一指标

`backtest/portfolio.py::replay` 把任意策略的 Advice 变成可比的净值曲线:

- **T+1 次日开盘撮合**:T 日收盘后基于 ≤T 数据生成 Advice,订单在 T+1
  开盘价成交,杜绝"收盘看到信号按收盘成交"的前视;
- **A 股约束**:整手 100 股、费用复用台账口径(最低 5 元 + 印花税)、
  停牌(volume=0)作废、开盘涨停买不进/跌停卖不出(日线缺口近似);
- **风控每日检查**:止损/止盈独立于策略调仓;策略按 `rebalance_days`
  (默认 5 = 周频)调仓;槽位不变式:只有实际成交的清仓才释放槽位;
- **分红与税**(`dividends=True`,默认开):除权日持有者按每股税前派息
  入账现金,送转扩股并同比例摊薄成本;红利税差异化(持股 ≤1 月 20%、
  1 月~1 年 10%、>1 年免),卖出时按持股天数补扣;已实现盈亏含分红净额,
  指标另计 `dividend_income`/`dividend_tax`。期末仍持有的仓位红利税递延
  不扣。数据前提:`quant ingest dividends --all` 先把分红事件入库;
- **统一指标**(`backtest/metrics.py`):总/年化收益、最大回撤、夏普、
  年化波动、胜率、平均持有天数、年换手、回合数;给 `benchmark` 代码
  另算基准收益与超额收益。所有策略共用这套口径,才能横向比较。

已知局限(与 DESIGN 一致):股票池用期末 `universe_asof` 近似,存在幸存者
偏差;开盘涨跌停用缺口近似;滑点并入费率。正式结论需更长样本与样本外验证。

## 4. 评估与对比(CLI / Web)

```bash
quant strategy list                                   # 已注册策略模块
quant strategy evaluate factor_rank \
    --start 2024-06-03 --end 2025-06-01 \
    --weight roe=0.6 --weight revenue_yoy=0.4 \
    --param neutralize=true --max-positions 5 \
    --benchmark 510300 --output nav.csv               # 单策略回放 + 指标
quant strategy compare factor_rank,momentum,ma_cross \
    --start 2024-06-03 --end 2025-06-01               # 同区间对比,按夏普降序
quant strategy picks factor_rank --top 10            # 当前选股(同日同参数读归档)
quant strategy picks momentum --refresh              # 强制重算并覆盖当日榜单
quant strategy history --strategy factor_rank        # 逐日归档的历史选股记录
quant ingest dividends --all                         # 分红事件入库(回放计分红的前提)
```

Web「策略评估」页签:选策略 + 区间 + 参数/因子权重 → 「评估该策略」出
指标卡片 + 净值 + 回合;「对比全部策略」对所有注册策略同参数回放排名。
与 CLI 同源(同一 `replay` + `metrics`)。回放表单可设止损/止盈阈值、
仓位数、调仓间隔,并可勾选「计入分红与红利税」(`--no-dividends` 对应关闭)。

### 4.1 按策略选股(当前推荐)

页签顶部「按策略选股」把三个策略**并列**展示:同一决策日各自给出当前
推荐榜单(因子排名 / 动量趋势 / 均线多头),每行可勾选,勾中的股票进入
「已选股票」清单(标注来源策略),便于"按策略选股票"。

- **按需触发、独立刷新**:打开页签**不自动计算**;每个面板先显示「加载」,
  点击才触发该策略(有当日归档秒回,没有才计算),加载后按钮变「刷新」
  强制重算(全市场面板计算量大,互不拖累)。`POST /api/strategy/picks`
  传 `strategy` 即单策略模式(`strategy/picks.py::strategy_picks`),
  不传则三策略逐个算。
- **逐日归档**:结果写入 `strategy_picks` 表,键为 (决策日, 策略, 参数指纹)。
  同日同参数再次请求**直接读归档**(秒回,面板标注"读归档 + 时间");
  点「刷新」(`refresh=true`)强制重算并整组替换当日榜单;改参数视为
  新榜单独立留存。历史日的记录永久保留,「历史选股记录」折叠区或
  `quant strategy history` / `GET /api/strategy/picks/history` 可回看,
  供再分析与多策略对比。
- 与回放共用 Context/策略模块,但持仓置空(纯推荐视角);均线多头用
  `MaCrossStrategy.scan` 全市场挑多头趋势股。历史评估与对比收在下方
  折叠区,保持选股界面简洁。

## 5. 调参与验证的纪律

- **先样本内研究、再样本外验证**:把区间切成训练/验证两段,参数在训练段
  调,验证段只跑一次;避免"看着结果改参数"的过拟合。
- **AI/新闻类不做历史回放**:只能前向影子跟踪(DESIGN 第一篇 §5),
  `replay` 适用于数据类策略。
- **留痕**:回放返回 `params`/`universe_size`/`advice_count`,正式实验应
  关联 `data_manifests`(数据版本指纹)与代码 commit,保证可复现。
- **基准要匹配股票池**:全市场策略用宽基(如 510300/510500),单票策略
  用对应标的;不能所有策略都比同一个基准。

## 6. 现有策略模块

| 模块 | 注册名 | 类型 | 核心参数 |
|---|---|---|---|
| `factor_rank.py` | factor_rank | 横截面 | weights / top / neutralize / quality_sell_pct |
| `momentum.py` | momentum | 横截面 | lookback / top / exclude_recent |
| `ma_cross.py` | ma_cross | 单票时序 | symbol / fast_window / slow_window |
| `breakout.py` | (短线扫描专用) | 时序 | 见 `quant scan/replay`,两段漏斗 + ATR 止损 |
