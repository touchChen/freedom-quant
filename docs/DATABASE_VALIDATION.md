# 设计说明:本地数据库与策略历史验证

> 目标:在本地建一个数据库,把行情、财务横截面、每日快照、信号、
> 计划与成交等历史数据沉淀下来;并基于这些历史数据**回放策略**,
> 回答"这套策略在过去到底有没有效果"。本文只做设计,不涉及代码改动。
> 策略抽象接口(算法/历史数据/AI/新闻/美股信息)与实盘台账、
> 每日计划的设计见 `docs/DESIGN.md` 第一、二篇;本文的回放体系
> 围绕该策略接口构建。
> 本文已合并**核心数据模型冻结规范**(六业务域、表/键/索引、
> 建表 SQL 见附录 A、Store 契约见 §4)。采纳第三轮数据库评审全部
> P0 项;**先冻结模型,再开始大规模入库**——主键与版本设计
> 一旦积累数据就难以返工。

## 1. 背景:为什么需要数据库

当前数据链路是"即拉即用 + CSV 落盘":

- `quant history / cross-section / scan` 每次都发真实请求,免费源
  (东财/腾讯/新浪)有限流,全市场逐只拉日线尤其昂贵;
- **快照类数据不入库就永远丢失**:当日行情快照、当日候选榜单只有
  "今天"能拿到,事后无法补历史;
- 策略验证(`replay` / `track`)依赖临时 CSV,参数一改就要重新取数,
  无法系统性地对比"同一份历史数据 × 不同参数";
- 实盘计划(plan)与成交(fill)没有归档,复盘只能翻终端输出。

数据库要解决的四件事:

1. **增量积累**:每只股票只拉缺失的日期段,请求量从 O(全量) 降到 O(增量);
2. **可复现**:任何一次验证都锚定"当时库里的那份数据",结果可重跑;
3. **防未来函数**:财务按公告日、价格按交易日做 point-in-time 过滤;
4. **闭环归档**:信号 → 计划 → 成交 → 复盘全链路留痕,可 SQL 关联分析。

## 2. 技术选型:SQLite

| 候选 | 优点 | 不选/暂缓的理由 |
|---|---|---|
| **SQLite(选定)** | 标准库 `sqlite3` 零部署;单文件易备份;`pandas.to_sql/read_sql` 无缝;WAL 模式读写并发够用 | — |
| DuckDB | 列存,聚合分析快 | 多一个依赖;当前数据量(全 A 十年日线 ≈ 1200 万行)SQLite 索引查询完全够用 |
| Parquet 目录 | 与 pandas 生态贴合 | 无主键约束/upsert,增量去重要自己做;多表 join 不如 SQL 直观 |
| PostgreSQL | 并发/权限完整 | 单人本地工具,运维成本不成比例 |

决策要点:

- 库文件 `data/processed/freedomquant.db`(目录已 gitignore,个人数据不入库);
- 访问层集中在一个 `data/store.py`(设计中的新模块),上层禁止散落 SQL;
- 开启 `PRAGMA journal_mode=WAL; synchronous=NORMAL`,批量写入用事务;
- 天然键表(日线/快照等)**幂等 upsert**;版本化表(financial_reports)
  与事件流水(fills/advice)**只 append 不覆盖**;
- 每连接 `PRAGMA foreign_keys=ON`;备份用 SQLite Backup API
  (WAL 下只复制 .db 不是完整备份,还有 -wal/-shm);
- 数据量预估:全 A ≈ 5400 只 × 250 交易日 × 10 年 ≈ 1350 万行日线,
  含索引约 2–4 GB,单文件可承受;到瓶颈再迁 DuckDB/Postgres,访问层隔离了迁移成本。

全局工程规范(冻结):

1. **主键 ≠ 去重键**:业务实体用代理主键(自增 id),去重靠 UNIQUE
   约束;只有天然键稳定的表(日线/快照)才用业务联合主键;
2. **金额精度**:账户域现金/费用/已实现盈亏一律**整数分**(`*_fen`,
   10 万元 = 10000000);价格 REAL(元,两位小数);股数 INTEGER;
   比例统一小数口径。JSON 台账 v1 仍为元口径,迁 SQLite 时一次性换算;
3. **CHECK 约束兜底**:价格>0、股数>0、side 枚举等在库层拦截,
   不完全依赖 Python 校验;
4. **软删除**:退市股票保留行(外键关联历史行情与成交),
   用 delist_date/is_listed 表达状态;
5. **版本化迁移**:`schema_migrations` 记录已应用版本,
   `migrations/001_initial.sql ...` 顺序执行,禁止启动时删表重建;
6. **混合存储**:SQLite 管结构化数据与索引摘要;Parquet 管回测
   净值/成交明细、特征矩阵、股票池快照;CSV 只做人工导入导出;
7. **时间口径**:日期 `YYYY-MM-DD`;时间戳 ISO 8601(东八区);
   `announcement_date`(市场何时知道)与 `available_at`(系统何时
   采到)严格分开,PIT 默认前者,严格本地模拟用后者。

## 3. 数据模型:六个业务域(冻结规范)

表围绕**业务实体**建立,不围绕 Python 文件建立:所有策略共用
advice/advice_items,不为每个策略建表;planner.py 不意味着同名表。

| 域 | 表 | 回答的问题 |
|---|---|---|
| A 股票主数据 | symbols / symbol_daily_info / symbols_history / trading_calendar | 某天市场上有哪些股票?当时叫什么、什么行业、是否 ST? |
| B 行情数据 | daily_prices / snapshots /(P2: daily_prices_raw / adjustment_factors) | 当时价格与估值在哪? |
| C 基本面 | financial_reports / dividends | 当时市场**已知道**的财务与分红是什么? |
| D 策略决策 | signals / advice / advice_items / external_events | 策略当时为什么选它? |
| E 账户交易 | accounts / positions / plans / plan_items / plan_risk_checks / fills | 风控为何放行/否决?建议多少、成交多少、赚了多少? |
| F 历史验证 | backtest_runs / data_manifests / backtest_artifacts / ingestion_jobs / data_quality_issues | 换一套策略结果会怎样?用的哪份数据哪个代码版本? |

设计自检——九个研究问题到表的映射:

| 问题 | 回答路径 |
|---|---|
| 2022-06-01 市场上有哪些股票? | symbols_history + universe_asof |
| 当时的财务数据? | earnings_asof(financial_reports 版本化) |
| 当时估值在哪? | snapshots(归档期内) |
| 策略为什么选它? | advice + advice_items |
| 风控为什么放行/拒绝? | plan_risk_checks + plans.decision_json |
| 建议买多少? | plan_items |
| 实际成交多少? | fills(item_id 关联) |
| 这笔交易赚了多少? | fills.realized_pnl_fen + positions FIFO |
| 换套策略结果如何? | backtest_runs(manifest_id + universe 快照可复现) |

