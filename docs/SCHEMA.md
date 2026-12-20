# 数据库字典

> 分工:DDL 唯一真源是 `src/freedomquant/data/migrations/001_initial.sql`;
> 设计动机、读取规范与验证方法在 `docs/DATABASE_VALIDATION.md`;
> 本文是逐表逐字段的词典——每张表回答"它是干什么的",每个字段给一句话语义。
> 表按六个业务域分组(§2A–§2F),供其他文档以 `SCHEMA §2X` 形式引用。

## 1. 全局约定

- **日期**:TEXT 存 `YYYY-MM-DD`,字典序即时间序,可直接 `<=` 比较;
  时间戳列(`created_at` / `fetched_at` / `*_time`)为 ISO 8601 东八区。
- **金额**:价格用 REAL;**现金与费用一律整数分**(`*_fen`),规避浮点累加误差——
  券商对账场景里 0.01 元差异也必须精确。
- **NULL 语义**:表示"源不提供 / 未知",不等于 0。例:`delist_date IS NULL` = 仍在市;
  `pe_ttm IS NULL` = 该源当日没给这个值,**绝不反推伪造**。
- **审计列**:`source`(数据来自哪家接口)、`fetched_at`(何时采到)、
  `created_at`(何时建行)。任何行都能回溯出处与时效。
- **版本化列**:行情 `revision`、财务 `revision_no`、分红 `event_version`——
  只追加不覆盖,历史修订留痕,详见各表。
- **迁移**:`schema_migrations(version INTEGER PK, description, applied_at)` 由
  Store 迁移器维护,按文件名序号执行 `NNN_*.sql`,禁止删表重建;PRAGMA
  (WAL/外键)也在迁移器统一设置,不在业务 DDL 里。
- **P2 预留**:`daily_prices_raw`、`adjustment_factors` 尚未建表(见设计 §3.2),
  出现跨源审计需求时以 `003_*.sql` 增补。

## 2. 表字典

### §2A 股票主数据 —— "某天市场上有哪些股票?当时叫什么、什么行业、是不是 ST?"

#### symbols — 股票身份表(稳定事实,极少改写)

回答"这只票是谁、活在哪段时间"。`ensure_symbols()` 幂等补录,delist_date 只在摘牌事件中更新。

| 字段 | 类型 | 含义 |
|---|---|---|
| symbol | TEXT PK | 6 位代码,恒带前导零(所以是 TEXT 不是 INT) |
| exchange | TEXT | 市场归属:SH/SZ/BJ,按代码段推断(`Store.exchange_of`) |
| list_date | TEXT | 上市日;此前无行情,此后才进股票池 |
| delist_date | TEXT | 摘牌日;**NULL = 至今在市**。防幸存者偏差的关键锚点 |
| created_at | TEXT | 行创建时间(与业务无关,仅审计) |

#### symbol_daily_info — 时点属性表(只追加,读用 `info_asof(T)`)

行业/简称/ST 状态会随时间变,存"当前值"会让历史回测吃到未来信息,
所以按**生效日**存版本:`effective_date` 是"首次观察到该属性"的日期。

| 字段 | 类型 | 含义 |
|---|---|---|
| symbol + effective_date | PK | 每股多个属性版本 |
| name | TEXT | 当时的股票简称(含 *ST 前缀,ST 识别的另一线索) |
| industry_code / industry_name | TEXT | 当时的行业归属;归档前的变更史补不回,首行为基线 |
| is_st | INTEGER 0/1 | 当时是否 ST;影响横截面过滤与 ±5% 涨跌停 |
| is_listed | INTEGER 0/1 | 当时是否正常在市(停牌仍算在市) |
| source | TEXT | 该行属性来自哪家接口 |

#### symbols_history — 每日股票池归档(观察记录,不可复原只能积累)

每天跑一次 `quant ingest stocks` 落一股一行;`universe_asof(T)` 取最近一次
≤T 的归档还原"当天有哪些票"。今天不存,明天就永远没有。

