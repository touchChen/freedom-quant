# 数据入库指南:quant ingest / quant db / quant collect 命令手册

本文是本地数据库入库功能的**操作手册**,覆盖每个命令的参数、行为、
示例与常见问题。设计原理(表结构、point-in-time、版本化)见
`docs/DATABASE_VALIDATION.md`;本文只讲"怎么用、会发生什么"。

## 1. 概览

FreedomQuant 用一个本地 SQLite 文件积累历史数据,供后续策略验证与
复盘使用:

- **默认位置**:`data/processed/freedomquant.db`(已 gitignore,不入库);
- **建库建表**:`quant db init` 显式创建库文件并执行全部建表迁移;
  任何 `quant ingest` 命令也会自动完成同样的事,无需手工初始化;
- **所有命令支持 `--db PATH`** 切换数据库文件(如测试库、分年度库);
- **幂等**:同一命令重复执行不会产生重复数据——天然键表按主键覆盖,
  财务表数值不变则跳过,成交流水按外部 ID 去重;
- **留痕**:每次批量入库写一条 `ingestion_jobs` 任务记录(成功/失败计数);
  数据异常不删除、不静默修正,统一记入 `data_quality_issues`,
  用 `quant db issues` 查看;
- **失败退出码**:数据源失败/参数错误时退出码非 0,可直接用于脚本判断。

数据流向分两条:

- **写路径**:`AkShare 数据源(多源回退) → 标准化(统一代码/日期/单位) →
  Store(SQLite)`,编排逻辑在 `src/freedomquant/data/ingest.py`,
  由 `ingest`/`collect` 命令与 API 入库端点触发;
- **读路径**:CLI 的行情/财务/横截面/扫描等命令与 Web 数据页签默认
  **只读本地 SQLite**,库内无数据或显式 `--refresh` 时才联网抓取并立即
  落库,再从库中读出返回(见 §10)。读服务在
  `src/freedomquant/data/repository.py`,CLI、API、Web 共用同一套。

## 2. 快速上手(推荐顺序)

```bash
# ⓪ 建库建表(可选:后续任何 ingest 命令也会自动建库)
quant db init

# ① 股票列表 + 当日股票池归档(后续 --all 日线依赖它)
quant ingest stocks --archive

# ② 交易日历(T+1 判定与缺口检查的基准,一次即可,建议每年更新)
quant ingest calendar

# ③ 财务横截面:先补历史,再按期跟进(一次请求覆盖全市场)
quant ingest earnings --backfill 2018-2025
quant ingest earnings --period 20250930

# ④ 日线:先自选股试跑,再全市场(首轮数小时,可随时 Ctrl-C 续传)
quant ingest daily -s 600031 -s 600519 --start 20180101
quant ingest daily --all --start 20180101

# ⑤ 当日快照(PE/PB/市值等历史无法回补,越早开始积累越值钱)
quant ingest snapshot

# ⑥ 分红送转事件(回放计分红/红利税的数据前提;全市场约 1 小时,可中断重跑)
quant ingest dividends --all

# 检查覆盖与质量
quant db status
quant db issues --status unresolved
```

之后每个交易日收盘后重复 ①(带 `--archive`)、④(`--all`,无需 `--start`)、
⑤ 即可,见 §5 日常运维。
⑥ 分红不必每日跑:方案推进/新除权是低频事件,每周或每月跑一次
`quant ingest dividends --all` 即可(幂等,未变事件自动跳过)。
这三步已打包成一条命令:`quant collect run --once`(股票列表 + 日历 +
全市场日线增量 + 今日快照,跑完即退出);Web「数据管理」页签的
「一键更新今日数据」按钮与之完全等价,见 §7。
**漏更了几天**用 `quant ingest catchup`:只补回看窗口内有缺口的股票,
已跟上的一个请求都不发(见 §3.6);补完跑 `quant db verify` 校验并
打上"完整至某日"标记(见 §4.7)。

## 3. quant ingest:数据入库

### 3.1 ingest stocks — 股票列表

```bash
quant ingest stocks [--archive] [--db PATH]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--archive` | 关闭 | 同时把当日全市场股票列表归档进 `symbols_history` |
| `--db PATH` | `data/processed/freedomquant.db` | 数据库文件 |

**行为**:

- 数据源:交易所官方列表优先,失败回退东财现货快照(provider 内置);
- 写入 `symbols`(身份:代码/交易所/创建时间,交易所按代码前缀推断:
  6→SH、0/3→SZ、4/8/9→BJ)、`symbol_daily_info`(当日名称与 ST 状态,
  名称含 "ST" 即标记);已存在的身份不覆盖;
- `--archive` 追加当日 `symbols_history` 归档。**这是防幸存者偏差的
  关键**:逐日积累后,才能还原"历史某天市场上有哪些股票",
  退市/摘牌通过归档差分推断。建议每个交易日都带 `--archive`。

**输出示例**:`股票列表入库：共 5400 只,新增身份 12,归档 5400 行`。
重跑时"新增身份"为 0 属正常(幂等)。

