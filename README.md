# FreedomQuant

**A-share investment research toolkit focused on financial fundamentals, valuation and systematic strategy research.**

FreedomQuant（财务自由量化研究）是一个面向中国 A 股市场的 Python 研究项目，逐步整合行情数据、财务指标、估值分析、股票筛选和策略回测。

> 免责声明：本项目仅用于学习与投资研究，不构成投资建议。历史表现不代表未来收益。数据可能存在延迟、缺失、复权口径差异或供应商错误，投资决策前请独立核验。

> 项目涉及的金融与量化概念解释见 [docs/CONCEPTS.md](docs/CONCEPTS.md)（面向非专业读者，含类比与示例）。

## 当前版本

当前版本包含：
- AkShare 数据适配器（按需安装）：日线行情与财务报表，内置多源回退链
- `quant history`：日线历史行情（默认读本地库，miss/`--refresh` 才联网抓取入库），可保存 CSV
- `quant financials`：财务报表（DB 优先），输出 `fundamentals` 所需的标准化 CSV
- `quant fundamentals`：常用财务指标计算（ROE、净利率、资产负债率）
- `quant screen`：财务阈值筛选（ROE / 资产负债率 / 营收增速，阈值为小数口径）
- `quant growth`：财报单季拆分、TTM 与同比/环比增速
- `quant valuation`：PE/PB 历史分位估值（CSV 自带 dv_ttm 列时含股息率分位）
- `quant rank`：多因子打分与行业中性化排名
- `quant backtest`：双均线回测（含佣金/印花税/滑点、停牌、涨跌停约束）
- `quant strategy`：策略模块注册表 / 历史回放评估 / 多策略统一指标对比 /
  按策略选股(逐日归档,同日同参数秒回)
- `quant scan`：短线动量突破候选榜单（快照粗筛 + 日线精筛的两段漏斗）
- `quant replay`：突破策略历史回放（与 scan 同一套规则，继承 T+1/成本/涨跌停约束）
- `quant track`：信号日志滚动跟踪（scan --record 留存，按月输出胜率/单笔净收益体检）
- `quant stocks`：全市场股票列表（DB 优先，miss/`--refresh` 才联网抓取入库）
- `quant cross-section`：全市场横截面（DB 优先，按报告期财务 / 当日行情快照）
- `quant portfolio`：组合持仓快照、风险指标与收益归因
- `quant account`：实盘台账（开户 / 查看持仓 / 录入成交 / 流水，含 T+1、整手、费用校验）
- `quant plan`：每日决策计划（结合台账给出止损止盈/评分偏弱卖出与整手买入建议）
- `quant ingest`：数据入库（股票 / 交易日历 / 财务横截面 / 日线增量 / 当日快照 / 分红事件 → 本地 SQLite，
  财务版本化防前视，断点续传，失败留痕；`catchup` 一条命令补齐近期漏更，只取有缺口的股票）
- `quant db`：数据库管理（覆盖状态 / 完整性校验 / 质量隔离清单 / 台账镜像 / 在线备份 / 数据版本指纹；
  `verify` 对照交易日历查缺口、可与接口在线比对，通过即标记"日线完整至某日"；
  `ignore` 按类型/代码前缀批量忽略已确认无害的质量问题，降低未解决计数）
  ——两组命令的完整参数与运维手册见 `docs/INGEST_GUIDE.md`
- `quant collect`：后台常驻采集器（多线程日线增量 + 数据源轮询 + 全局限速防封 IP，
  start/stop/status 管理后台进程，断点续传，失败自动补漏）
- Web 研究工作台：React（Vite）前端 + FastAPI 接口（`quant serve`）
- CLI 命令入口与单元测试

`fundamentals` / `screen` / `growth` / `valuation` / `backtest` 均支持两种数据源：
读取本地 CSV，或用 `--symbol` 取数（免中间文件）。

**DB 优先读路径**：行情 / 财务 / 横截面 / 股票列表 / 扫描 / 回放等命令与 Web
数据页签默认**只读本地 SQLite**，库内无数据或显式 `--refresh`（Web 为「强制刷新」
勾选框）时才联网抓取并立即入库，再读库返回；估值分位因依赖长周期 PE/PB 历史仍为
在线专用。持续积累最新数据用 `quant collect` 或 cron `quant ingest`。详见
`docs/INGEST_GUIDE.md` §10。

## 环境要求

- Python 3.11+
- 推荐使用虚拟环境
- 行情接口需要联网；第三方数据接口可能调整或限流

## 安装