| 字段 | 类型 | 含义 |
|---|---|---|
| date + symbol | PK | 该日观察在册 |
| name | TEXT | 当日简称快照(与 symbol_daily_info 冗余,方便直查) |

#### trading_calendar — 交易日历

T+1 可卖推导、日线缺口检查(`missing_trading_dates`)、回放逐日迭代的地基。

| 字段 | 类型 | 含义 |
|---|---|---|
| date | TEXT PK | 自然日 |
| is_trading_day | INTEGER 0/1 | 是否开市(节假日/周末为 0);源 akshare 新浪日历 |

### §2B 行情数据 —— "当时的价格与估值在哪?"

#### daily_prices — 日线行情(核心表,复合主键含复权口径)

每股每日**两行**:`adjust=''`(不复权,真实成交价)与 `adjust='hfq'`(后复权,
收益计算序列)。**不用前复权入库**——qfq 每次除权会改写全部历史数值,
增量追加必然造成序列内口径断裂;hfq 历史稳定,除权只影响新增日期。

| 字段 | 类型 | 含义 |
|---|---|---|
| symbol, date, adjust | PK | 三元组唯一;adjust ∈ {'', 'hfq'} |
| open, high, low, close | REAL | 价格,随 adjust 口径;close > 0 硬约束 |
| volume | INTEGER | 成交量(手);**永远真实值**,不随 adjust 变 |
| amount | REAL | 成交额(元),真实值 |
| change_pct | REAL | 涨跌幅(%),源给什么存什么 |
| trade_status | TEXT | normal / suspended(停牌)/ no_data(缺行占位);volume=0 不直接等同停牌,需日历交叉判定 |
| source | TEXT | 东财/腾讯/新浪——跨源分歧的留痕 |
| quality_status | TEXT | ok / suspect / fixed——入库校验(§4.1)结论 |
| revision | INTEGER | 同键重采数值变化时 +1(`upsert` 自动检测),**不静默改数**,并落 data_quality_issues |
| fetched_at | TEXT | 本行入库时间 |

索引 `idx_prices_date`:支撑"某一天全市场横截面"查询。

#### snapshots — 每日收盘/盘中快照(只进不出的估值积累)

daily_prices 里没有的**截面估值字段**唯一来源;`market_snapshot()` 每交易日
采一次。历史 PE/股息率只能从开始归档的那天往后攒。

| 字段 | 类型 | 含义 |
|---|---|---|
| symbol, date, snapshot_type | PK | type ∈ close(默认每日收盘)/ intraday(盘中) |
| snapshot_time | TEXT | 实际采集时刻(盘中批次区分) |
| name | TEXT | 当日简称 |
| close, change_pct, volume, amount, turnover_rate | REAL | 当日交易事实;volume 手、turnover % |
| pe_dynamic, pb, total_mv, float_mv | REAL | 动态 PE(年报口径)/市净率/总市值/流通市值(元) |
| pe_ttm, ps_ttm, dividend_yield | REAL | TTM 口径估值;**源不提供则 NULL**,不与 pe_dynamic 混用 |
| quality_status, source, fetched_at | — | 同 daily_prices 审计语义 |

### §2C 基本面 —— "当时市场**已知道**的财务与分红是什么?"

#### financial_reports — 财务版本化存储(append-only,前视防线核心)

同报告期允许多行:公告后被修订 → 追加 `revision_no+1` 的新行,**旧版本永不覆盖**。
读取走 `earnings_asof(T)`:公告日 ≤T 的最新报告期 × 其中公告日 ≤T 的最大版本。