### 3.2 ingest calendar — 交易日历

```bash
quant ingest calendar [--db PATH]
```

**行为**:拉取新浪交易日历(`tool_trade_date_hist_sina`),写入
`trading_calendar`(date, is_trading_day=1),覆盖历史与当年全年,
按日期去重升序。**缺口检查 `missing_trading_dates` 依赖此表**,
日历为空时会明确报错提示先执行本命令。跨年后建议重跑一次
(接口会带上新一年的交易日)。

### 3.3 ingest earnings — 财务横截面

```bash
quant ingest earnings --period 20250930 [--db PATH]
quant ingest earnings --backfill 2018-2025 [--db PATH]
```

| 参数 | 说明 |
|---|---|
| `--period YYYYMMDD` | 单个报告期,如 20250930;与 `--backfill` 二选一 |
| `--backfill YYYY-YYYY` | 年份区间,自动展开为逐季报告期(0331/0630/0930/1231);2018-2025 即 32 个报告期 |

**行为**:

- 每个报告期一次批量请求(东财业绩报表 `stock_yjbb_em`),一股一行
  覆盖全市场,比逐股拉财报快几个数量级;
- 写入 `financial_reports`,**append-only 版本化**:
  - 同股同报告期数值完全一致 → 跳过(重跑幂等);
  - 数值变化(更正公告)→ 追加 `revision_no+1` 的新版本,旧版本保留;
  - 缺少公告日的行**拒收**并记 issue(PIT 依赖公告日,宁缺毋假);
- `announcement_date`(市场何时知道)与 `available_at`(系统何时抓到)
  分开存储;后续回测取数走 `earnings_asof`,只允许"公告日 ≤ 决策日"
  的版本可见,防止未来函数;
- 比率字段(ROE/同比/环比/毛利率)统一**小数口径**(0.08 即 8%);
- 行业写入当日 `symbol_daily_info`(行业分类随时间变化,历史归历史);
- **A 股范围过滤**:东财业绩报表混有新三板/B 股,入库前过滤——
  主板/创业板/科创板代码模式(60/00/30/68,含已退市个股)保留;
  北交所等其余代码仅保留出现在股票池归档中的。因此 `symbols` 行数
  = 当日 A 股列表 + 历史财报中出现过的退市/暂缺 A 股,略多于今日列表;
- 单个报告期请求失败不中断整批:记 issue 后继续下一个,
  结束时汇总"无数据报告期"与"失败报告期"。

**注意**:业绩报表接口通常只覆盖近年报告期,过早的年份可能返回空,
输出里会列为"无数据报告期",属数据源限制而非错误。

### 3.4 ingest daily — 日线增量

```bash
quant ingest daily -s 600031 -s 600519 --start 20180101 [--db PATH]
quant ingest daily --all [--start YYYYMMDD] [--end YYYYMMDD] \
    [--adjust raw|hfq|both] [--pause 0.3] [--db PATH]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `-s / --symbol` | — | 股票代码,可重复;与 `--all` 二选一 |
| `--all` | 关闭 | 库内全部股票(来自股票池归档,需先 `ingest stocks --archive`) |
| `--retry-failed` | 关闭 | 只重跑未解决的取数失败股票(一键补漏);与 `-s`/`--all` 互斥 |
| `--start YYYYMMDD` | 无 | 拉取起点;**每股首次入库必须提供**,之后可省略 |
| `--end YYYYMMDD` | 今天 | 拉取终点 |
| `--adjust` | `both` | `raw` 不复权 / `hfq` 后复权 / `both` 双口径 |
| `--pause` | `0.3` | 逐股请求间隔秒数(限速防封) |

**行为**:

- **增量与断点**:按"每股 × 每复权口径"分别查最后日期定追加起点。
  某口径缺失(如上次 raw 写完、hfq 未写就中断)时,用另一口径的
  最早日期推断上市起点补齐,不会永远漏掉;
- **重校验**:每次同时重拉最近约 5 个交易日(往前多取自然日覆盖
  周末/长假)——数据源可能修订近期行情。修订不静默覆盖:
  `revision+1` 并记 issue(`issue_type=revision`,保留旧值);
  显式传 `--start` 时,实际起点取 `--start` 与重校验窗口起点中较晚者;
- **断点续传**:全 A 首轮要数小时,随时 Ctrl-C,重跑自动从各股
  断点接着补,已入库部分不重拉;
- **失败处理**:单股失败自动重试一次,仍败则记 issue 后跳过,
  不中断整批;补漏成功后该股历史 `fetch_failed` 自动标记 resolved。
  结束后 `quant ingest daily --retry-failed` 一键重跑全部失败股票;
- **中断与进度**:Ctrl-C 会把任务标记 partial 并保存进度;进程被杀
  留下的滞留 running 任务会在下次同类任务启动时自动标记中断。
  任务表逐股刷新成功/失败计数,长任务进度实时可见;
- **双口径用途**:`raw`(adjust='')供真实交易价、股息率、账户估值;
  `hfq` 供收益率与技术指标。**不存前复权**——前复权历史价随新除权
  事件整体漂移,无法长期积累;
- 单位归一化:成交量统一"手",涨跌幅/换手率百分数口径,
  跨源(东财→腾讯→新浪)回退由 provider 处理,`source` 列留痕。

**耗时参考**:每股每口径一次请求,5400 只 × 双口径 × 0.3s 间隔,
首轮约 1–2 小时(不含接口响应时间);日常增量很快(只拉最近几天)。

**全历史回填与后台运行**:A 股最早交易日为 1990-12-19,
`--start 19901219` 即"上市以来全部";腾讯回退源按年分页,
老股票单股可达 10 秒,全市场全历史需数小时,建议脱离终端后台运行:

```bash
setsid quant ingest daily --all --start 19901219 --pause 0.3 \
    > logs/ingest_daily_full.log 2>&1 < /dev/null &