### 3.1 股票主数据:symbols / symbol_daily_info / symbols_history

**身份与历史属性拆开**(评审 P0:只存当前行业,回测 2020 年的
行业中性化就会用到未来的分类——历史污染):

- `symbols`:稳定身份(symbol PK、exchange、list_date、delist_date);
- `symbol_daily_info`:PK(symbol, effective_date),当时的简称/
  行业/is_st/is_listed;`info_asof(T)` 取 ≤T 最新一行;
  行业另提供 `industry_asof(T)`:取 ≤T 最近一次**非空**行业——
  股票列表的日常属性行不带行业,只取最新一行会把财报入库的已知行业冲掉;
- `symbols_history`:PK(date, symbol),每日实际观察到的股票池,
  退市推断与 `universe_asof` 的依据,与属性表职责不同。

来源:`provider.stock_list()` 逐日归档,diff 生成属性行。
**诚实口径**:免费源无行业变更史,`effective_date` 是**首次观察到
变化的日期**(近似);归档期之前退市/ST/行业历史无法获得,须标注。
另有 `trading_calendar`(交易日历)服务 T+1、缺口检查与回放迭代。

字段规范:

| 表 | 键 | 字段 |
|---|---|---|
| symbols | symbol PK | exchange、list_date、delist_date(NULL=在市)、created_at |
| symbol_daily_info | PK(symbol, effective_date) | name、industry_code、industry_name、is_st(0/1)、is_listed(0/1)、source |
| symbols_history | PK(date, symbol) | name |
| trading_calendar | date PK | is_trading_day(0/1);源 akshare `tool_trade_date_hist_sina`,本地缓存 |

### 3.2 daily_prices — 日线行情(核心表)

| 列 | 类型 | 说明 |
|---|---|---|
| symbol, date, adjust | TEXT | 联合主键;date 为 YYYY-MM-DD |
| open, high, low, close | REAL | 价格(随 adjust 口径) |
| volume, amount | INTEGER/REAL | **永远真实值,不随 adjust 变化**(换手/流动性与 raw 配对) |
| change_pct | REAL | 涨跌幅(百分数) |
| trade_status | TEXT | normal/suspended/no_data——volume==0 不直接等同停牌 |
| source, quality_status, revision | TEXT/INT | 跨源留痕;同键重入库 revision+1 并记 issue |
| fetched_at | TEXT | 入库时间 |

**复权口径(关键决策)**:`adjust` 是主键的一部分,同一股票存两套:

- `adjust=''`(不复权):真实历史价格,**永不漂移**。用于实盘计划的
  整手预算、涨跌停价判断、与券商成交对账;
- `adjust='hfq'`(后复权):历史数值稳定,除权只影响新增日期。用于
  **收益率计算与回测**——不复权价在分红送转日会出现虚假跳空,直接算
  收益会系统性低估。

不用前复权(qfq)做历史存储:每次除权后**全部历史数值都会变**,
增量追加会造成同一序列内口径断裂。现有 `daily_history` 默认 qfq
是给"看图"用的,入库链路显式传 `adjust`。

**价格口径统一管理(Store 层职责,禁止各模块自行选择)**:

| 用途 | 口径 |
|---|---|
| 技术指标/收益率分析 | hfq(稳定收益序列) |
| 实盘交易计划(整手预算/涨跌停判断) | raw 真实价 |
| 股息率 TTM | raw(DESIGN 第三篇) |
| 账户持仓估值 | 当日真实价(快照/最新 raw) |
| 历史成交模拟 | 成交日 raw 真实价,hfq 算收益 |

代价:首次全量入库请求量 ×2。缓解:ingest 支持 `--adjust raw|hfq|both`,
先补 hfq 即可开始验证,raw 慢慢补。

跨源分歧/异常行可选落 `daily_prices_raw`(P2)供审计与重标准化;
`adjustment_factors`(P2)记录除权调整信息,用于核对第三方复权结果,
不完全依赖接口输出。

索引:`(symbol, adjust, date)` 主键即覆盖逐股查询;
另建 `(date)` 索引支持"某天全市场横截面"查询。

### 3.3 financial_reports — 财务版本化存储(评审 P0,最关键修改)

覆盖式 upsert 会丢失历史版本:2024 年报 3-20 公告净利 10 亿、
4-30 修订为 7.5 亿,只存最终值会让 3-25 的回测"看到" 7.5 亿
——典型的历史版本丢失。改为**只 append 的版本化表**:

- `report_id` 自增主键;UNIQUE(symbol, report_period,
  announcement_date, revision_no);同报告期允许多版本;
- `announcement_date`(市场何时知道)与 `available_at`(系统何时
  采到)分开;PIT 默认前者,严格本地模拟用后者;
- `basis ∈ {cumulative, single}` 标注源口径,单季/TTM 等派生指标
  由 analysis 模块计算并带算法版本,不靠 report_period 猜;
- `earnings_asof(T)` = 每股取公告日 ≤T 的最新报告期,该期内取
  公告日 ≤T 的最大 revision_no。

来源:`provider.earnings_cross_section(period)`,按报告期整批入库,
一次请求覆盖全市场——这是**性价比最高的历史数据**,应优先补全
近 5–8 年的年报+季报;重拉发现数值变化 → 新 revision_no 行。

**诚实口径**:版本化防**未来**丢失;归档前的修订史免费源补不回来,
首次入库记 revision_no=1(见 §8)。

字段规范:report_id 自增 PK;symbol、report_period、
announcement_date、available_at、revision_no;basis(cumulative/
single);eps/revenue/net_profit/bps/cashflow_ps/roe/gross_margin/
revenue_yoy/revenue_qoq/net_profit_yoy/net_profit_qoq(比例小数
口径);source、fetched_at。UNIQUE(symbol, report_period,
announcement_date, revision_no);INDEX(symbol, report_period,
announcement_date)。完整 DDL 见附录 A。

### 3.4 snapshots — 每日行情快照(只进不出,无法补历史)

| 列 | 类型 | 说明 |
|---|---|---|
| symbol, date, snapshot_type | TEXT | 联合主键;type ∈ close/intraday,默认每日仅 close |
| snapshot_time, source, name | TEXT | 实际采集时刻/来源/简称(ST 识别) |
| close, change_pct, volume, amount, turnover_rate | REAL | 当日交易 |
| pe_dynamic, pb, total_mv, float_mv | REAL | **估值/市值,日线里没有的字段** |
| pe_ttm, ps_ttm, dividend_yield | REAL | 源不提供则 NULL,**绝不反推伪造**;与 pe_dynamic 口径分开 |
| fetched_at | TEXT | 入库时间 |