```bash
git clone https://github.com/touchChen/freedom-quant.git
cd freedom-quant
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev,data]"
```

## 快速开始

```bash
# 获取单只股票日线行情(终端预览最近 10 行)
quant history 600519 --start 20250101 --end 20251231

# 保存行情 CSV
quant history 600519 --start 20250101 --end 20251231 --output data/raw/600519.csv

# 拉取财务报表,生成 fundamentals 所需的 CSV(默认最近 8 期,--yearly 只保留年报)
quant financials 600519 --yearly --output financials_600519.csv

# 计算基础财务指标:读 CSV,或 --symbol 在线取数一步到位
quant fundamentals financials_600519.csv
quant fundamentals --symbol 600519 --yearly

# 财务阈值筛选(小数口径,0.15 即 15%),至少给一个过滤条件
quant screen financials_600519.csv --min-roe 0.10 --max-debt-to-assets 0.6
quant screen --symbol 600519 --yearly --min-revenue-growth 0.1

# 双均线回测(默认 fast=20 / slow=60):读价格 CSV,或在线取价
quant backtest prices_600519.csv
quant backtest --symbol 600519 --start 20250101 --end 20251231 --fast 20 --slow 60

# 带约束的均线回测示例(默认含佣金/印花税/滑点与涨跌停)
quant backtest data/sample_prices.csv --fast 2 --slow 4

# 短线突破扫描:当日快照粗筛(涨幅2~7%/换手3~15%/市值≥50亿) ->
# 候选逐只日线精筛(20日新高+量比≥2+均线多头),榜单按量比降序
# --record 追加信号日志(同日重跑覆盖当日),日积月累形成样本库
quant scan --output data/processed/signals_$(date +%Y%m%d).csv --record data/processed/signals_log.csv

# 对某只候选回放同款规则的历史表现(胜率/单笔净收益/超额,涨跌停按代码自动推断)
quant replay 600031 --start 20250101 --end 20251231

# 信号体检:按同款退出规则统计日志中已实现信号的月度胜率(数据不足自动标注持仓中/缺失)
quant track data/processed/signals_log.csv

# 全市场股票列表(7 天内复用缓存,定期更新只需重跑同一命令)
quant stocks --output data/processed/stock_list.csv --max-age-days 7

# 单季拆分 / TTM / 同比 / 环比(累计口径财报)
quant growth data/sample_financials.csv

# 估值历史分位(在线取数,--years 5 只看近 5 年)
quant valuation --symbol 600519 --years 5

# 多因子排名(默认行业中性化,负权重表示越小越好)
quant rank data/sample_factors.csv --weight roe=0.6 --weight pe_ttm=-0.4 --top 5

# 全市场横截面:同一报告期财务快照(可直接喂给 rank),或当日行情快照
quant cross-section --period 20250930 --output data/processed/cs_20250930.csv
quant rank data/processed/cs_20250930.csv --weight roe=0.6 --weight revenue_yoy=0.4

# 策略模块:每个策略一个模块,历史回放统一评估、横向对比(见 docs/STRATEGY_GUIDE.md)
quant strategy list
quant strategy evaluate factor_rank --start 2024-06-03 --end 2025-06-01 \
    --weight roe=0.6 --weight revenue_yoy=0.4 --benchmark 510300
quant strategy compare factor_rank,momentum,ma_cross --start 2024-06-03 --end 2025-06-01
quant strategy picks factor_rank --top 10     # 当前选股(同日同参数读归档;--refresh 强制重算)
quant strategy history --strategy factor_rank # 逐日归档的历史选股记录
quant cross-section --spot

# 组合跟踪与风险归因(价格 CSV 带 date 列时输出风险指标)
quant portfolio data/sample_holdings.csv data/sample_portfolio_prices.csv

# 实盘闭环:开户 → 每日计划 → 券商 App 下单后回填成交 → 复盘
quant account init --cash 100000
quant plan prices.csv --candidates data/processed/cs_20250930.csv \
    --weight roe=0.6 --weight pe_ttm=-0.4 --sell-weak 0.5  # 评分后50%的持仓提示卖出
quant account fill buy 600031 1000 10.0
quant account show && quant account history

# 本地数据库:股票列表/日历打底 → 财务横截面与日线增量 → 每日快照归档
quant db init                                  # 建库建表(可选,ingest 也会自动建库)
quant ingest stocks --archive
quant ingest calendar
quant ingest earnings --period 20250930        # 或 --backfill 2018-2025 逐季补历史
quant ingest daily -s 600031 --start 20180101  # 或 --all 全市场增量(断点续传)
quant ingest daily --retry-failed              # 一键补漏取数失败的股票
quant ingest snapshot                          # 建议 cron 每交易日收盘后执行
quant ingest catchup                           # 漏更几天后:只补回看窗口内有缺口的股票
quant ingest dividends --all                   # 分红送转事件(回放计分红/红利税的数据前提)
quant db status                                # 覆盖区间 / 缺口 / 质量问题
quant db verify                                # 完整性校验:对照交易日历查缺口(秒级)
quant db verify --online --repair              # 与接口比对,确认缺失/差异并修复,通过打"完整至某日"标记
quant db ignore --type revision                # 批量忽略 hfq 行情修订(无害);--prefix 920 忽略北交所失败
quant db sync-ledger                           # ledger.json → fills 镜像(幂等)
quant db manifest --snapshot                   # 回测前打数据版本指纹 + 整库快照

# 或者交给采集器:多线程并行 + 源轮询 + 全局限速,自动逐轮增量
quant collect run --once                       # 更新今日数据:股票/日历/日线增量/快照跑一轮
quant collect start                            # 后台常驻(日志 logs/collect.log)
quant collect status && quant collect stop     # 查看进度 / 干净停止

# 入库命令详解(参数/行为/日常运维/常见问题)见 docs/INGEST_GUIDE.md

# 任意子命令的完整参数说明
quant <子命令> --help
```