quant db status        # 随时查看覆盖进度(WAL 支持边写边读)
```

**东财限流熔断**:命中 push2 限流后,provider 自动开启 40 分钟冷却,
期间日线直走腾讯/新浪、快照快速失败并提示剩余冷却时间,
避免批量任务逐股撞墙延长封禁;冷却结束后自动恢复东财优先。

### 3.5 ingest snapshot — 当日快照

```bash
quant ingest snapshot [--db PATH]
```

**行为**:一次批量请求(东财现货快照)写入当日 `snapshots`
(snapshot_type='close'):最新价、涨跌幅、成交量额、换手率、
动态 PE、PB、总/流通市值。

**注意**:

- 快照**只能反映当前**,历史某日的 PE/PB/市值没有免费批量接口,
  **过期不候**——从使用第一天就开始逐日积累;
- 源缺少的字段(pe_ttm/ps_ttm/dividend_yield 等)留 NULL,绝不造数;
  停牌/无成交标的最新价为 NaN 同样留 NULL;
- 建议 cron 每交易日收盘后执行(见 §5);盘中执行也可以,但
  `snapshot_time` 会如实记录采集时刻,复盘时注意口径。

### 3.6 ingest catchup — 补齐近期漏更

```bash
quant ingest catchup                     # 回看最近 10 个自然日,只补有缺口的股票
quant ingest catchup --days 30           # 长假后/漏更较久,扩大回看窗口
quant ingest catchup --end 20261211      # 指定窗口截止日(默认今天)
quant ingest catchup --workers 6 --pause 0.5
```

**适用**:几天没跑更新(cron 停了/机器关机),一条命令把落下的交易日补上。

**行为**(与常驻采集器共用 PID 守卫,互斥,不会双写日线):

1. 刷新股票列表(带当日归档)与交易日历(失败只警告,用库内数据继续);
2. 对照交易日历批量检查回看窗口内每只股票的日线缺口
   (`Store.daily_gaps`,两条 SQL 扫全表,秒级);
3. **只对有缺口的股票**并行重取整个窗口(限速/源轮询/断点续传与
   `collect` 完全一致);已跟上的股票一个请求都不发;
4. 窗口截止日是今天时顺手抓当日快照。

**与 `ingest daily --all` / `collect run --once` 的区别**:后两者每轮
对全部股票重取最近校验窗口(约 5583×2 个请求);catchup 先找洞再取数,
请求量只与缺口成正比——上次只有几十只失败时,补漏快一个数量级。

**输出**:窗口区间、检查/缺口/无历史只数、补取成功数与写入行数、
仍然缺失的日期(停牌或取数失败)。停牌造成的"缺口"接口也没有数据,
用 `quant db verify --online` 比对确认后即可解除(见 §4.7)。
库内完全无历史的股票不会被 catchup 补全(那是历史回填),
用 `ingest daily --all --start 19901219`。

### 3.7 ingest dividends — 分红送转事件

```bash
quant ingest dividends -s 600031            # 单股(全史一次拉取)
quant ingest dividends --all                # 全市场(约 5600 次请求,可中断重跑)
quant ingest dividends --retry-failed       # 一键补漏取数失败的股票
quant ingest dividends --all --pause 0.5    # 放慢节奏避免限流
```

**用途**:历史回放(`replay`)计分红/红利税、dv_ttm 与高股息研究的数据
前提。写入 `dividends` 表(字段/主键/索引见 `docs/SCHEMA.md` §2C 与
`docs/DATABASE_VALIDATION.md` §3.7):一事件一行,多日期(预案公告/
股权登记/除权除息/派发)、**每股**税前派息(源"每 10 股"口径 ÷10)、
每股送股/转增、状态(announced/approved/implemented)。

**行为**:

- 数据源:东财 `stock_fhps_detail_em`(单股分红送配全史);
  "不分配不转增"行跳过;
- **幂等**:按 `(symbol, source_event_id)` 去重(以报告期+预案公告日
  锚定),重跑未变事件直接跳过;方案推进(预案→股东大会→实施)
  原地更新 `event_version+1` 并记 `revision_date`,同一方案不当多笔分红;
- 单股失败重试一次后跳过并记 `data_quality_issues`(dataset='dividends'),
  `--retry-failed` 补漏;成功自动解决该股历史失败记录;
- 任务进度写 `ingestion_jobs`(dataset='dividends'),`quant db status`
  可见;Ctrl-C 中断任务标 partial,重跑同一命令幂等续传;
- 逐股请求间隔 `--pause`(默认 0.3 秒)限速。

**Web**:「数据管理」→「数据更新」→「全市场分红采集」:后台进程跑
`quant ingest dividends --all`(等价 `POST /api/collect?dividends=true`),
进度/日志/停止与一键更新同一套面板;分红用独立 PID 守卫
(dividends.pid),**可与日线采集并行**,同类任务互斥。
单股补录在「单项入库」→ 输入代码点「入库分红(单股)」
(等价 `POST /api/ingest/dividends?symbol=...`)。

**注意**:表里存的是**税前**派息;红利税不在表里,由回放按持股期限
差异化计算(≤1 月 20%、1 月~1 年 10%、>1 年免,卖出时补扣)。
除权日未实施的预案(ex_date 为空)不会进入回放分红计算。

## 4. quant db:数据库管理

### 4.1 db init — 建库建表

```bash
quant db init [--db PATH]
```

**行为**:

- 创建数据库文件(默认 `data/processed/freedomquant.db`,父目录自动
  创建),设置 WAL/外键等 PRAGMA,按序执行
  `src/freedomquant/data/migrations/*.sql` 建表迁移
  (001 即附录 A 的 23 张业务表 + schema_migrations);
- **幂等**:库已存在时只补执行未应用过的迁移,已有数据不动;
- 输出示例:`数据库已创建：data/processed/freedomquant.db(schema v3,共 25 张表)`;
- 这一步**不联网、不取数**,纯本地操作;建表 SQL 的物理执行由
  Python 标准库 `sqlite3` 完成(`Store._migrate`),无需安装 SQLite
  命令行工具。

### 4.2 db status — 覆盖状态

```bash
quant db status [--db PATH]
```

输出:库路径/大小/schema 版本/未解决 issue 数,各表行数,
日线、快照、股票池归档的覆盖区间(起始/截止/股票数)。
库文件不存在时退出码 1 并提示先 `ingest stocks`。
**注意**:覆盖区间只报"最早到最晚",中间缺口用
`quant db verify`(对照交易日历,见 §4.7)检查。
输出末尾还会展示最近一次完整性校验标记
(`日线已验证完整至 …`,来自 `db verify` 的"完整"记录)。

### 4.3 db issues — 质量隔离清单

```bash
quant db issues [-s 600031] [--status unresolved|resolved|ignored] \
    [--limit 50] [--db PATH]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `-s / --symbol` | 全部 | 按股票过滤 |
| `--status` | 全部 | `unresolved` 待处理 / `resolved` 已处理 / `ignored` 已忽略 |
| `--limit` | 50 | 显示最近 N 条 |

常见 `issue_type`:`fetch_failed`(取数失败,重跑补漏)、
`invalid_rows`(源返回 close<=0/负量额等坏行,已剔除留痕,不中断任务)、
`revision`(源修订了已入库行情,旧值保存在 raw_value)、
`missing_announcement_date`(财报缺公告日被拒收)、
`missing_start`(新股未给 `--start`)。
异常记录永不自动删除;确认无害后用 `quant db ignore` 批量标记为
`ignored`(见下),补漏成功则由系统自动 `resolved`。

**批量忽略:`quant db ignore`**

```bash
quant db ignore --type revision --dry-run   # 先预览匹配多少条(不修改)
quant db ignore --type revision             # 忽略全部行情修订(hfq 漂移,通常无害)
quant db ignore --type fetch_failed --prefix 920   # 忽略北交所取数失败(源头缺数据)
quant db ignore -s 600031 --type invalid_rows      # 按代码+类型精确忽略
```

| 参数 | 说明 |
|---|---|
| `-t / --type` | 按 issue_type 过滤(revision/fetch_failed/invalid_rows/…) |
| `-s / --symbol` | 按精确代码过滤 |
| `--prefix` | 按代码前缀过滤,如 `920`(北交所) |
| `--dataset` | 按数据集过滤,如 daily_prices |
| `--dry-run` | 只返回匹配条数,不修改 |

**至少给一个过滤条件**(否则拒绝,避免误把全部问题一键忽略);
只改 `unresolved`,已 `resolved`/`ignored` 的不动。忽略后
`db status` 与 Web 的"未解决问题"计数随之下降。
典型场景:全市场回填后 `revision`(hfq 随新除权整体漂移)与
北交所 `fetch_failed`(现有源覆盖不到)占绝大多数,确认无害后批量忽略,
把计数降到真正待处理的水平。

### 4.4 db sync-ledger — 台账镜像

```bash
quant db sync-ledger [--state data/processed/ledger.json] [--db PATH]
```

把实盘台账 JSON 的成交流水镜像进 `fills` 表:

- **JSON 仍是真源**(第一版),数据库是镜像,便于 SQL 复盘统计;
- **幂等**:每笔流水按"账户名 + 内容哈希"生成 `external_fill_id`,
  重复 sync 输出"跳过 N 笔",不产生重复行;
- 资金按**整数分**入库(`fee_fen/cash_after_fen/realized_pnl_fen`),
  避免浮点尾差;账户名取 `--state` 文件名(如 `ledger`、`paper`),
  多账户互不混淆;账户现金以 JSON 为准更新。

建议每次 `quant account fill` 之后顺手 sync 一次。

### 4.5 db backup — 在线备份

```bash
quant db backup [--dest PATH] [--db PATH]
```

`--dest` 缺省为 `data/backtest/backups/backup_<时间戳>.db`。
**WAL 模式下不能只复制 .db 文件**(还有 -wal/-shm 两个伴随文件),
本命令走 SQLite Backup API,产物是完整一致的独立副本,可直接
用 `--db` 打开。建议全市场首轮入库完成后、以及每次大回填后备份。

### 4.6 db manifest — 数据版本指纹

```bash
quant db manifest [--snapshot] [--db PATH]
```

生成一条 `data_manifests` 记录:涉及表的行数、日期区间、
**内容哈希**(sha256)。两次回测之间哈希不变 ⇒ 数据没动过。

- 哈希只能证明"数据是否变过",**不能恢复历史数据**;
- `--snapshot` 同时用 Backup API 落一份整库副本到
  `data/backtest/manifests/manifest_<编号>.db`,才是真正的可复现快照;
- 建议每次正式回测/验证前执行 `quant db manifest --snapshot`,
  后续 `backtest_runs` 关联该 manifest 编号(见 DATABASE_VALIDATION §5)。

### 4.7 db verify — 完整性校验与"完整至某日"标记

```bash
quant db verify                          # 离线:对照交易日历查缺口(秒级)
quant db verify --online                 # 在线:缺口股 + 抽样 20 只与接口比对
quant db verify --online --repair        # 确认缺失/收盘价差异直接用接口数据修复
quant db verify --online --sample 0      # 全市场逐股比对(请求量大,数小时)
quant db verify -s 600031 --start 20240101 --end 20261211
```

**两档口径**:

- **离线(calendar)**:默认窗口 = 库内最早日线 ~ 最近交易日,逐股对照
  交易日历找"已有历史内部的洞 + 最近没跟上";库内完全无数据的股票
  单列 no_history(需先历史回填,不算内部缺口);
- **在线(online)**:对**全部缺口股 + sample 只随机干净股**(seed=42 可复现)
  拉取接口同窗口不复权数据逐日比对:
  - 库缺且接口有 → 确认缺失(`--repair` 直接补写);
  - 库缺且接口也无 → 停牌等真实无数据,**解除该缺口**;
  - 同日收盘价差 > 0.001 元 → 记 `value_mismatch`(`--repair` 用接口值覆盖);
  - 库比接口多行 → 记 `extra_rows`(保留留痕,不自动删)。

**标记**:全部通过(无缺口、无 no_history、无未解决差异)时写入
`data_verifications` 一条 `status='complete'` 记录,即
"**日线已核验完整至 end_date**";`db status` 与 Web 数据页展示该标记。
未通过则退出码 1(可接 cron 告警),并给出缺口/差异明细与修复建议。

**全量校验/修复**:`quant db verify --online --sample 0 --repair` 对**全部股票**
逐股拉接口同窗口数据,补齐内部历史缺口、回填 no_history 股、覆盖收盘价差异
(请求量大,数小时)。Web「数据管理 → 数据库维护 → 全量在线校验(后台)」
等价于该命令,脱离终端后台跑,进度见「数据更新」日志,可随时「停止」;
与常驻采集互斥(先停止采集再启动)。离线「校验完整性」本身已扫全历史,
"缺口 N 天"是全历史内部缺口总数,并非只查近期。

**注意**:

- 在线比对只覆盖被抽查的股票;"complete + online" 的含义是
  离线全量无缺口 + 抽样比对无差异 + 缺口股全部经接口确认;
- `--repair` 是有意的覆盖写:修复明细留痕在 `data_verifications.detail_json`,
  触发的行情修订 issue 一并闭环;
- 历次校验结果可在 Web「浏览数据表 → data_verifications」回看。

## 5. 日常运维建议

项目不内置调度器(保持工具属性),用 cron 即可:

```cron
# 每交易日 17:00(收盘后):归档列表 → 增量日线 → 当日快照
0 17 * * 1-5 cd /path/to/freedom-quant && \
    quant ingest stocks --archive && \
    quant ingest daily --all && \
    quant ingest snapshot >> logs/ingest.log 2>&1
```

- 非交易日执行无害:日线增量为空、快照仍是上一交易日口径,幂等不重复;
- cron 漏跑了几天:`quant ingest catchup` 一条命令补齐(只取有缺口的
  股票,见 §3.6),不必全市场重扫;
- 财报季(4/8/10 月底)追加 `quant ingest earnings --period <最新报告期>`;
- 每周看一次 `quant db status` 与 `quant db issues --status unresolved`,
  并跑 `quant db verify --online` 校验完整性、更新"完整至某日"标记;
- 怀疑中间有缺口时,用 Python 一行检查:
  `Store(db).missing_trading_dates("600031", "2020-01-01", "2026-12-13")`,
  然后对该股重跑 `ingest daily --start <缺口起点>`。

不想配 cron、希望进程常驻自动轮询时,用下一节的 `quant collect`。

## 6. quant collect:后台常驻采集器

`quant ingest` 是"手动跑一次"的工具;`quant collect` 在此之上包了一层
**常驻循环 + 多线程 + 防限流**,适合让机器长期自动积累数据。

### 6.1 工作机制

每一轮循环依次执行(单步失败只记日志,等下一轮自动重试,进程不退出):

1. **股票列表 + 交易日历**:每天首轮更新一次(列表自动归档当日股票池);
2. **日线增量**:对当日股票池并行采集,规则与 `ingest daily --all` 完全一致
   (按股×口径断点续传、重校验最近 5 个交易日、失败留痕、成功自动闭环);
3. **收盘快照**:PE/PB/市值等横截面字段归档。

三层防限流设计(实现见 `src/freedomquant/data/collector.py`):

- **全局限速**:`--pause` 是任意两次请求之间的最小间隔(秒),由线程安全的
  `RateLimiter` 统一排队——开再多 worker 也不会放大请求频率,只是把
  "等待间隔"与"网络耗时"重叠起来提高吞吐;
- **数据源轮询**:逐任务轮换起始源 em→tx→sina / tx→sina→em / sina→em→tx,
  把请求压力摊到三家;任一源失败仍走 provider 内部回退链,单任务失败
  重试一次后跳过并记 `fetch_failed`,下一轮自动补漏;
- **熔断协同**:东财 push2 家族被限流后进入约 40 分钟冷却(provider 层维护),
  冷却期内所有请求自动跳过东财直走腾讯/新浪,不会反复撞墙加重封禁。

写库安全:worker 线程**只做网络请求**,所有 SQLite 读写都在主线程完成
(Store 是单连接,不能跨线程共享);单股全部口径就绪后一次性落库。
源返回的坏行(close<=0、负成交量/额)会被剔除并记 `invalid_rows` 留痕,
不会因个别脏数据触发数据库 CHECK 约束把整个任务打断;
常驻循环对任何单步异常都只记日志、等下一轮重试,进程不退出。

### 6.2 collect run — 前台运行

```bash
quant collect run --once              # 只跑一轮就退出,适合先验证配置
quant collect run                     # 常驻:默认每 1800 秒一轮,Ctrl-C 退出
quant collect run --workers 6 --pause 0.5 --interval 3600
```

| 选项 | 默认 | 说明 |
| --- | --- | --- |
| `--once` | 关 | 只执行一轮后退出(调试/验证用) |
| `--interval` | 1800 | 两轮之间的间隔秒数 |
| `--workers` | 4 | 并行取数线程数(1~16;受全局限速约束,不会加速请求) |
| `--pause` | 0.3 | 任意两次请求的最小间隔秒数(全局,防限流的关键) |
| `--start` | 19901219 | 库内无历史的新股从该日期补全历史;已有历史的股票不受影响 |
| `--db` | 默认库 | SQLite 路径 |

Ctrl-C / SIGTERM 都是干净退出:取消未开始的任务,当前任务标记 `partial`,
已入库进度保留,重启后自动续传。

### 6.3 collect start / stop / status — 后台进程管理

```bash
quant collect start                   # 脱离终端的后台进程(start_new_session)
quant collect status                  # 进程状态 + 最近日志 + 最新日线任务进度
quant collect stop                    # SIGTERM 干净退出,进度保存
```

- `start` 透传 `--interval/--workers/--pause/--start/--db` 给 `collect run`;
- 日志追加写 `logs/collect.log`;PID 文件在数据库同目录 `collect.pid`;
- 已在运行时重复 `start` 会拒绝(退出码 1),先 `stop` 再启动;
- `stop` 发送 SIGTERM 并等待最多 10 秒,进程退出后清理 PID 文件;
- 进程被强杀/断电也不怕:重启后 `start_job` 会把滞留的 running 任务标记
  partial,数据断点按库内实际日期计算,不依赖任务表。
- 进程管理逻辑抽在 `data/collect_service.py`,CLI 与 Web「一键更新今日数据」
  共用同一套 PID 文件/日志/拒绝重复启动约定,两边启动的进程互相可见、可停。

### 6.4 与 cron / 手动 ingest 的关系

- `collect` 与 cron 二选一即可,不要同时跑两套全市场日线写入;
- `collect` 运行期间仍可手动执行 `ingest earnings`、`db status` 等
  不同数据集的命令(SQLite WAL 支持读写并发),但避免同时再跑
  `ingest daily --all`——两个 daily 写任务会互相把对方标记为中断;
- 财务横截面不在 collect 循环内(季报低频),财报季手动
  `quant ingest earnings --period <最新报告期>` 即可。

## 7. Web / API 对应入口

> 数据管理页每个模块/按钮的大白话说明见 `docs/WEB_DATA_GUIDE.md`(普通人可直接看懂);
> 本节是与之对应的 CLI / API 技术细节。

> 数据浏览类端点(history / financials / fundamentals / growth / stocks /
> cross-section / market-snapshot / backtest / scan / replay / track)均为
> **DB 优先**:默认读本地库,加 `refresh=true` 才联网抓取并入库。
> 行情/财务/股票列表三个页签提供「强制刷新(从接口抓取)」勾选框对应该参数。

Web「数据管理」页签(`quant serve` 后访问)提供四个轻量按钮:
更新股票列表(自动带归档)、更新交易日历、抓取今日快照、
入库财务横截面(输入报告期),以及覆盖状态卡片与质量问题表格
(支持按代码/状态筛选)。

页签顶部另有**「一键更新今日数据」**:在后台进程跑一轮完整采集
(股票列表 + 交易日历 + 全市场日线增量 + 当日快照,等价
`quant collect run --once`),页面每 3 秒轮询进程状态、最新日线任务
进度与最近日志,可随时「停止采集」(SIGTERM 干净退出,进度保存,
下次自动续传)。旁边的**「补齐近期缺口」**按回看天数(默认 10)
后台执行 `quant ingest catchup`,只取窗口内有缺口的股票,漏更几天后
补数更快。若常驻采集器已在运行,不会重复启动第二套日线写入,
而是直接展示它的进度(重复启动 API 返回 409)。

「数据库操作」栏另有五个按钮:**建库建表**(幂等,库不存在时也可用)、
**台账镜像**、**在线备份**、**数据版本指纹**(可勾选同时保存整库快照)、
**校验完整性**(可勾选「在线抽样比对」,默认 10 只),
与 `quant db init/sync-ledger/backup/manifest/verify` 同源同行为。
校验通过会显示绿色"已标记:日线数据完整至 …",状态卡片新增
「日线完整至」一项;全市场在线比对(`--sample 0`)耗时数小时,只走 CLI。
「浏览数据表」可选择任意表分页查看(每页 50 行,最新写入在前),
有 symbol 列的表支持按代码过滤。
「数据质量问题」区除按代码/状态筛选外,还提供**批量忽略**控件:
选类型(revision/fetch_failed/…)+ 可选代码前缀(如 920),
勾选「仅预览」先数匹配条数,取消后点「一键忽略」即标记 ignored,
与 `quant db ignore` 同源;忽略后"未解决问题"计数即时更新。

| API | 对应 CLI |
|---|---|
| `POST /api/ingest/stocks` | `quant ingest stocks --archive` |
| `POST /api/ingest/calendar` | `quant ingest calendar` |
| `POST /api/ingest/earnings?period=YYYYMMDD` | `quant ingest earnings --period ...` |
| `POST /api/ingest/snapshot` | `quant ingest snapshot` |
| `GET /api/db/status` | `quant db status` |
| `GET /api/db/issues?symbol=&status=&limit=` | `quant db issues` |
| `POST /api/db/issues/ignore?issue_type=&symbol=&symbol_prefix=&dataset=&dry_run=` | `quant db ignore` |
| `GET /api/db/tables` | 表清单及行数(`db status` 的表格部分) |
| `GET /api/db/table/{name}?limit=&offset=&symbol=` | 分页浏览任意表(Web 专属) |
| `POST /api/db/init` | `quant db init` |
| `POST /api/db/sync-ledger` | `quant db sync-ledger`(默认台账路径) |
| `POST /api/db/backup` | `quant db backup`(默认产物路径) |
| `POST /api/db/manifest?snapshot=true` | `quant db manifest [--snapshot]` |
| `POST /api/db/verify?online=&sample=&repair=&start=&end=` | `quant db verify`(在线限小样本,全市场走 CLI) |
| `POST /api/collect?once=true&interval=&workers=&pause=` | `quant collect run --once`(后台进程,已在运行返回 409) |
| `POST /api/collect?catchup_days=N` | `quant ingest catchup --days N`(后台进程,同一 PID 守卫) |
| `GET /api/collect/status` | `quant collect status`(进程 + 日志 + 日线任务进度) |
| `POST /api/collect/stop` | `quant collect stop` |

**长任务不进 HTTP 请求**:全市场日线的同步接口(`POST /api/ingest/daily`)
仍返回 400,历史回填(`--backfill`)、指定任意 `--state`/`--dest` 的变体
操作不提供 Web 入口,避免 HTTP 请求超时与误触发数小时任务。
全市场增量走「一键更新今日数据」的**后台进程**,HTTP 只负责启动/查询/停止,
秒级返回;其余 Web 数据库操作均为秒级本地任务(backup/manifest 在库很大时
可能到分钟级,期间请勿重复点击)。

## 8. 常见问题

| 现象 | 原因与处理 |
|---|---|
| `入库失败：所有日线数据源均失败` | 多为东财限流(5~40 分钟),provider 已自动回退腾讯/新浪;仍失败就等一会重跑,增量不丢进度 |
| 快照提示"东财 push2 限流冷却中" | 熔断保护:冷却期内不再触碰东财(反复尝试会延长封禁),按提示的剩余分钟数后再试;期间日线不受影响(走回退源) |
| earnings 输出"无数据报告期" | 源接口不覆盖过早年份,或该期尚未披露;非错误 |
| daily 报"库内无历史且未指定 --start" | 每股首次入库要给 `--start 20180101` 之类的起点 |
| `--all` 报"库内没有股票" | 先 `quant ingest stocks --archive` |
| symbols 行数比今日股票列表多 | 历史财报补入了退市/官方列表暂缺的 A 股(防幸存者偏差,属正常);新三板/B 股已在入库时过滤 |
| 任务表有滞留的 running 记录 | 进程被杀/断电所致;下次同类任务启动时自动标记为中断(partial),重跑即续传 |
| 缺口检查报"交易日历为空" | 先 `quant ingest calendar` |
| issues 里出现 `revision` | 数据源修订了近期行情,系统保留旧值并升级 revision,人工确认后可标记 resolved |
| 直接复制 .db 文件后打不开/丢数据 | WAL 伴随文件问题,一律用 `quant db backup` |
| 磁盘占用 | 5400 只 × 250 日 × 10 年 × 双口径 ≈ 2700 万行,约数 GB 量级;SQLite 单文件可承载,定期 backup 到外部盘 |

## 9. 写入表速查

| 命令 | 写入表 | 写入方式 |
|---|---|---|
| `db init` | 全部业务表 + schema_migrations | 建表迁移(幂等) |
| `ingest stocks` | symbols / symbol_daily_info / symbols_history(--archive) | 幂等 upsert |
| `ingest calendar` | trading_calendar | 幂等 upsert |
| `ingest earnings` | financial_reports / symbol_daily_info(行业) | 版本化 append |
| `ingest daily` | daily_prices(raw/hfq) | 幂等 upsert + 修订 revision |
| `ingest catchup` | daily_prices(只补窗口缺口股)+ stocks/calendar/snapshot 附带 | 同 ingest daily |
| `ingest snapshot` | snapshots | 幂等 upsert |
| `db verify` | data_verifications(--repair 时另写 daily_prices) | append 校验标记 |
| `db sync-ledger` | accounts / fills | external_fill_id 幂等 |
| `db manifest` | data_manifests(+ 整库快照文件) | append |
| 所有 ingest | ingestion_jobs / data_quality_issues | 任务与异常留痕 |

表结构、主键与 PIT 规则的完整定义见
`docs/DATABASE_VALIDATION.md` 附录 A;Store 编程接口见该文 §4。

## 10. 读路径:DB 优先(CLI / Web 共用)数据浏览类命令与端点统一走 `repository.py` 的 DB 优先读服务:

1. **默认只读本地库**:命中即返回,不触网、不写库;
2. **库内无数据**时自动走 provider 抓取,结果标准化后**立即落库**,
   再从库中读出返回——读到的永远是库里的数据;
3. **显式刷新**(`--refresh` / `refresh=true`)强制重抓并入库,
   用于拿到最新行情/财报或覆盖旧数据。

| 入口 | DB 优先读取 | 触发联网的条件 |
|---|---|---|
| `quant history` / `/api/history` | daily_prices(hfq,可 `--adjust raw`;Web 行情页用 `adjust=all` 一次返回双口径,raw 只读库不另触网) | 区间无数据或 `--refresh` |
| `quant financials/fundamentals/screen/growth --symbol` / `/api/financials` 等 | financial_reports(资产负债表三项;Web 财务页传 `limit=0` 取全部报告期) | 无数据或 `--refresh` |
| `quant stocks` / `/api/stocks` | symbols + 当日属性 | 无数据或 `--refresh` |
| `quant cross-section --period/--spot` / `/api/cross-section`、`/api/market-snapshot` | financial_reports / snapshots | 无数据或 `--refresh` |
| `quant backtest/replay/scan/track` / 对应端点 | daily_prices + snapshots | 候选无数据或 `--refresh` |

要点:

- **估值分位例外**:`quant valuation --symbol` / `/api/valuation` 依赖
  长周期 PE/PB 历史(乐咕接口),本地库无法回补,仍为在线专用;
- **复权口径**:读路径默认 `hfq`(收益/技术指标口径),`history --adjust raw`
  取真实交易价;库内不存前复权(避免历史价格随新除权事件漂移);
- **财务公告日**:单股财报落库时公告日保守取抓取日(该数据自抓取日起
  才为本地系统所知),PIT 读取不前视;
- **默认库重定向**:`FREEDOMQUANT_DB` 环境变量可整体切换默认库
  (读路径运行时解析;测试据此逐用例隔离到临时库);
- **增量更新**:读路径命中即返回,不主动追新;要持续积累最新数据,
  用 `quant collect`(常驻)或 cron `quant ingest`(见 §5/§6)。