来源:`provider.market_snapshot()`,每个交易日收盘后跑一次。
这是唯一能积累"历史 PE/PB/市值横截面"的途径,**今天不存明天就没有**。
历史验证中涉及估值因子的部分,只能用快照积累期之后的数据(见 §8)。

### 3.5 决策链路:主表 + 明细子表(评审 P1)

全塞 JSON 会让"哪只票被否决最多/建议执行率多少"这类 SQL 越写越复杂。
保留主表(原始 blob 供审计),**有独立业务意义的明细拆子表**:

- `advice`(advice_id PK;raw_json 含 AI prompt/response)+
  `advice_items`:策略原始观点逐条落表,**含后来被否决的候选**;
- `plans`(plan_id PK;decision_json 原始审计)+ `plan_items`
  (逐条建议,status 含 rejected/locked/executed/partial/expired)
  + `plan_risk_checks`(每条建议 × 每条风控规则一行,passed+理由);
- `fills`:**fill_id 自增主键**(评审 P0:同日同价两笔真实成交
  不再冲突),external_fill_id UNIQUE(JSON 过渡期 uuid,幂等同步)、
  broker_trade_id UNIQUE nullable(防重复导入)、item_id 关联计划、
  filled_at;金额字段整数分(*_fen);
- `signals`(迁移 signals_log.csv)、`external_events`
  (published_at 是回放过滤的生命线)结构不变。

双写一致性(JSON 过渡期):校验 → 生成 external_fill_id →
原子写 ledger.json → 按 id 幂等 upsert fills → 对账;
SQLite 写失败不丢账,`quant db sync-ledger` 幂等重建。
**长期真源迁 SQLite**(accounts/positions/fills),JSON 降级为
导入导出格式——两个真源不长期并存(`docs/SCHEMA.md` §2E)。

### 3.6 backtest_runs + data_manifests — 可复现性(评审 P0)

**数据截止日 ≠ 数据版本**:明天修正了 2023 年某行行情,截止日
不变但历史已变,同参数重跑结果可能不同。改为:

- `data_manifests`:tables/日期范围/行数/**content_hash**/
  source_summary/snapshot_path;每次回测关联 manifest_id;
- `backtest_runs` 增加:**manifest_id、code_commit、
  strategy_version、engine_version、dependency_lock_hash、
  universe_definition、universe_snapshot_path**(每日实际参与
  计算的股票池 Parquet——"all" 在不同年份不是同一集合);
- **哈希只能发现漂移,不能恢复数据**:严格复现用 `--snapshot`
  (Backup API 全量副本);默认级别为"漂移可检测 + 股票池可还原"。

明细(逐日净值、逐笔交易)存 `data/backtest/runs/run_<id>/` 下的
Parquet,`backtest_artifacts` 表管索引——**库管索引与摘要,
文件管明细**。

### 3.7 dividends — 分红事件(多日期,支撑两种口径)

| 列 | 类型 | 说明 |
|---|---|---|
| event_id | INTEGER PK | 自增;UNIQUE(symbol, source_event_id),源无 ID 用标准化键 |
| symbol | TEXT | 6 位代码 |
| announcement_date | TEXT | 方案公告日("历史时点预期"研究只认它) |
| record_date, ex_date, payment_date | TEXT | 股权登记/除权除息/派发日;预案类 ex_date 为 NULL |
| cash_dividend_per_share | REAL | 每股税前现金分红(已 ÷10) |
| bonus_shares, transfer_shares | REAL | 每股送股/转增(除权跳空校验、account adjust 用) |
| status | TEXT | announced / approved / implemented(状态推进更新 event_version,不当多笔分红) |
| event_version, revision_date, announcement_time | INT/TEXT | 方案可能多阶段推进,版本留痕 |
| source, fetched_at | TEXT | 留痕 |

"历史实际股息率"按 ex_date;"历史时点预期股息"只用
`announcement_date ≤ T` 的已公开方案,两种口径不混算
(DESIGN 第三篇 §8)。入库时做分红–除权跳空一致性校验(§4.1);
**同一除权日多个分派项目保留独立事件不合并**(dv_ttm 计算端再求和)。
入库路径:`quant ingest dividends`(东财 stock_fhps_detail_em,每 10 股
口径 ÷10;source_event_id 以报告期+预案公告日锚定,方案推进幂等更新
event_version+1,不当多笔分红)。

### 3.8 accounts / positions — 账户域(长期真源)

- `accounts`:account_id PK;name UNIQUE、kind(paper/live)、
  cash_fen(≥0)、created_at。paper/live 同构,仅 kind 不同;
- `positions`:**批次表**,lot_id PK;account_id FK、symbol FK、
  buy_date、shares(>0)、cost_price(>0,不含费)、buy_fee_fen。
  FIFO 按(buy_date, lot_id)消耗;可卖由 trading_calendar 推导。

JSON 过渡期双写一致性与真源迁移路径见 §3.5。

### 3.9 strategy_picks — 策略每日选股归档(004_strategy_picks.sql)

| 列 | 类型 | 说明 |
|---|---|---|
| pick_id | INTEGER PK | 自增 |
| day / strategy / params_hash | TEXT | 决策日 + 策略名 + 参数指纹(sha256 前 16 位) |
| params_json | TEXT | 产生该榜单的完整参数(可复现) |
| symbol / rank / score / reason | TEXT/INT/REAL/TEXT | 榜单明细,rank 从 1 起 |
| name / industry / close | TEXT/TEXT/REAL | 决策日可见的名称/行业/收盘(展示用快照) |
| universe_size / created_at | INT/TEXT | 股票池规模与计算时间 |

`UNIQUE(day, strategy, params_hash, symbol)`:同日同参数重算整组替换,
不同日/不同参数永久留痕。用途:① 选股缓存——全市场面板计算量大,
同日同参数直接读归档;② 历史再分析——逐日榜单可回溯对比策略漂移。
写入/读取:`Store.save_picks / picks_for / picks_history`;入口
`quant strategy picks [--refresh]`、`quant strategy history`、
`POST /api/strategy/picks`(传 `strategy` 单策略独立刷新)、
`GET /api/strategy/picks/history`。属派生输出,不进 data_manifests 指纹。

## 4. 数据入库层设计