> 数据源说明:行情与财务数据默认走东方财富,被限流时自动回退(日线:东财 → 腾讯 → 新浪;
> 报表:东财 → 新浪;估值历史:东财 → 百度),列名与单位已统一归一化。
> 原乐咕单票估值接口已被 akshare 移除,dv_ttm(股息率 TTM)改由
> 分红明细(东财 → 新浪)× 不复权收盘价在线推导;推导失败时自动省略该列。

## Web 工作台

React（Vite）前端 + FastAPI 接口，覆盖股票列表、行情、财务与增速、估值分位、
多因子排名、策略回测、策略评估、短线扫描、组合跟踪、实盘账户与数据管理十一个页签。其中「短线扫描」贯通
scan（在线两段漏斗出候选榜单，可勾选记录信号）→ replay（榜单规则单票历史回放，
净值曲线 + 回合统计）→ track（服务端信号日志的月度胜率体检）三步闭环，
与 `quant scan/replay/track` 命令同源同口径。「实盘账户」贯通
开户 → 一键生成今日计划（自动读库内全市场财务横截面 + 最新快照打分,给出
止损/止盈/评分偏弱卖出与整手买入建议 + 策略评分前 N + 现金预估）→ 录入实际成交 → 流水复盘，
与 `quant account/plan` 命令同源;台账保存在 `data/processed/ledger.json`（已 gitignore）。
「策略评估」把每个策略做成可插拔模块（factor_rank/momentum/ma_cross，经注册表统一入口），
历史回放按 T+1 次日开盘撮合、含整手/费用/止损止盈/涨跌停停牌约束，并计入分红
（现金派息入账、送转扩股摊薄成本、差异化红利税卖出补扣），统一指标横向对比，
与 `quant strategy` 命令同源;新增策略模块的步骤见 `docs/STRATEGY_GUIDE.md`。
页签顶部「按策略选股」把三个策略并列展示,**打开页签不自动计算**:点各面板
「加载」才触发该策略（有当日归档秒回,没有才计算）,加载后「刷新」强制重算,
互不拖累;结果按 (决策日, 策略, 参数) 归档进 `strategy_picks` 表,
同日同参数直接读归档秒回,历史榜单在「历史选股记录」折叠区回看,供再分析。
可勾选股票加入已选清单(标注来源策略)。
「数据管理」顶部的「一键更新今日数据」在后台进程跑一轮完整采集
(等价 `quant collect run --once`,实时展示日线任务进度与日志,可随时停止,
常驻采集器已在运行时直接接管其进度);「补齐近期缺口」按回看天数后台执行
`quant ingest catchup`,只取有缺口的股票;「全市场分红采集」后台执行
`quant ingest dividends --all`(独立守卫,可与日线采集并行,进度/停止同面板);
另贯通股票列表/交易日历/财务横截面/当日快照/单股分红的一键入库、
建库建表/台账镜像/在线备份/数据版本指纹/校验完整性(可勾选在线抽样比对)等数据库操作,
校验通过即标记"日线完整至某日"并展示在状态卡片;以及覆盖状态与
质量问题清单(按代码/状态筛选)、任意数据表的分页浏览,
与 `quant ingest/db` 命令同源;数据库位于
`data/processed/freedomquant.db`（已 gitignore）,设计见 `docs/DATABASE_VALIDATION.md`。
行情 / 财务 / 股票列表页签默认读本地库,并提供「强制刷新(从接口抓取)」勾选框,
勾选后才联网抓取并入库(对应 API `refresh=true`)。
「数据管理」页每个模块/按钮的通俗说明(给普通人看的)见 `docs/WEB_DATA_GUIDE.md`。