| 字段 | 类型 | 含义 |
|---|---|---|
| report_id | INTEGER PK | 自增代理键(业务键见 UNIQUE) |
| symbol | TEXT FK | →symbols;采集时自动建 |
| report_period | TEXT | 报告期(覆盖财季,如 2025-09-30) |
| announcement_date | TEXT | **市场何时知道**;PIT 过滤用它 |
| available_at | TEXT | **系统何时采到**;严格模拟本地采集延迟用 |
| revision_no | INTEGER | 同(股票,报告期,公告日)的第几版;首采=1 |
| basis | TEXT | cumulative(A 股源默认,年初至今累计)/ single(单季);派生指标由 analysis 计算并带算法版本,不靠猜 |
| eps, revenue, net_profit, bps, cashflow_ps | REAL | 每股收益/营业总收入/归母净利(元)、每股净资产、每股经营现金流 |
| roe, gross_margin | REAL | 净资产收益率、毛利率(**小数**口径) |
| revenue_yoy/qoq, net_profit_yoy/qoq | REAL | 同比/环比增速(小数口径) |
| source, fetched_at | TEXT | 留痕 |

UNIQUE(symbol, report_period, announcement_date, revision_no);
索引 `idx_financial_asof(symbol, report_period, announcement_date)` 即 asof 读路径。
**诚实口径**:归档开始前的历史修订补不回,首采一律 revision_no=1。

#### dividends — 分红事件表(一事件一行,状态推进更新版本)

支撑 dv_ttm 两种研究口径:按 `ex_date` 算"历史实际股息率";按
`announcement_date ≤ T` 的已公开方案算"历史时点预期",两者不混算。

| 字段 | 类型 | 含义 |
|---|---|---|
| event_id | INTEGER PK | 自增代理键 |
| symbol | TEXT FK | 股票 |
| announcement_date / announcement_time | TEXT | 预案公告日/时刻;PIT 预期口径的过滤键 |
| record_date | TEXT | 股权登记日 |
| ex_date | TEXT | 除权除息日;**预案未实施时为 NULL**(自然被"已实施"过滤排除) |
| payment_date | TEXT | 现金派发日 |
| cash_dividend_per_share | REAL | **每股**税前现金分红(入库时已从"每10股派X元"÷10) |
| bonus_shares / transfer_shares | REAL | 每股送股/转增;除权跳空校验与持仓股数调整用 |
| status | TEXT | announced → approved → implemented;推进时更新本行并递增版本,**不拆成多笔事件** |
| event_version | INTEGER | 同一事件的状态/数值版本 |
| revision_date | TEXT | 方案修订公告日(如有) |
| source, source_event_id | TEXT | 源标识;source_event_id 缺失时用标准化拼接键 |
| fetched_at | TEXT | 入库时间 |

UNIQUE(symbol, source_event_id) 保证重采幂等;同一除权日的多个方案
(如年度+中期撞日)**保留独立行不合并**,dv_ttm 计算端按窗口求和。

### §2D 策略决策 —— "策略当时为什么选它?"

#### signals — 突破信号日志(迁移自 scan --record 的 CSV)

| 字段 | 类型 | 含义 |
|---|---|---|
| signal_id | INTEGER PK | 自增 |
| scan_date + symbol | UNIQUE | 一天一股一条;同日重扫覆盖 |
| entry, stop | REAL | 入场参考价(信号日收盘)与 ATR 止损线 |
| high_n | REAL | 当时比较基准的 N 日前高 |
| vol_ratio | REAL | 触发时的量比 |
| created_at | TEXT | 落库时间 |

#### advice / advice_items — 策略原始观点(主表+明细)

一次策略运行一条 `advice`,它**想过但没进最终榜单**的候选也逐条进
`advice_items`——"哪类票被模型反复提及"这类问题才有得查。

| 表.字段 | 含义 |
|---|---|
| advice.advice_id | 自增 PK |
| advice.day / strategy / params_json | 哪一天、哪个策略、什么参数产生的观点 |
| advice.inputs_hash | 输入数据指纹,同输入重跑可识别 |
| advice.raw_json | 原始输出整包(AI 场景含 prompt/response),审计用 |
| advice.error | 本次运行失败原因;成功为 NULL |
| advice_items.item_id / advice_id | 明细主键 / FK |
| advice_items.symbol | 涉及的股票 |
| advice_items.side | entry(看多)/ exit(看空),注意与 plan_items 的 buy/sell 分属决策层与执行层 |
| advice_items.score / confidence | 模型打分 / 置信度(0~1) |
| advice_items.opinion / reason / urgency | 自然语言观点、依据、紧迫度 |