数据分四层,职责自下而上:**数据源层**(provider 多源回退)→
**原始层**(原始响应可选落 `data/raw/` 供审计)→ **标准化层**
(统一代码/日期/字段/单位,质量校验 §4.1)→ **策略数据层**
(Store 的 point-in-time 视图)。策略/回测/实盘统一只读最上层,
不允许绕过 Store 直连数据源。

新模块 `data/store.py`(领域层,不依赖 CLI/API):

```python
class Store:
    def __init__(self, path: Path): ...          # 连接 + PRAGMA + 顺序迁移
    def backup(self, dest: Path) -> None: ...    # Backup API 在线备份

    # 写入:天然键表幂等 upsert;版本化/流水表 append
    def upsert(self, table: str, frame: pd.DataFrame) -> int: ...
    def append_reports(self, frame: pd.DataFrame) -> int: ...   # 变化→新 revision
    def append_advice(self, advice: dict, items: list[dict]) -> int: ...
    def record_plan(self, plan: dict, items: list, checks: list) -> int: ...
    def record_fill(self, fill: dict) -> int: ...               # external_fill_id 幂等
    def log_issue(self, issue: dict) -> int: ...
    def start_job(self, dataset: str, **kw) -> int: ...
    def finish_job(self, job_id: int, status: str, **counts) -> None: ...

    # PIT 读取(策略/回测/实盘唯一取数通道)
    def prices(self, symbols=None, start=None, end=None, adjust="hfq") -> DataFrame
    def cross_section(self, day: str) -> DataFrame      # 该日快照
    def earnings_asof(self, day: str) -> DataFrame      # 公告日 ≤ day 的最新版本
    def info_asof(self, day: str) -> DataFrame          # 历史名称/行业/ST
    def industry_asof(self, day: str) -> DataFrame      # 最近非空行业(日常行无行业时回退)
    def universe_asof(self, day: str) -> list[str]      # 当时可交易股票池
    def snapshot(self, day: str, snapshot_type="close") -> DataFrame
    def dividends_asof(self, day: str, implemented_only=True) -> DataFrame

    # 覆盖与版本
    def missing_trading_dates(self, symbol, start, end) -> list[str]
    def latest_date(self, table, symbol=None) -> str | None
    def make_manifest(self, tables, snapshot=False) -> int
    def status(self) -> dict                          # 各表行数/日期覆盖/缺口
    def issues(self, symbol=None, status=None) -> DataFrame
```

`earnings_asof` 是防未来函数的核心原语:对每只股票取
`announcement_date ≤ day` 的最新报告期,而不是"报告期 ≤ day"
——4 月底才公告的年报,3 月的回测里不允许用。

新 CLI 命令组 `quant ingest`(数据入库)与 `quant db`(库管理),
已落地,逐命令的参数与运维手册见 `docs/INGEST_GUIDE.md`:

```bash
quant ingest stocks                          # 更新股票列表
quant ingest stocks --archive                # 同时写 symbols_history(逐日积累退市/ST 历史)
quant ingest earnings --period 20251231      # 整批财务横截面(一次请求全市场)
quant ingest earnings --backfill 2018-2025   # 逐年逐季补历史(报告期自动枚举)
quant ingest daily --all --start 20180101    # 全 A 日线增量(断点续传)
quant ingest daily -s 600031 -s 600519       # 指定股票
quant ingest snapshot                        # 当日快照(收盘后手动或 cron)
quant ingest dividends --all                 # 分红送转事件(回放计分红/红利税的前提)
quant ingest dividends -s 600031             # 单股;--retry-failed 补漏
quant db status                              # 各表覆盖区间、缺口、库大小
quant db sync-ledger                         # 从 ledger.json 重建 fills 镜像
```

工程约束:

- **增量**:`latest_date` 查每股最后日期,只拉 `(last+1, today]`;
- **限速**:逐股请求间 `--pause`(默认 0.3s,与 track 一致),失败重试
  一次后跳过并记录,`quant ingest daily --retry-failed` 补漏;
- **断点续传**:全 A 首轮入库要数小时,随时 Ctrl-C,重跑自动接着补;
- **离线导入**:`quant ingest csv prices.csv --table daily_prices` 兼容
  已有 CSV 资产;
- **缺口检查**:`latest_date` 只定追加起点;中间缺口用
  `missing_trading_dates`(对照交易日历)检查;每次 ingest 同时
  **重校验最近 3–5 个交易日**(源可能修订近期数据),变化走
  revision/版本机制并记 issue;
- **任务留痕**:`ingestion_jobs` 记录数据集/区间/成功失败计数/状态,
  全市场首轮数小时中断后进度可见;任务表不代替逐股覆盖检查;
- **异常隔离**:suspicious 行落 `data_quality_issues` 表(不删除、
  不静默自动修正),`quant db issues [--symbol --status]` 查询;
- 调度建议:cron 每交易日 17:00 `ingest snapshot && ingest daily --all`,
  项目本身不内置调度器(保持工具属性)。

### 4.1 数据质量校验(入库时)

免费源易变、字段漂移常见,脏数据要挡在门口而不是流进策略:

- **分红–除权一致性**:分红明细的每个除权日,核对日线"前收盘 →
  除权日参考价"的跳空与分红/送转比例是否大致匹配;超阈值标记
  suspicious,不自动改数,留痕供人工判断;
- **行级 sanity**:价格 ≤ 0、volume < 0、change_pct 明显超出该板
  涨跌停幅度的行拒收并记入隔离清单;
- **跨源分歧**:同股同日多源价格分歧 > 1% 时告警,优先主源;
- `quant db status` 输出:各表覆盖区间、缺口日期、混源比例、
  suspicious 行清单——数据质量问题可见,而不是静默污染回测。

## 5. 策略历史验证(核心)

### 5.1 两层验证体系

**第一层:单票规则回放(已有,增强数据源)**
`quant replay` / `backtest.engine.simulate` 已支持成本、停牌、涨跌停。
改造点仅是价格来源:优先读库,库里没有再在线拉。回答
"这套买卖规则在这只票的历史上胜率如何"。

**第二层:组合级逐日回放(新增,回答用户真正的问题)**
新模块 `backtest/portfolio_sim.py`,把 DESIGN 第二篇的每日闭环在
历史上完整重演:

```
for 交易日 T in [start, end]:
    1. 取数(全部 point-in-time):
       prices_T   = 库内 ≤T 的日线(hfq 算收益,raw 算整手/涨跌停)
       factors_T  = earnings_asof(T) 拼 T 日快照(有则用,无则降级)
    2. 生成观点与建议:Strategy.evaluate(ctx_T) → Advice,
       再过风控层(止损止盈/黑名单)与执行层(槽位/预算/整手)
       —— 验证的就是实盘要用的同一个策略接口与同一套约束,
       不是另写一套"回测专用逻辑";AI/新闻类策略拒绝历史回放,
       自动转前向影子运行(DESIGN 第一篇 §5)
    3. 模拟成交:**默认 T+1 开盘价**(T 日收盘后算观点,不得按 T 收盘
       成交;--fill-at close 仅作敏感性对比),
       整手/现金/T+1/佣金/印花税与 ledger.record_fill 同一套规则;
       涨跌停/停牌(volume==0)当日不可成交,顺延或放弃(--on-blocked);
       可选滑点 --slippage(默认 0,口径同 engine.simulate)
    4. 记账:更新模拟台账,记录当日净值(现金 + 持仓市值)
输出:逐日净值曲线、全部成交、持仓变化、指标摘要 → backtest_runs
```

关键原则:**回测与实盘共用同一策略接口与同一约束实现**。
两边逻辑分叉是回测失真的头号来源;共用后"回测有效"才可能外推到实盘。
外部信息类策略回放时只读 external_events 归档(inputs_hash 锚定),
不重新发请求——"当时看到什么"比"现在能拉到什么"更重要。
影子运行期逐日记录"建议价 vs 次日实际可成交价",统计执行率与
真实滑点,反哺 --slippage 取值——滑点假设来自实测而非拍脑袋。

### 5.2 股票池与基准

- universe:**按日重建"当时可交易"的股票池**:`list_date ≤ T <
  delist_date`(symbols_history 归档),剔除 ST 区间(归档简称)与
  停牌(volume==0)——与实盘风控黑名单同一口径,回测/实盘不分叉;
  `--universe all` / `--universe hs300` 等指数成分(后续接 provider)
  / `--symbols-file` 自定义;
- 基准:股票池等权买入持有(数据自给自足,第一道检验:
  **跑不赢等权就没有存在价值**)+ 指数基准沪深300/中证500/中证1000
  (后续接指数日线,benchmark 模块统一管理);**按股票池选基准**,
  小盘策略对中证1000,不能所有策略都用沪深300。

### 5.3 评估指标(复用 risk_report 并扩展)

| 类别 | 指标 |
|---|---|
| 收益 | 累计/年化收益、相对基准超额 |
| 风险 | 年化波动、最大回撤、夏普(rf 默认 2%) |
| 交易 | 换手率、成交笔数、胜率、**盈亏比(均盈/均亏)**、平均持有天数、**费用占成交比** |
| 稳健 | 分年度收益、月度胜率、最长连亏 |

### 5.4 防过拟合流程(方法论,比代码更重要)

1. **样本内/外切分**:如 2018–2023 调参,2024–2026 只验证不调参;
   `quant validate --split 20240101` 自动输出两段指标对照;
2. **滚动 walk-forward**:每次用过去 N 年选参、未来 1 季度验证,
   滚动拼接出"参数也是动态选的"净值曲线——最接近实盘的检验;
3. **参数网格留痕**:所有 run 进 backtest_runs,`quant report compare
   run1 run2 ...` 出对照表;看了 50 组参数挑最好的那组,其"最优"
   很大程度是运气——报告默认附"共尝试 N 组参数"提示;
4. **成本敏感性**:同一参数跑 0 费/现实费/2 倍费三档,若现实费下
   超额消失,策略本质是在给券商打工;
5. 通过历史验证 ≠ 未来有效;上线后仍走 track/复盘闭环持续体检。

### 5.5 四种运行模式与影子跟踪(shadow)

四种模式**复用同一套策略/风控/执行链路**,区别只在数据与资金来源:

| 模式 | 数据 | 资金 | 用途 |
|---|---|---|---|
| Research 研究 | 历史库 | 无 | 探索因子、指标与参数 |
| Backtest 回测 | 历史库(point-in-time) | 模拟 | 验证历史有效性 |
| **Paper 模拟实盘** | 真实每日行情 | 模拟(独立台账 state) | 前向观察,**真实资金入场前必经** |
| Live 实盘 | 真实每日行情 | 真实账户 | 人工下单 + 成交回填 |

paper 模式 = `quant account init --state paper.json` + 同一套
plan/fill 流程,**零代码分叉**。

**shadow 模块**(独立,与现有 track 机制同构演进):

```bash
quant shadow run        # 当日各策略 Advice(含 AI)归档 + 参考价
quant shadow show       # 当前跟踪中的建议
quant shadow history    # 历史建议与跟踪结果
quant shadow evaluate   # 汇总各策略表现对比
```

每条建议自动跟踪:**5/20/60 交易日收益**、相对对应基准超额、
最大不利波动(MAE)/最大有利波动(MFE)、建议价 vs 次日实际可成交价
(执行率与滑点)。数据复用 advice 表 + 日线库,不另造一套记账。
**AI/新闻类策略只能靠此通道验证**;核心策略上实盘前也必须先完成
一段连续的 paper + shadow 验证。

### 5.6 CLI / API / Web 形态

```bash
quant validate --strategy rank_rotate --start 20200101 --end 20251231 \
    --weight roe=0.6 --weight pe_ttm=-0.4 --max-positions 10 \
    --stop-loss 0.08 --take-profit 0.2 --split 20240101
quant report list                  # 历次运行摘要
quant report show 12               # 单次运行:指标 + 净值曲线 + 交易明细
```

`--strategy` 即策略注册名(DESIGN 第一篇 §4);数据类策略
(factor_rank/momentum/breakout)走历史回放,AI/新闻类走 shadow 模式。

- API:`GET /api/db/status`、`POST /api/validate`(异步任务,轮询进度
  ——组合回放分钟级,不能同步阻塞)、`GET /api/runs`、`GET /api/runs/{id}`;
- Web:「数据管理」页签(库覆盖热力/缺口、入库按钮)与「策略验证」
  页签(参数表单、净值曲线复用 EquityChart、样本内外对照、runs 对比表);
- 「实盘账户」页签增加"计划 vs 成交"对照(执行率、实际滑点)。

## 6. 与现有模块的关系(迁移策略)

| 现有 | 变化 | 兼容性 |
|---|---|---|
| `provider.*` | 不动,仍是唯一在线取数入口 | ingest 调它,CLI 在线模式不变 |
| CSV 工作流 | 保留 | `plan --prices` 仍收 CSV;新增 `--from-db` 直接读库 |
| `signals_log.csv` | 迁入 signals 表 | track 优先读库,CSV 路径参数仍可用 |
| `replay` / `track` | 价格来源加"库优先" | 无库时行为与现在完全一致 |
| `ledger.json` | 过渡期真源(fill_id 幂等镜像) | 长期迁 SQLite 真源,JSON 只导入导出(`docs/SCHEMA.md` §2E) |
| `generate_plan` | 不改签名 | 组合回放直接复用 |