### 实盘台账工作流

1. **开户**：`quant account init --cash 100000`（模拟资金可用
   `--state data/processed/paper.json` 单独开一个 paper 账户）；
2. **每日计划**：`quant plan prices.csv [--candidates 横截面.csv --weight ... --sell-weak 0.5]`，
   输出持仓快照、止损/止盈/评分偏弱卖出建议（受 T+1 约束）与整手买入建议（预算等额分槽）；
   Web「实盘账户」页可一键生成(自动读库内横截面与快照,无需 CSV)；
3. **人工下单**：在券商 App 按建议（可只执行部分）实际成交；
4. **回填成交**：`quant account fill buy/sell 代码 股数 价格 [--date --fee]`，
   系统校验整手/T+1/现金/持仓并更新台账；已实现净利含双边费用；
5. **复盘**：`quant account show / history` 对照计划与成交，调整权重、
   止损止盈与仓位数，次日重复。设计详见 `docs/DESIGN.md` 第二篇。

```bash
# 终端 1：启动 API（需 web extra）
pip install -e ".[web,data]"
quant serve --port 8000        # 接口文档: http://127.0.0.1:8000/docs

# 终端 2：启动前端开发服务器
cd web
npm install
npm run dev                    # 打开 http://localhost:5173
```

前端开发服务器把 `/api` 代理到 `127.0.0.1:8000`；回测、排名、组合页签可一键加载
`data/sample_*.csv` 示例数据，离线即可演示。生产构建：`npm run build`（产物在 `web/dist`）。

## 项目结构

```text
freedom-quant/
├── .github/workflows/       # CI
├── configs/                 # 项目配置（预留）
├── data/                    # 示例数据入库；raw/ 原始、processed/ 加工，真实数据默认不入库
├── docs/                    # 设计文档与概念指南（CONCEPTS.md）
├── notebooks/               # 研究笔记（预留）
├── src/freedomquant/
│   ├── analysis/            # 财务指标、估值、筛选与技术指标
│   ├── backtest/            # 策略回测（engine 为通用 T+1/成本/涨跌停执行层）
│   ├── strategy/            # 短线突破策略（两段漏斗：粗筛快照 + 精筛日线）
│   ├── data/                # 数据源适配器
│   ├── portfolio/           # 组合跟踪与风险归因
│   ├── web/                 # FastAPI 接口层
│   └── cli.py               # 命令行入口
├── tests/                   # 自动化测试
└── web/                     # React 前端（Vite）
```

## 研究原则

1. 原始数据与加工数据分离，保留数据来源、抓取时间和口径说明。
2. 财务数据按报告期管理，区分报告期、公告日和交易日。
3. 回测已纳入交易费用（佣金/印花税/滑点）、停牌与涨跌停约束；退市与幸存者偏差尚未覆盖。
4. 不把单一指标（例如低 PE 或高 ROE）直接等同于投资价值。
5. 不在仓库中提交 API 密钥、个人持仓或未经授权的数据。

## 开发

```bash
pip install -e ".[dev,data]"
ruff check .
pytest
```

## Roadmap

- [x] 项目骨架、CLI（`quant`）、行情数据适配器与多源回退
- [x] 基础财务指标与示例回测
- [x] 财报数据在线获取与列名/单位标准化
- [x] CLI 双数据源（CSV / `--symbol` 在线取数）与营收增速筛选
- [x] A 股全市场股票列表与定期更新
- [x] TTM 与同比/环比分析（含累计财报单季拆分）
- [x] PE/PB/股息率历史分位估值
- [x] 多因子选股与行业中性化
- [x] 交易成本、停复牌、涨跌停约束回测
- [x] 投资组合跟踪与风险归因
- [x] Web 可视化研究工作台
- [x] 短线突破候选扫描与规则历史回放（scan / replay）
- [x] 短线信号的历史留存与滚动胜率跟踪（scan --record + track）
- [x] 本地 SQLite 策略数据层(P0):版本化财务/PIT 读取/增量入库/质量隔离/数据版本指纹
- [ ] 突破策略参数网格的样本外验证与资金流确认层
- [ ] AI 财报阅读与研究报告生成

## License

MIT