#### external_events — 外部事件(新闻/公告)入库即冻结时间

| 字段 | 含义 |
|---|---|
| event_id | 自增 PK |
| source + external_id | UNIQUE,来源侧幂等键 |
| **published_at** | 事件的**原始发布时间**,回放过滤的唯一依据——采集时间(fetched_at)≠市场知道的时间 |
| kind | 事件类型(news/announcement/…) |
| symbols_json / industries_json | 关联股票/行业列表(JSON 数组) |
| title / payload_json | 标题 / 原始报文 |
| fetched_at | 采集时间,仅审计 |

### §2E 账户交易 —— "风控为何放行/否决?建议多少、成交多少、赚了多少?"

长期真源。ledger.json 在过渡期与其双写(fill 按 external_fill_id 幂等镜像,
`quant db sync-ledger` 可对账重建),最终 JSON 降级为导入导出格式。

#### accounts / positions — 账户与持仓批次

| 表.字段 | 含义 |
|---|---|
| accounts.account_id / name | 自增 PK / 账户名 UNIQUE |
| accounts.kind | paper(模拟盘)/ live(实盘),结构同构仅标记不同 |
| accounts.cash_fen | 当前可用现金(分),≥0 硬约束 |
| positions.lot_id | 自增 PK——**一批买入一行**,不是一股一行 |
| positions.buy_date / shares / cost_price | 买入日(T+1 可卖判定)/股数/不含费均价 |
| positions.buy_fee_fen | 该批买入费用(分),算真实收益时用 |

FIFO 按 (buy_date, lot_id) 消耗;可卖数量由 `buy_date < T` 推导(交易日历)。

#### plans / plan_items / plan_risk_checks — 每日计划三段结构

计划是**提议→风控→终案**的过程记录,否决原因同样有研究价值。

| 表.字段 | 含义 |
|---|---|
| plans.plan_id / account_id / plan_day | 主键 / FK / 计划日期 |
| plans.strategy / params_json | 生成该计划的策略与参数(可复现) |
| plans.decision_json | 决策过程原始记录(审计 blob) |
| plans.cash_before_fen / cash_after_estimate_fen | 执行前现金 / 建议全部成交后的预估现金 |
| plans.slots | 允许的最大持仓票数(仓位槽) |
| plan_items.item_id / plan_id | 明细主键 / FK |
| plan_items.symbol / side / shares / price / reason / score | 建议的股票、买/卖、整手股数、参考价、理由、打分 |
| plan_items.status | proposed → rejected/locked → executed/partial/expired 的生命周期(执行率、否决分布直接可查) |
| plan_risk_checks.item_id / rule_name | 每条建议 × 每条风控规则一行 |
| plan_risk_checks.passed / detail | 是否通过、判定依据(如"现金不足") |

#### fills — 成交流水(事实表,只追加)

| 字段 | 含义 |
|---|---|
| fill_id | 自增 PK——**同日同价两笔真实成交互不冲突**(评审 P0) |
| external_fill_id | UNIQUE;JSON 过渡期的 uuid,双写幂等键 |
| broker_trade_id | UNIQUE nullable;券商成交号,防重复导入 |
| account_id / symbol | FK 到账户与股票 |
| item_id | 关联的计划明细 NULLABLE;**NULL = 计划外自主交易**,照样入账 |
| side / shares / price | buy/sell、股数(>0)、成交价(>0) |
| fee_fen | 本笔全部费用(分) |
| buy_fee_allocated_fen | 卖出时按 FIFO 批次分摊的买入费用,realized 计算口径留痕 |
| realized_pnl_fen | 本笔(卖出)实现盈亏(分),含双边费用 |
| cash_after_fen | 成交后账户现金快照(分),流水可独立校验 |
| filled_at | 成交时间戳 |
| source | manual(台账录入)/ broker(导入)/ paper(模拟成交) |
| created_at | 落库时间 |