原则:**数据库是加速器与记忆体,不是新的必经之路**——没有库,
一切现有功能照常;有了库,更快、可复现、可回放。

## 7. 分期实施路线

与 DESIGN"实施顺序总览:五阶段与 MVP"对齐:

- **M0 模型冻结(先于一切入库)**:按本文 §3 与附录 A 定稿
  P0 表与 `001_initial.sql`,确认后再开始大规模积累——
  主键与版本设计积累数据后难以返工;
- **M1 数据地基(阶段一)**:`data/store.py` + ingest + `db status`
  + 数据质量校验(§4.1);每交易日归档快照与股票列表。
  验收:补全 5 年财务横截面 + 自选股日线,断点续传可用,
  每天稳定生成候选排名;
- **M2 组合回放(阶段二)**:`portfolio_sim.py` + `quant validate`
  + runs 归档(依赖策略接口 S1,见 DESIGN 第一篇 §7)。
  验收:同参数两次运行结果一致;费用/停牌/涨跌停约束有单测;
  默认 T+1 开盘成交;
- **M3 复盘闭环(阶段三/五)**:plans(decision_json)/fills 归档对照、
  shadow 模块(§5.5)、`quant report`、Web 页签;
- **M4 稳健性(贯穿阶段二/四)**:walk-forward、参数网格、成本敏感性报告。

每期独立可用,数据归档从阶段第一天就开始(数据越早存越值钱)。

建表顺序(按业务依赖,不是所有表第一天都建):

| 优先级 | 表/机制 | 理由 |
|---|---|---|
| **P0(入库前必须)** | schema_migrations、symbols、symbol_daily_info、symbols_history、trading_calendar、daily_prices、**snapshots(今天就开始归档)**、financial_reports、dividends、fills、data_manifests、backtest_runs | 版本化防前视;历史属性防污染;manifest 保可复现;fill_id 防成交冲突;快照/列表过期不候 |
| **P1** | advice/advice_items、plans/plan_items/plan_risk_checks、accounts/positions、signals、external_events、ingestion_jobs、data_quality_issues | 决策明细 SQL 化;采集任务可见;异常隔离 |
| **P2** | daily_prices_raw、adjustment_factors、backtest_artifacts、多账户/多券商扩展 | 审计增强与远期需求 |

迁移文件对应:`001_initial.sql`(P0)→ `002_decision_items.sql`(P1)
→ `003_audit_extensions.sql`(P2)→ `004_strategy_picks.sql`(选股归档)。

## 8. 已知偏差与诚实声明

| 偏差 | 影响 | 缓解 |
|---|---|---|
| **幸存者偏差** | 免费源无历史退市名单,历史池只剩"活到今天的",收益被高估 | 逐日归档 symbols_history 推断退市/ST(§3.1),归档期越长偏差越小;归档期之前无法根除,报告显著标注;指数成分历史名单可部分缓解 |
| **快照无历史** | PE/PB/市值因子在快照积累期之前不可用 | 历史验证降级为纯财务因子(earnings 可批量补);或接付费历史估值源 |
| **财务修正** | 归档前的历史版本补不回来 | financial_reports 版本化 + 公告日过滤(`docs/SCHEMA.md` §2C)防未来丢失;首次入库 revision_no=1,更早修订史标注缺失 |
| **行业/ST 历史** | 行业分类与 ST 状态随时间变化,用当前值回测过去即污染 | symbol_daily_info 逐日归档 diff;effective_date 为观察日近似;归档期前只有当前值,须标注 |
| **跨源拼接** | 东财/腾讯/新浪复权基准略有差异 | source 列留痕;同一股票尽量单源补全,`db status` 报告混源比例 |
| **成交价假设** | 收盘价成交是理想化假设 | `--fill-at next_open` 与 `--slippage` 可选;涨跌停/停牌拦截;影子期实测"建议价 vs 可成交价"校准滑点;成本敏感性三档 |
| **AI 前视偏差** | LLM 训练语料含未来,历史回放"AI 策略"必然虚高 | 拒绝历史回放,只允许前向影子运行;advice 全量留痕供事后审计 |
| **过拟合** | 参数挑出来的"好策略"可能是噪声 | §5.4 流程约束 + 尝试次数披露 |

## 9. 测试计划

- store:upsert 幂等、增量区间计算、`earnings_asof` 公告日边界
  (公告日当天可用/前一天不可用)、WAL 并发读;
- ingest:mock provider,断点续传、失败跳过与补漏、限速调用次数;
- portfolio_sim:手工构造 3 只票 × 10 日的迷你库,逐日断言现金/持仓/
  净值;停牌与涨跌停拦截;T+1;与 `ledger.record_fill` 约束一致性;
- 防前视:构造"公告日在 T 之后"的财务,断言 T 日计划看不到它;
- 可复现:同库同参数两次 validate,metrics 完全一致。
- 版本化:同报告期多修订,earnings_asof 按公告日取当时版本;
- fills:同日同价两笔不冲突;external_fill_id 幂等同步;对账一致;
- 覆盖:missing_trading_dates 检出中间缺口;近 3–5 日重校验触发 revision;
- shadow:5/20/60 日收益与 MAE/MFE 计算;参考价 vs 可成交价;
  paper 与 live 共用链路(同输入同 plan,仅 state 不同)。

## 10. 实施状态

- [x] 本设计文档(已合并核心数据模型冻结规范,采纳第三轮评审全部 P0 项)
- [x] M0:`src/freedomquant/data/migrations/001_initial.sql`(附录 A 全量 DDL,
  含 P1 决策/账户表与 ingestion_jobs/data_quality_issues,一次建齐避免
  早期反复迁移;schema_migrations 与 PRAGMA 由 Store 迁移器负责)
- [x] M1:`data/store.py`(幂等 upsert/财务版本化/PIT 读取/manifest)、
  `data/ingest.py`(CLI 与 API 共用编排层)、`quant ingest`
  (stocks/calendar/earnings/daily/snapshot)、`quant db`
  (status/issues/sync-ledger/backup/manifest)、
  API `/api/db/*` + `/api/ingest/{dataset}`、Web「数据管理」页签;
  测试锚定 tests/test_store.py / test_ingest.py / test_cli_ingest.py
