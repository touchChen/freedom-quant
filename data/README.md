# data/ 目录说明

本目录是项目的**运行数据区**:程序产生的数据库、缓存、台账、快照副本。
与代码层 `src/freedomquant/data/`(provider、store 等数据基础设施)是两回事
——前者是"程序",这里是"程序的产物"。

## 目录总览

```text
data/
├── raw/                    # 原始缓存(可安全清理)
│   └── snapshot_<YYYYMMDD>.csv   # quant scan 的当日全市场快照缓存
├── processed/              # 加工数据与状态(项目的"数据资产",勿随手删)
│   ├── freedomquant.db         # SQLite 主数据库(唯一真源)
│   ├── freedomquant.db-wal     # WAL 预写日志(SQLite 自动管理)
│   ├── freedomquant.db-shm     # WAL 共享内存索引(同上)
│   ├── ledger.json             # 实盘台账(过渡期真源,与 fills 表双写)
│   ├── collect.pid             # 日线采集/校验服务的进程号文件
│   └── dividends.pid           # 分红采集的进程号文件(运行时出现)
└── backtest/               # 历史验证产物
    ├── manifests/manifest_<ID>.db   # 回测数据版本整库快照
    └── backups/backup_<时间戳>.db   # quant db backup 手工备份(按需创建)
```

git 跟踪策略:`.gitignore` 忽略了 `data/raw/*`、`data/processed/*`、
`data/cache/*`、`data/backtest/*`,仅 `.gitkeep` 占位保证目录结构入库——
**真实数据与个人持仓不进版本库**。本目录只承载运行时产物,不放静态素材
(早期的 `sample_*.csv` 示例文件已移除,历史可从首个 commit 找回)。

## raw/ —— 原始缓存,可再生

存放"取过一次、短期内不想再取"的中间产物,删了只会多跑一次网络请求:

| 文件 | 写入方 | 说明 |
|---|---|---|
| `snapshot_<YYYYMMDD>.csv` | `quant scan --cache-dir`(默认即本目录) | 当日全市场现货快照。同日内重跑 scan 直接读缓存,避免反复请求东财现货接口;`--refresh` 强制重取并覆盖 |

任何 `--output`/`--cache-dir` 指到这里的新缓存同样适用"可再生、可清理"原则。

## processed/ —— 数据资产与运行状态

### freedomquant.db(+ `-wal` / `-shm`)

`Store` 的 SQLite 主库,默认路径由 `repository.default_db_path()` 决定,
可用环境变量 **`FREEDOMQUANT_DB`** 覆盖(CLI 的 `--db` 同理)。六个业务域
24 张表(字段词典见 `docs/SCHEMA.md`,设计见 `docs/DATABASE_VALIDATION.md`)。
增长预期:`daily_prices` 双复权口径 × 全市场 × 多年是最大表,磁盘以 GB 计属正常。

#### 先补一课:SQLite 的 WAL 机制

本项目数据库以 **WAL 模式**(`PRAGMA journal_mode=WAL`)运行,一个"库"
实际是**三个文件组成的一份状态**,理解了写入路径就理解了三者:

```text
写入事务 ──► 追加进 freedomquant.db-wal ──fsync──► 提交返回成功
                        │
                        ▼ (checkpoint 检查点,自动或攒批触发)
                合并写回 freedomquant.db(主库文件)
freedomquant.db-shm ◄── WAL 的共享内存索引(哪个页的最新版本在 WAL 哪里)
```

- **`-wal`(Write-Ahead Log,预写日志)**:所有已提交的写入先**顺序追加**在
  这里,主库文件允许"落后"。顺序追加比随机覆写快得多,这是 WAL 高性能的
  来源;它也意味着:**某一刻的 `freedomquant.db` 单文件 ≠ 数据库当前状态**,
  最新数据可能还在 `-wal` 里没合并回去。
- **checkpoint(检查点)**:后台把 `-wal` 中已落盘的页合并回主库,随后 WAL
  文件被截断变短或循环复用。频率由 SQLite 按写入量自动调度——所以 `-wal`
  大小起伏是正常现象,不是泄漏。