### §2F 历史验证与运维 —— "这套结果用的哪份数据、哪个代码版本?采集健康吗?"

#### data_manifests — 数据版本清单

回测可复现性的根:**数据截止日 ≠ 数据版本**,manifest 把某一刻库内容钉成指纹。

| 字段 | 含义 |
|---|---|
| manifest_id / created_at | 主键 / 生成时间 |
| tables_json / date_range_json / row_counts_json | 盘点快照:哪些表、什么日期范围、各多少行 |
| content_hash | 内容哈希,**只能发现漂移,不能恢复数据**;严格复现配 snapshot_path |
| source_summary | 数据来源构成摘要 |
| snapshot_path | 可选:Backup API 全量副本路径 |

#### backtest_runs / backtest_artifacts — 回测登记(摘要入库,明细落盘)

"库管索引与摘要,文件管明细":逐日净值/逐笔交易存
`data/backtest/runs/run_<id>/` Parquet,表里只放指标与指纹。

| 字段 | 含义 |
|---|---|
| run_id / strategy / strategy_version / params_json | 哪次回测、什么策略哪个版本、什么参数 |
| universe_definition / universe_snapshot_path | 股票池定义(如"asof 每日还原")与**逐日实际参与集合**的 Parquet——"all" 在不同年份不是同一集合 |
| start_date / end_date / metrics_json | 区间与全部绩效指标 |
| manifest_id | FK→data_manifests:用了哪份数据 |
| code_commit / engine_version / dependency_lock_hash | 用了哪版代码/引擎/依赖 |
| artifacts_path | 产物目录 |
| backtest_artifacts.* | artifact_id PK、run_id FK、kind(nav/trades/…)、path、format |

#### ingestion_jobs — 采集任务台账

断点续传与失败可见性的来源(`quant db status`)。

| 字段 | 含义 |
|---|---|
| job_id / dataset | 任务号;采集对象(stocks/calendar/earnings/daily/snapshot/…) |
| start_date / end_date | 本次补齐区间 |
| status | running → done / partial / failed |
| total_count / success_count / failed_count | 进度计数(每股或每请求粒度) |
| started_at / finished_at / error_message | 时间与失败原因 |

`latest_date(symbol, adjust)` 分口径记进度:raw 与 hfq 断点互相独立。

#### data_quality_issues — 异常隔离区

校验不过的数据**不静默修、不静默扔**,登记在此由 `quant db issues` 复盘;
行情 revision 变化也会自动落一条 `issue_type='revision'`。

| 字段 | 含义 |
|---|---|
| issue_id | 自增 PK |
| dataset / symbol / trade_date | 异常定位(哪个域、哪只票、哪一天;表级问题后两者 NULL) |
| issue_type | 规则名,代码中已有:revision(行情值被改写)/ fetch_failed(采集失败)/ missing_start(断点推断失败)/ missing_announcement_date(公告日缺失)等 |
| severity | warn / error;error 级对应硬约束失败(如公告日缺失整行拒收) |
| raw_value | 触发异常的原始值 |
| description | 人读的诊断信息 |
| status | unresolved → resolved / ignored(人工裁决留痕) |
| created_at | 登记时间 |

## 3. 域间数据流

```text
ingest(stocks)   → symbols / symbol_daily_info / symbols_history / trading_calendar
ingest(daily)    → daily_prices('' + hfq 双口径) ─┐
ingest(snapshot) → snapshots                        ├→ prices()/cross_section() → 策略信号
ingest(earnings) → financial_reports(版本化)       ┘        │
collector       → dividends ──────────────────→ dv_ttm      ▼
store.log_issue ←──(全部入库校验)              signals / advice / advice_items
                                                    ▼
                              plans / plan_items / plan_risk_checks →(人工执行)→ fills
                                                    ▲                    │
backtest_runs + data_manifests ←── 历史验证(读上面所有域)              ▼
ingestion_jobs(全程进度)                          accounts / positions(账户真源)
```