- [x] M1.5 完整性闭环:`003_verification.sql`(data_verifications)、
  `Store.daily_gaps/trading_days/record_verification/verified_until`、
  `data/verify.py`(日历缺口 + 接口在线比对 + 修复 + 完整标记)、
  `collector.collect_catchup`(只补窗口缺口股)、`quant ingest catchup` /
  `quant db verify`、API `/api/db/verify` + `/api/collect?catchup_days=`、
  Web「补齐近期缺口」「校验完整性」;测试锚定 tests/test_verify.py
- [ ] M2:`backtest/portfolio_sim.py`、`quant validate`、runs 归档
- [ ] M3:plans/fills 归档对照、`quant report`、Web 页签
- [ ] M4:walk-forward 与稳健性报告

(与 `docs/DESIGN.md` 第二篇 §10 的台账实现并行推进,互不阻塞;
组合回放 M2 依赖台账领域层 ledger/planner 先落地。)

## 附录 A:建表 SQL(001_initial.sql)

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE schema_migrations (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

-- A 股票主数据
CREATE TABLE symbols (
    symbol      TEXT PRIMARY KEY,
    exchange    TEXT,
    list_date   TEXT,
    delist_date TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE symbol_daily_info (
    symbol         TEXT NOT NULL REFERENCES symbols(symbol),
    effective_date TEXT NOT NULL,
    name           TEXT,
    industry_code  TEXT,
    industry_name  TEXT,
    is_st          INTEGER NOT NULL DEFAULT 0 CHECK (is_st IN (0, 1)),
    is_listed      INTEGER NOT NULL DEFAULT 1 CHECK (is_listed IN (0, 1)),
    source         TEXT,
    PRIMARY KEY (symbol, effective_date)
);
CREATE TABLE symbols_history (
    date   TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name   TEXT,
    PRIMARY KEY (date, symbol)
);
CREATE TABLE trading_calendar (
    date           TEXT PRIMARY KEY,
    is_trading_day INTEGER NOT NULL CHECK (is_trading_day IN (0, 1))
);

-- B 行情数据
CREATE TABLE daily_prices (
    symbol         TEXT NOT NULL REFERENCES symbols(symbol),
    date           TEXT NOT NULL,
    adjust         TEXT NOT NULL CHECK (adjust IN ('', 'hfq')),
    open           REAL,
    high           REAL,
    low            REAL,
    close          REAL NOT NULL CHECK (close > 0),
    volume         INTEGER CHECK (volume >= 0),
    amount         REAL CHECK (amount >= 0),
    change_pct     REAL,
    trade_status   TEXT NOT NULL DEFAULT 'normal'
                   CHECK (trade_status IN ('normal', 'suspended', 'no_data')),
    source         TEXT,
    quality_status TEXT NOT NULL DEFAULT 'ok',
    revision       INTEGER NOT NULL DEFAULT 1,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (symbol, date, adjust)
);
CREATE INDEX idx_prices_date ON daily_prices(date);
CREATE TABLE snapshots (
    symbol         TEXT NOT NULL REFERENCES symbols(symbol),
    date           TEXT NOT NULL,
    snapshot_type  TEXT NOT NULL DEFAULT 'close'
                   CHECK (snapshot_type IN ('close', 'intraday')),
    snapshot_time  TEXT,
    name           TEXT,
    close          REAL,
    change_pct     REAL,
    volume         INTEGER,
    amount         REAL,
    turnover_rate  REAL,
    pe_dynamic     REAL,
    pe_ttm         REAL,
    ps_ttm         REAL,
    dividend_yield REAL,
    total_mv       REAL,
    float_mv       REAL,
    source         TEXT,
    quality_status TEXT NOT NULL DEFAULT 'ok',
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (symbol, date, snapshot_type)
);

-- C 基本面
CREATE TABLE financial_reports (
    report_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol            TEXT NOT NULL REFERENCES symbols(symbol),
    report_period     TEXT NOT NULL,
    announcement_date TEXT NOT NULL,
    available_at      TEXT NOT NULL,
    revision_no       INTEGER NOT NULL DEFAULT 1,
    basis             TEXT NOT NULL DEFAULT 'cumulative'
                      CHECK (basis IN ('cumulative', 'single')),
    eps               REAL,
    revenue           REAL,
    net_profit        REAL,
    bps               REAL,
    cashflow_ps       REAL,
    roe               REAL,
    gross_margin      REAL,
    revenue_yoy       REAL,
    revenue_qoq       REAL,
    net_profit_yoy    REAL,
    net_profit_qoq    REAL,
    source            TEXT,
    fetched_at        TEXT NOT NULL,
    UNIQUE (symbol, report_period, announcement_date, revision_no)
);
CREATE INDEX idx_financial_asof
    ON financial_reports(symbol, report_period, announcement_date);
CREATE TABLE dividends (
    event_id                INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol                  TEXT NOT NULL REFERENCES symbols(symbol),
    announcement_date       TEXT,
    announcement_time       TEXT,
    record_date             TEXT,
    ex_date                 TEXT,
    payment_date            TEXT,
    cash_dividend_per_share REAL CHECK (cash_dividend_per_share >= 0),
    bonus_shares            REAL,
    transfer_shares         REAL,
    status                  TEXT NOT NULL
                            CHECK (status IN ('announced', 'approved', 'implemented')),
    event_version           INTEGER NOT NULL DEFAULT 1,
    revision_date           TEXT,
    source                  TEXT,
    source_event_id         TEXT,
    fetched_at              TEXT NOT NULL,
    UNIQUE (symbol, source_event_id)
);
CREATE INDEX idx_dividends_ex ON dividends(symbol, ex_date);

-- D 策略决策
CREATE TABLE signals (
    signal_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_date  TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    entry      REAL,
    stop       REAL,
    high_n     REAL,
    vol_ratio  REAL,
    created_at TEXT NOT NULL,
    UNIQUE (scan_date, symbol)
);
CREATE TABLE advice (
    advice_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT NOT NULL,
    strategy    TEXT NOT NULL,
    params_json TEXT,
    inputs_hash TEXT,
    raw_json    TEXT,
    error       TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE advice_items (
    item_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    advice_id  INTEGER NOT NULL REFERENCES advice(advice_id),
    symbol     TEXT NOT NULL,
    side       TEXT NOT NULL CHECK (side IN ('entry', 'exit')),
    score      REAL,
    confidence REAL CHECK (confidence BETWEEN 0 AND 1),
    opinion    TEXT,
    reason     TEXT,
    urgency    TEXT
);
CREATE TABLE external_events (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    published_at    TEXT NOT NULL,
    kind            TEXT NOT NULL,
    symbols_json    TEXT,
    industries_json TEXT,
    title           TEXT,
    payload_json    TEXT,
    fetched_at      TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX idx_events_time ON external_events(published_at);

-- E 账户交易
CREATE TABLE accounts (
    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    kind       TEXT NOT NULL CHECK (kind IN ('paper', 'live')),
    cash_fen   INTEGER NOT NULL CHECK (cash_fen >= 0),
    created_at TEXT NOT NULL
);
CREATE TABLE positions (
    lot_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER NOT NULL REFERENCES accounts(account_id),
    symbol      TEXT NOT NULL REFERENCES symbols(symbol),
    buy_date    TEXT NOT NULL,
    shares      INTEGER NOT NULL CHECK (shares > 0),
    cost_price  REAL NOT NULL CHECK (cost_price > 0),
    buy_fee_fen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE plans (
    plan_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id            INTEGER NOT NULL REFERENCES accounts(account_id),
    plan_day              TEXT NOT NULL,
    strategy              TEXT NOT NULL,
    params_json           TEXT,
    decision_json         TEXT,
    cash_before_fen       INTEGER,
    cash_after_estimate_fen INTEGER,
    slots                 INTEGER,
    created_at            TEXT NOT NULL
);
CREATE TABLE plan_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL REFERENCES plans(plan_id),
    symbol  TEXT NOT NULL,
    side    TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    shares  INTEGER CHECK (shares >= 0),
    price   REAL,
    reason  TEXT,
    score   REAL,
    status  TEXT NOT NULL DEFAULT 'proposed'
            CHECK (status IN ('proposed', 'rejected', 'locked',
                              'executed', 'partial', 'expired'))
);
CREATE TABLE plan_risk_checks (
    check_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id   INTEGER NOT NULL REFERENCES plan_items(item_id),
    rule_name TEXT NOT NULL,
    passed    INTEGER NOT NULL CHECK (passed IN (0, 1)),
    detail    TEXT
);
CREATE TABLE fills (
    fill_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    external_fill_id      TEXT UNIQUE,
    account_id            INTEGER NOT NULL REFERENCES accounts(account_id),
    item_id               INTEGER REFERENCES plan_items(item_id),
    symbol                TEXT NOT NULL REFERENCES symbols(symbol),
    side                  TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    shares                INTEGER NOT NULL CHECK (shares > 0),
    price                 REAL NOT NULL CHECK (price > 0),
    fee_fen               INTEGER NOT NULL DEFAULT 0,
    buy_fee_allocated_fen INTEGER,
    realized_pnl_fen      INTEGER,
    cash_after_fen        INTEGER NOT NULL,
    filled_at             TEXT NOT NULL,
    broker_trade_id       TEXT UNIQUE,
    source                TEXT NOT NULL DEFAULT 'manual',
    created_at            TEXT NOT NULL
);
CREATE INDEX idx_fills_account_day ON fills(account_id, filled_at);

-- F 历史验证
CREATE TABLE data_manifests (
    manifest_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT NOT NULL,
    tables_json     TEXT,
    date_range_json TEXT,
    row_counts_json TEXT,
    content_hash    TEXT NOT NULL,
    source_summary  TEXT,
    snapshot_path   TEXT
);
CREATE TABLE backtest_runs (
    run_id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy               TEXT NOT NULL,
    strategy_version       TEXT,
    params_json            TEXT NOT NULL,
    universe_definition    TEXT,
    universe_snapshot_path TEXT,
    start_date             TEXT,
    end_date               TEXT,
    manifest_id            INTEGER REFERENCES data_manifests(manifest_id),
    code_commit            TEXT,
    engine_version         TEXT,
    dependency_lock_hash   TEXT,
    metrics_json           TEXT,
    artifacts_path         TEXT,
    created_at             TEXT NOT NULL
);
CREATE TABLE backtest_artifacts (
    artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES backtest_runs(run_id),
    kind        TEXT NOT NULL,
    path        TEXT NOT NULL,
    format      TEXT
);
CREATE TABLE ingestion_jobs (
    job_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset       TEXT NOT NULL,
    start_date    TEXT,
    end_date      TEXT,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'done', 'partial', 'failed')),
    total_count   INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failed_count  INTEGER NOT NULL DEFAULT 0,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    error_message TEXT
);
CREATE TABLE data_quality_issues (
    issue_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset     TEXT NOT NULL,
    symbol      TEXT,
    trade_date  TEXT,
    issue_type  TEXT NOT NULL,
    severity    TEXT NOT NULL DEFAULT 'warn',
    source      TEXT,
    raw_value   TEXT,
    description TEXT,
    status      TEXT NOT NULL DEFAULT 'unresolved'
                CHECK (status IN ('unresolved', 'resolved', 'ignored')),
    created_at  TEXT NOT NULL
);
```

## 附录 B:完整性校验表(003_verification.sql)

`quant db verify` 的结果留痕。`status='complete'` 的行即
"某数据集截至 end_date 已核验完整"的标记;`Store.verified_until()`
取最近一次 complete 的 end_date,`db status` 与 Web 数据页展示。

```sql
CREATE TABLE data_verifications (
    verify_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset         TEXT NOT NULL,          -- 目前为 daily_prices
    symbol          TEXT,                   -- NULL = 全市场;单股校验记代码
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('calendar', 'online')),
    status          TEXT NOT NULL CHECK (status IN ('complete', 'gaps', 'mismatch')),
    checked_symbols INTEGER NOT NULL DEFAULT 0,
    gap_count       INTEGER NOT NULL DEFAULT 0,
    mismatch_count  INTEGER NOT NULL DEFAULT 0,
    detail_json     TEXT,                   -- 缺口/差异/停牌确认/修复明细(各 capped)
    created_at      TEXT NOT NULL
);
CREATE INDEX idx_verifications_lookup
    ON data_verifications(dataset, status, end_date);
```

口径约定(详见 `docs/INGEST_GUIDE.md` §4.7):

- **calendar**:逐股对照 trading_calendar 找内部缺口;无历史股票单列
  no_history,不算内部缺口但阻止 complete;
- **online**:全部缺口股 + 抽样干净股与接口比对;库缺且接口也无 →
  停牌确认,解除缺口;收盘价差 > 0.001 元 → value_mismatch;
  库多行 → extra_rows(不自动删);
- **--repair**:有意覆盖写,明细留痕 detail_json,触发的 revision
  issue 一并闭环;extra_rows 不修复;
- complete 的语义 = 离线全量无缺口 + 无 no_history + 无未解决差异
  (online 模式下缺口股均经接口确认)。