- **`-shm`(shared memory)**:`-wal` 的**索引与并发协调区**(内存映射文件),
  记录每页最新版本在 WAL 的位置、供读者快速定位,同时协调多进程的读写锁。
  它只在有进程连着库时有内容,全部退出后即为空壳,重启自动重建。
- **并发语义**:WAL 允许"多读 + 单写"并行——读者按 `-shm` 索引读到自己事务
  开始时的一致性快照,不会被写者阻塞,写者也不必等读者。这正是采集线程
  (主线程写库)与 `quant db status` / Web 查询(读库)能同时跑的原因。

**运维三原则**(由上面机制直接推出):

1. 采集/服务运行期间**不要单独复制、移动或删除 `-db` 之外的文件**——
   拷主库文件会丢 WAL 里未合并的写入;
2. 做一份自洽副本只有一个正确姿势:**SQLite Backup API**
   (`quant db backup` / `Store.backup()`),它在事务级别协调 WAL + 主库,
   产出的单文件即完整一致;
3. 库"干净关闭"(最后一个连接关闭且 WAL 已合并)时,SQLite 会自动清理
   `-wal`/`-shm`,只留 `.db`——**这两个文件时有时无是正常的**,不用管,
   也绝不要在确认没有进程使用库之前手动删(等于删掉未落主库的已提交数据)。

### ledger.json

实盘台账(`portfolio/ledger.py`)的 JSON 状态:现金、持仓批次、成交流水。
与 `accounts/positions/fills` 表在过渡期**双写**(fill 按 `external_fill_id`
幂等镜像,`quant db sync-ledger` 对账重建),长期真源迁 SQLite 后降级为导入
导出格式。路径来自 `quant account --state`,默认本文件。个人持仓敏感信息,
已在 gitignore 内。

### collect.pid / dividends.pid

采集服务进程号,由 `collect_service.py` 写入(与数据库同目录,一库一 PID)。
日线写任务(collect / catchup / verify)共用 `collect.pid` 互斥——两个日线任务
并行会互相把对方的进度标记成中断;分红采集写不同表、用独立 `dividends.pid`,
可与日线采集并行。进程异常退出留下的陈旧 PID 由 `quant collect status` 判活
纠正,不必手删。

## backtest/ —— 可复现性产物

### manifests/manifest_<ID>.db

**是的,本质就是 `freedomquant.db` 的整库拷贝**——schema + 全部数据,
单文件自包含、可用 `sqlite3 manifest_0001.db` 直接打开。两点澄清:

- **怎么拷**:不是 `cp`,而是 `Store.make_manifest(snapshot=True)` 内部调
  Backup API(见 processed 一节的 WAL 说明)——所以拷出来的副本是完整
  一致的,不会缺 WAL 里未合并的写入;
- **拷来干什么**:文件名四位零填充即 `data_manifests.manifest_id`,路径回写
  该表的 `snapshot_path` 列。设计定位:**内容哈希只能发现"数据变过",
  不能恢复"数据长什么样"**;一个月后行情被修正,想严格复现某次回测,靠的
  就是这份与 manifest_id 绑定的副本。只在显式 `--snapshot` 时生成,
  平时目录可能为空。

与 `backups/` 的区别一句话:manifest 副本是**审计证据**(挂在回测台账上),
backup 是**运维动作**(换盘、防灾,用完即可弃)。

### backups/backup_<时间戳>.db

`quant db backup` 的手工备份目标(目录按需创建),同样走 Backup API。
不进 manifest 台账、不与 backtest_run 关联。

## 已知偏差与建议

1. `data/cache/` 在 gitignore 中预留了规则,代码尚无写入方,属占位;
2. 仓库根目录若存在 `financials_<symbol>.csv` 之类命令默认输出,是历史遗留
   路径(`quant financials` 不带 `--output` 时落在 CWD),建议显式指到
   `data/processed/` 或清理;
3. 备份纪律:`freedomquant.db` 是全项目唯一的状态真源(除 ledger 过渡期),
   定期 `quant db backup` 并把副本挪出工作区。
