"""本地 SQLite 策略数据层(Store):建库迁移、幂等入库与 point-in-time 读取.

设计契约见 docs/DATABASE_VALIDATION.md §4 与附录 A:

- 天然键表(行情/快照/股票属性)幂等 upsert;财务表 append-only 版本化,
  同一报告期数值变化时追加 revision_no+1 的新版本,绝不覆盖历史;
- 行情修订走 revision+1 并记 data_quality_issues,不静默改数;
- PIT 读取(earnings_asof / info_asof / universe_asof)是策略与回测的
  唯一取数通道:财报按"公告日 ≤ day"过滤,防止未来函数;
- 账户域资金字段一律整数"分"(*_fen),避免浮点尾差;
- make_manifest 生成数据版本指纹(行数/区间/内容哈希),回测可复现。

本模块是领域层:只依赖标准库与 pandas,不依赖 CLI / API / 数据源。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"

# 天然键表的冲突键:upsert 按这些键去重,其余列覆盖更新
_CONFLICT_KEYS: dict[str, list[str]] = {
    "symbols": ["symbol"],
    "symbol_daily_info": ["symbol", "effective_date"],
    "symbols_history": ["date", "symbol"],
    "trading_calendar": ["date"],
    "daily_prices": ["symbol", "date", "adjust"],
    "snapshots": ["symbol", "date", "snapshot_type"],
}

# 财务版本比较的数值列:任一变化即视为新版本
_REPORT_VALUE_COLUMNS = (
    "eps",
    "revenue",
    "net_profit",
    "bps",
    "cashflow_ps",
    "roe",
    "gross_margin",
    "revenue_yoy",
    "revenue_qoq",
    "net_profit_yoy",
    "net_profit_qoq",
    "report_type",
    "total_assets",
    "total_equity",
    "total_liabilities",
)

# 行情修订比较列(复权价随新除权事件整体漂移属正常,修订检测只看原始价)
_PRICE_COMPARE_COLUMNS = ("open", "high", "low", "close", "volume", "amount")

# 分红事件比较列:方案推进(状态/日期/金额变化)时 event_version+1 原地更新
_DIVIDEND_VALUE_COLUMNS = (
    "announcement_date",
    "record_date",
    "ex_date",
    "payment_date",
    "cash_dividend_per_share",
    "bonus_shares",
    "transfer_shares",
    "status",
)

# latest_date 只允许查有 date 列的白名单表,避免拼接任意表名
_DATE_TABLES = ("daily_prices", "snapshots", "symbols_history")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sql_value(value):
    """DataFrame 标量 -> sqlite 可绑定的 Python 原生值(NaN/NaT -> None)。"""
    if value is None or (pd.isna(value) if not isinstance(value, (list, dict)) else False):
        return None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if hasattr(value, "item"):  # numpy 标量
        return value.item()
    return value


def _clean_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.astype(object).where(pd.notna(frame), None)


class Store:
    """freedomquant.db 的唯一访问入口:连接、迁移、写入与 PIT 读取。"""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    # ------------------------------------------------------------ 生命周期 --
    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def backup(self, dest: Path | str) -> None:
        """在线备份(Backup API):WAL 模式下不能只复制 .db 文件。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(dest)
        try:
            self._conn.backup(target)
        finally:
            target.close()

    def _migrate(self) -> None:
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, description TEXT NOT NULL,"
            " applied_at TEXT NOT NULL)"
        )
        applied = {row[0] for row in self._conn.execute("SELECT version FROM schema_migrations")}
        for script in sorted(_MIGRATIONS_DIR.glob("*.sql")):
            version = int(script.name.split("_", 1)[0])
            if version in applied:
                continue
            # executescript 会先提交挂起事务,显式 BEGIN/COMMIT 保证单文件原子
            self._conn.executescript("BEGIN;\n" + script.read_text("utf-8") + "\nCOMMIT;")
            self._conn.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (version, script.stem, _now()),
            )
            self._conn.commit()

    # ---------------------------------------------------------------- 写入 --
    def _table_columns(self, table: str) -> list[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            raise ValueError(f"未知数据表: {table}")
        return [row["name"] for row in rows]

    def upsert(self, table: str, frame: pd.DataFrame) -> int:
        """天然键表幂等写入;daily_prices 修订自动 revision+1 并记 issue。"""
        if table not in _CONFLICT_KEYS:
            raise ValueError(f"{table} 不是天然键表,请用 append_* 系列方法")
        if frame.empty:
            return 0
        keys = _CONFLICT_KEYS[table]
        missing = [key for key in keys if key not in frame.columns]
        if missing:
            raise ValueError(f"{table} 缺少冲突键列: {missing}")
        frame = _clean_frame(frame)
        if table == "daily_prices":
            frame = self._detect_price_revisions(frame)
        columns = [column for column in self._table_columns(table) if column in frame.columns]
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{column} = excluded.{column}" for column in columns if column not in keys
        )
        statement = (
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
            f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}"
        )
        rows = [tuple(_sql_value(row[column]) for column in columns) for _, row in frame.iterrows()]
        with self._conn:
            self._conn.executemany(statement, rows)
        return len(rows)

    def _detect_price_revisions(self, frame: pd.DataFrame) -> pd.DataFrame:
        """对比库内已有行情:数值变化 -> revision+1 并记 issue(不静默改数)。"""
        frame = frame.copy()
        if "revision" not in frame.columns:
            frame["revision"] = 1
        for index, row in frame.iterrows():
            existing = self._conn.execute(
                "SELECT * FROM daily_prices WHERE symbol = ? AND date = ? AND adjust = ?",
                (row["symbol"], row["date"], row.get("adjust", "")),
            ).fetchone()
            if existing is None:
                continue
            changed = [
                column
                for column in _PRICE_COMPARE_COLUMNS
                if column in frame.columns
                and row[column] is not None
                and existing[column] is not None
                and float(row[column]) != float(existing[column])
            ]
            if changed:
                frame.at[index, "revision"] = existing["revision"] + 1
                self.log_issue(
                    {
                        "dataset": "daily_prices",
                        "symbol": row["symbol"],
                        "trade_date": row["date"],
                        "issue_type": "revision",
                        "raw_value": json.dumps({column: existing[column] for column in changed}),
                        "description": f"行情修订: {', '.join(changed)} 与库内值不一致",
                    }
                )
        return frame

    def append_reports(self, frame: pd.DataFrame) -> int:
        """财务横截面 append-only 入库:同报告期数值变化才追加新 revision。

        与最新版本数值完全一致的行直接跳过(幂等);announcement_date 缺失
        的行拒收并记 issue(PIT 依赖公告日,不允许无公告日的财报进库)。
        """
        if frame.empty:
            return 0
        required = {"symbol", "report_period", "announcement_date"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"financial_reports 缺少必需列: {sorted(missing)}")
        frame = _clean_frame(frame)
        inserted = 0
        with self._conn:
            for _, row in frame.iterrows():
                if row["announcement_date"] is None:
                    self.log_issue(
                        {
                            "dataset": "financial_reports",
                            "symbol": row["symbol"],
                            "issue_type": "missing_announcement_date",
                            "severity": "error",
                            "description": f"{row['report_period']} 缺少公告日,已拒收",
                        }
                    )
                    continue
                latest = self._conn.execute(
                    "SELECT * FROM financial_reports WHERE symbol = ? AND report_period = ?"
                    " ORDER BY announcement_date DESC, revision_no DESC LIMIT 1",
                    (row["symbol"], row["report_period"]),
                ).fetchone()
                revision = 1
                if latest is not None:
                    same = all(
                        _sql_value(row.get(column)) == latest[column]
                        for column in _REPORT_VALUE_COLUMNS
                        if column in frame.columns
                    )
                    if same:
                        continue
                    revision = latest["revision_no"] + 1
                record = {column: _sql_value(row.get(column)) for column in frame.columns}
                record.setdefault("available_at", _now())
                record.setdefault("fetched_at", _now())
                record["revision_no"] = revision
                columns = list(record)
                self._conn.execute(
                    f"INSERT INTO financial_reports ({', '.join(columns)})"
                    f" VALUES ({', '.join('?' for _ in columns)})",
                    tuple(record.values()),
                )
                inserted += 1
        return inserted

    def append_dividends(self, frame: pd.DataFrame) -> int:
        """分红事件幂等入库:(symbol, source_event_id) 去重。

        新事件插入(event_version=1);方案推进导致状态/日期/金额变化时
        原地更新并 event_version+1、记 revision_date(同一方案不当多笔分红);
        完全一致的重复行直接跳过。返回新增+更新的行数。
        """
        if frame.empty:
            return 0
        required = {"symbol", "source_event_id", "status"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"dividends 缺少必需列: {sorted(missing)}")
        frame = _clean_frame(frame)
        changed = 0
        with self._conn:
            for _, row in frame.iterrows():
                existing = self._conn.execute(
                    "SELECT * FROM dividends WHERE symbol = ? AND source_event_id = ?",
                    (row["symbol"], row["source_event_id"]),
                ).fetchone()
                record = {column: _sql_value(row.get(column)) for column in frame.columns}
                record.setdefault("fetched_at", _now())
                if existing is None:
                    record.setdefault("event_version", 1)
                    columns = list(record)
                    self._conn.execute(
                        f"INSERT INTO dividends ({', '.join(columns)})"
                        f" VALUES ({', '.join('?' for _ in columns)})",
                        tuple(record.values()),
                    )
                    changed += 1
                    continue
                same = all(
                    _sql_value(row.get(column)) == existing[column]
                    for column in _DIVIDEND_VALUE_COLUMNS
                    if column in frame.columns
                )
                if same:
                    continue
                updates = {
                    column: value
                    for column, value in record.items()
                    if column not in ("symbol", "source_event_id")
                }
                updates["event_version"] = existing["event_version"] + 1
                updates["revision_date"] = _now()[:10]
                sets = ", ".join(f"{column} = ?" for column in updates)
                self._conn.execute(
                    f"UPDATE dividends SET {sets} WHERE event_id = ?",
                    (*updates.values(), existing["event_id"]),
                )
                changed += 1
        return changed

    def ensure_symbols(self, symbols: dict[str, str | None]) -> int:
        """补注册股票身份(symbol -> name),满足外键;已存在的不覆盖。"""
        inserted = 0
        with self._conn:
            for symbol, name in symbols.items():
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO symbols (symbol, exchange, created_at) VALUES (?, ?, ?)",
                    (symbol, self.exchange_of(symbol), _now()),
                )
                inserted += cursor.rowcount
                if name:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO symbol_daily_info"
                        " (symbol, effective_date, name, is_st, source)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (
                            symbol,
                            datetime.now().strftime("%Y-%m-%d"),
                            name,
                            int("ST" in name.upper()),
                            "akshare",
                        ),
                    )
        return inserted

    @staticmethod
    def exchange_of(symbol: str) -> str:
        if symbol.startswith("6"):
            return "SH"
        if symbol.startswith(("4", "8", "9")):
            return "BJ"
        return "SZ"

    def ensure_account(self, name: str, kind: str = "live", cash_fen: int = 0) -> int:
        """按名称取账户,不存在则创建;返回 account_id。"""
        row = self._conn.execute(
            "SELECT account_id FROM accounts WHERE name = ?", (name,)
        ).fetchone()
        if row is not None:
            return row["account_id"]
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO accounts (name, kind, cash_fen, created_at) VALUES (?, ?, ?, ?)",
                (name, kind, cash_fen, _now()),
            )
        return cursor.lastrowid

    def set_account_cash(self, account_id: int, cash_fen: int) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE accounts SET cash_fen = ? WHERE account_id = ?",
                (cash_fen, account_id),
            )

    def record_fill(self, fill: dict) -> int:
        """成交流水入库(资金字段为整数分);external_fill_id 幂等去重。"""
        external_id = fill.get("external_fill_id")
        if external_id is not None:
            row = self._conn.execute(
                "SELECT fill_id FROM fills WHERE external_fill_id = ?", (external_id,)
            ).fetchone()
            if row is not None:
                return row["fill_id"]
        record = dict(fill)
        record.setdefault("source", "manual")
        record.setdefault("created_at", _now())
        columns = list(record)
        with self._conn:
            cursor = self._conn.execute(
                f"INSERT INTO fills ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})",
                tuple(_sql_value(record[column]) for column in columns),
            )
        return cursor.lastrowid

    def fill_exists(self, external_fill_id: str) -> bool:
        """external_fill_id 是否已入库(sync-ledger 统计新增/跳过用)。"""
        return (
            self._conn.execute(
                "SELECT 1 FROM fills WHERE external_fill_id = ?", (external_fill_id,)
            ).fetchone()
            is not None
        )

    def log_issue(self, issue: dict) -> int:
        record = dict(issue)
        record.setdefault("severity", "warn")
        record.setdefault("status", "unresolved")
        record.setdefault("created_at", _now())
        columns = list(record)
        with self._conn:
            cursor = self._conn.execute(
                f"INSERT INTO data_quality_issues ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})",
                tuple(_sql_value(record[column]) for column in columns),
            )
        return cursor.lastrowid

    def start_job(
        self,
        dataset: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        total_count: int = 0,
    ) -> int:
        with self._conn:
            # 同数据集滞留 running 的旧任务视为已中断(进程被杀/断电),
            # 标记 partial 留痕,避免任务表永远显示"进行中"
            self._conn.execute(
                "UPDATE ingestion_jobs SET status = 'partial', finished_at = ?,"
                " error_message = '进程中断,被新任务取代(重跑自动续传)' "
                "WHERE dataset = ? AND status = 'running'",
                (_now(), dataset),
            )
            cursor = self._conn.execute(
                "INSERT INTO ingestion_jobs (dataset, start_date, end_date, total_count,"
                " started_at) VALUES (?, ?, ?, ?, ?)",
                (dataset, start_date, end_date, total_count, _now()),
            )
        return cursor.lastrowid

    def update_job_progress(self, job_id: int, success_count: int, failed_count: int) -> None:
        """长任务逐股刷新进度,db status / 任务表实时可见。"""
        with self._conn:
            self._conn.execute(
                "UPDATE ingestion_jobs SET success_count = ?, failed_count = ? WHERE job_id = ?",
                (success_count, failed_count, job_id),
            )

    def resolve_issues(self, dataset: str, symbol: str, issue_type: str) -> int:
        """把某股某类未解决问题标记为已解决(补漏成功后自动闭环)。"""
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE data_quality_issues SET status = 'resolved' "
                "WHERE dataset = ? AND symbol = ? AND issue_type = ? AND status = 'unresolved'",
                (dataset, symbol, issue_type),
            )
        return cursor.rowcount

    def ignore_issues(
        self,
        *,
        issue_type: str | None = None,
        symbol: str | None = None,
        symbol_prefix: str | None = None,
        dataset: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """把匹配的未解决问题批量标记为 ignored(人工确认无害后降噪)。

        至少给一个过滤条件,避免误把全部问题一键忽略;只改 unresolved,
        已 resolved/ignored 的不动。dry_run=True 只返回匹配条数不修改。
        """
        clauses = ["status = 'unresolved'"]
        params: list = []
        if issue_type is not None:
            clauses.append("issue_type = ?")
            params.append(issue_type)
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if symbol_prefix is not None:
            clauses.append("symbol LIKE ?")
            params.append(f"{symbol_prefix}%")
        if dataset is not None:
            clauses.append("dataset = ?")
            params.append(dataset)
        if len(clauses) == 1:
            raise ValueError("至少给一个过滤条件(type/symbol/prefix/dataset),避免误忽略全部")
        where = " AND ".join(clauses)
        if dry_run:
            return self._conn.execute(
                f"SELECT COUNT(*) FROM data_quality_issues WHERE {where}", tuple(params)
            ).fetchone()[0]
        with self._conn:
            cursor = self._conn.execute(
                f"UPDATE data_quality_issues SET status = 'ignored' WHERE {where}",
                tuple(params),
            )
        return cursor.rowcount

    def finish_job(
        self,
        job_id: int,
        status: str,
        *,
        success_count: int = 0,
        failed_count: int = 0,
        error_message: str | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE ingestion_jobs SET status = ?, success_count = ?, failed_count = ?,"
                " finished_at = ?, error_message = ? WHERE job_id = ?",
                (status, success_count, failed_count, _now(), error_message, job_id),
            )

    # ------------------------------------------------------------ PIT 读取 --
    def _query(self, sql: str, params: tuple = ()) -> pd.DataFrame:
        return pd.read_sql_query(sql, self._conn, params=params)

    def prices(
        self,
        symbols: list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        adjust: str = "hfq",
    ) -> pd.DataFrame:
        """日线读取;adjust 接受 ''/'raw'(不复权)或 'hfq'(后复权)。"""
        if adjust not in ("", "raw", "hfq"):
            raise ValueError("adjust 只支持 ''/'raw'/'hfq'(长期存储不保留前复权)")
        clauses = ["adjust = ?"]
        params: list = ["" if adjust == "raw" else adjust]
        if symbols:
            clauses.append(f"symbol IN ({', '.join('?' for _ in symbols)})")
            params.extend(symbols)
        if start:
            clauses.append("date >= ?")
            params.append(start)
        if end:
            clauses.append("date <= ?")
            params.append(end)
        return self._query(
            f"SELECT * FROM daily_prices WHERE {' AND '.join(clauses)} ORDER BY symbol, date",
            tuple(params),
        )

    def snapshot(self, day: str, snapshot_type: str = "close") -> pd.DataFrame:
        return self._query(
            "SELECT * FROM snapshots WHERE date = ? AND snapshot_type = ? ORDER BY symbol",
            (day, snapshot_type),
        )

    def cross_section(self, day: str) -> pd.DataFrame:
        """该日收盘快照横截面(估值/换手率等日线之外的字段)。"""
        return self.snapshot(day)

    def earnings_asof(self, day: str) -> pd.DataFrame:
        """公告日 ≤ day 的最新报告期最新版本(防未来函数的核心原语)。"""
        return self._query(
            "WITH visible AS ("
            " SELECT * FROM financial_reports WHERE announcement_date <= ?),"
            " ranked AS (SELECT *, ROW_NUMBER() OVER ("
            "  PARTITION BY symbol ORDER BY report_period DESC, revision_no DESC"
            " ) AS rn FROM visible)"
            " SELECT * FROM ranked WHERE rn = 1 ORDER BY symbol",
            (day,),
        ).drop(columns=["rn"])

    def info_asof(self, day: str) -> pd.DataFrame:
        """历史名称/行业/ST:每股取 effective_date ≤ day 的最新一条。"""
        return self._query(
            "WITH ranked AS (SELECT *, ROW_NUMBER() OVER ("
            " PARTITION BY symbol ORDER BY effective_date DESC) AS rn"
            " FROM symbol_daily_info WHERE effective_date <= ?)"
            " SELECT * FROM ranked WHERE rn = 1 ORDER BY symbol",
            (day,),
        ).drop(columns=["rn"])

    def industry_asof(self, day: str) -> pd.DataFrame:
        """每股截至 day 最近一次非空行业。

        行业来自财报入库,股票列表的日常属性行不带行业;若只取最新一行,
        采集器每日写入的新行会把已知行业"冲掉",故按非空值回退。
        """
        return self._query(
            "WITH ranked AS (SELECT symbol, industry_name, ROW_NUMBER() OVER ("
            " PARTITION BY symbol ORDER BY effective_date DESC) AS rn"
            " FROM symbol_daily_info WHERE effective_date <= ? AND industry_name IS NOT NULL)"
            " SELECT symbol, industry_name FROM ranked WHERE rn = 1 ORDER BY symbol",
            (day,),
        )

    def universe_asof(self, day: str) -> list[str]:
        """当时可交易股票池:优先最近一次 ≤ day 的股票列表归档。

        无归档时回退 symbols 的上市/退市日期区间(粗口径,精度受限于
        symbols 静态字段);剔除 info_asof 中 is_listed=0 的标的。
        """
        row = self._conn.execute(
            "SELECT MAX(date) AS date FROM symbols_history WHERE date <= ?", (day,)
        ).fetchone()
        if row["date"] is not None:
            candidates = [
                item["symbol"]
                for item in self._conn.execute(
                    "SELECT symbol FROM symbols_history WHERE date = ? ORDER BY symbol",
                    (row["date"],),
                )
            ]
        else:
            candidates = [
                item["symbol"]
                for item in self._conn.execute(
                    "SELECT symbol FROM symbols WHERE (list_date IS NULL OR list_date <= ?)"
                    " AND (delist_date IS NULL OR delist_date > ?) ORDER BY symbol",
                    (day, day),
                )
            ]
        info = self.info_asof(day)
        if not info.empty:
            unlisted = set(info.loc[info["is_listed"] == 0, "symbol"])
            candidates = [symbol for symbol in candidates if symbol not in unlisted]
        return candidates

    def dividends_asof(self, day: str, implemented_only: bool = True) -> pd.DataFrame:
        clauses = ["ex_date IS NOT NULL", "ex_date <= ?"]
        if implemented_only:
            clauses.append("status = 'implemented'")
        return self._query(
            f"SELECT * FROM dividends WHERE {' AND '.join(clauses)} ORDER BY symbol, ex_date",
            (day,),
        )

    # ------------------------------------------------------ 策略选股归档 --
    def save_picks(
        self,
        day: str,
        strategy: str,
        params_hash: str,
        entries: list[dict],
        *,
        params_json: str | None = None,
        universe_size: int | None = None,
    ) -> int:
        """同 (day, strategy, params_hash) 榜单整组替换;其他日/参数记录保留。"""
        rows = [
            (
                day,
                strategy,
                params_hash,
                params_json,
                item["symbol"],
                rank,
                _sql_value(item.get("score")),
                _sql_value(item.get("reason")),
                _sql_value(item.get("name")),
                _sql_value(item.get("industry")),
                _sql_value(item.get("close")),
                universe_size,
                _now(),
            )
            for rank, item in enumerate(entries, start=1)
        ]
        with self._conn:
            self._conn.execute(
                "DELETE FROM strategy_picks WHERE day = ? AND strategy = ? AND params_hash = ?",
                (day, strategy, params_hash),
            )
            self._conn.executemany(
                "INSERT INTO strategy_picks (day, strategy, params_hash, params_json, symbol,"
                " rank, score, reason, name, industry, close, universe_size, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def picks_for(self, day: str, strategy: str, params_hash: str) -> pd.DataFrame:
        """某决策日某策略某参数的已归档榜单(按 rank 升序);无记录返回空表。"""
        return self._query(
            "SELECT * FROM strategy_picks WHERE day = ? AND strategy = ? AND params_hash = ?"
            " ORDER BY rank",
            (day, strategy, params_hash),
        )

    def picks_history(
        self,
        strategy: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = 500,
    ) -> pd.DataFrame:
        """历史选股记录(按日倒序),供再分析与多策略对比。"""
        clauses: list[str] = []
        params: list = []
        if strategy:
            clauses.append("strategy = ?")
            params.append(strategy)
        if start:
            clauses.append("day >= ?")
            params.append(start)
        if end:
            clauses.append("day <= ?")
            params.append(end)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self._query(
            f"SELECT * FROM strategy_picks {where} ORDER BY day DESC, strategy, rank LIMIT ?",
            (*params, limit),
        )

    # -------------------------------------------------------- 覆盖与版本 --
    def latest_date(
        self, table: str, symbol: str | None = None, adjust: str | None = None
    ) -> str | None:
        """最后日期;daily_prices 可按复权口径分别查(断点续传必须分口径)。"""
        return self._date_edge("MAX", table, symbol, adjust)

    def earliest_date(
        self, table: str, symbol: str | None = None, adjust: str | None = None
    ) -> str | None:
        """最早日期;用于补齐缺失口径时推断上市起点。"""
        return self._date_edge("MIN", table, symbol, adjust)

    def _date_edge(
        self, func: str, table: str, symbol: str | None, adjust: str | None
    ) -> str | None:
        if table not in _DATE_TABLES:
            raise ValueError(f"日期查询不支持表 {table},可选: {_DATE_TABLES}")
        clauses = []
        params: list = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if adjust is not None:
            if table != "daily_prices":
                raise ValueError("adjust 过滤仅适用于 daily_prices")
            clauses.append("adjust = ?")
            params.append(adjust)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        row = self._conn.execute(
            f"SELECT {func}(date) AS date FROM {table}{where}", tuple(params)
        ).fetchone()
        return row["date"]

    def archived_symbols(self) -> list[str]:
        """历史股票池归档中出现过的全部代码(含已退市/摘牌的 A 股)。"""
        return [
            row[0]
            for row in self._conn.execute(
                "SELECT DISTINCT symbol FROM symbols_history ORDER BY symbol"
            )
        ]

    def missing_trading_dates(self, symbol: str, start: str, end: str) -> list[str]:
        """对照交易日历检查区间内的日线缺口(latest_date 只能定追加起点)。"""
        expected = set(self.trading_days(start, end))
        if not expected:
            raise ValueError("交易日历为空或区间无交易日,请先 quant ingest calendar")
        existing = {
            row["date"]
            for row in self._conn.execute(
                "SELECT date FROM daily_prices WHERE symbol = ? AND adjust = ''"
                " AND date >= ? AND date <= ?",
                (symbol, start, end),
            )
        }
        return sorted(expected - existing)

    def trading_days(self, start: str, end: str) -> list[str]:
        """区间内的交易日(含两端);缺口检查与补更窗口的基准。"""
        return [
            row["date"]
            for row in self._conn.execute(
                "SELECT date FROM trading_calendar WHERE is_trading_day = 1"
                " AND date >= ? AND date <= ? ORDER BY date",
                (start, end),
            )
        ]

    def daily_gaps(self, start: str, end: str, symbols: list[str]) -> dict:
        """批量对照交易日历检查日线缺口(不复权口径,两条 SQL 扫全表)。

        每股期望起点 = max(start, 该股库内最早日期):只查"已有历史内部
        的洞 + 最近没跟上",不要求补全上市以来的全部历史;库内完全无
        数据的股票归入 no_history,不算缺口。返回
        {"gaps": {symbol: [缺失交易日]}, "no_history": [无数据代码]}。
        """
        expected = self.trading_days(start, end)
        if not expected:
            raise ValueError("交易日历为空或区间无交易日,请先 quant ingest calendar")
        first = {
            row["symbol"]: row["first"]
            for row in self._conn.execute(
                "SELECT symbol, MIN(date) AS first FROM daily_prices GROUP BY symbol"
            )
        }
        existing: dict[str, set[str]] = {}
        for row in self._conn.execute(
            "SELECT symbol, date FROM daily_prices WHERE adjust = '' AND date >= ? AND date <= ?",
            (start, end),
        ):
            existing.setdefault(row["symbol"], set()).add(row["date"])
        gaps: dict[str, list[str]] = {}
        no_history: list[str] = []
        for symbol in symbols:
            if symbol not in first:
                no_history.append(symbol)
                continue
            wanted = {day for day in expected if day >= first[symbol]}
            missing = sorted(wanted - existing.get(symbol, set()))
            if missing:
                gaps[symbol] = missing
        return {"gaps": gaps, "no_history": sorted(no_history)}

    def record_verification(
        self,
        *,
        dataset: str,
        start_date: str,
        end_date: str,
        mode: str,
        status: str,
        symbol: str | None = None,
        checked_symbols: int = 0,
        gap_count: int = 0,
        mismatch_count: int = 0,
        detail: dict | None = None,
    ) -> int:
        """写入一次完整性校验结果;status='complete' 即"完整至 end_date"标记。"""
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO data_verifications (dataset, symbol, start_date, end_date,"
                " mode, status, checked_symbols, gap_count, mismatch_count, detail_json,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset,
                    symbol,
                    start_date,
                    end_date,
                    mode,
                    status,
                    checked_symbols,
                    gap_count,
                    mismatch_count,
                    json.dumps(detail, ensure_ascii=False) if detail is not None else None,
                    _now(),
                ),
            )
        return cursor.lastrowid

    def verified_until(
        self, dataset: str = "daily_prices", symbol: str | None = None
    ) -> str | None:
        """最近一次"完整"标记的截止日期;从未校验通过返回 None。"""
        row = self._conn.execute(
            "SELECT MAX(end_date) AS date FROM data_verifications"
            " WHERE dataset = ? AND status = 'complete' AND symbol IS ?",
            (dataset, symbol),
        ).fetchone()
        return row["date"]

    def make_manifest(self, tables: list[str] | None = None, snapshot: bool = False) -> int:
        """数据版本指纹:行数 + 日期区间 + 内容哈希;可选落整库快照。

        哈希只证"数据是否变过",要真正复现历史需 snapshot=True 保留副本。
        """
        if tables is None:
            tables = [
                "symbols",
                "symbol_daily_info",
                "symbols_history",
                "trading_calendar",
                "daily_prices",
                "snapshots",
                "financial_reports",
                "dividends",
            ]
        digest = hashlib.sha256()
        row_counts: dict[str, int] = {}
        date_ranges: dict[str, list[str]] = {}
        for table in tables:
            columns = self._table_columns(table)
            row_counts[table] = self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if "date" in columns:
                span = self._conn.execute(f"SELECT MIN(date), MAX(date) FROM {table}").fetchone()
                if span[0] is not None:
                    date_ranges[table] = [span[0], span[1]]
            digest.update(table.encode("utf-8"))
            for row in self._conn.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                digest.update(repr(tuple(row)).encode("utf-8"))
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO data_manifests (created_at, tables_json, date_range_json,"
                " row_counts_json, content_hash) VALUES (?, ?, ?, ?, ?)",
                (
                    _now(),
                    json.dumps(tables),
                    json.dumps(date_ranges),
                    json.dumps(row_counts),
                    digest.hexdigest(),
                ),
            )
        manifest_id = cursor.lastrowid
        if snapshot:
            dest = (
                self.path.parent.parent
                / "backtest"
                / "manifests"
                / f"manifest_{manifest_id:04d}.db"
            )
            self.backup(dest)
            with self._conn:
                self._conn.execute(
                    "UPDATE data_manifests SET snapshot_path = ? WHERE manifest_id = ?",
                    (str(dest), manifest_id),
                )
        return manifest_id

    def manifest(self, manifest_id: int) -> dict:
        """按 ID 读取数据版本指纹记录。"""
        row = self._conn.execute(
            "SELECT * FROM data_manifests WHERE manifest_id = ?", (manifest_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"数据版本不存在: {manifest_id}")
        return dict(row)

    def table_names(self) -> list[str]:
        """全部业务表名(含 schema_migrations,排除 sqlite 内部表)。"""
        return [
            row["name"]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]

    def read_table(
        self,
        table: str,
        *,
        limit: int = 50,
        offset: int = 0,
        symbol: str | None = None,
    ) -> tuple[pd.DataFrame, int]:
        """按表分页浏览(最新写入在前);返回 (当页 DataFrame, 过滤后总行数)。

        表名走白名单校验,过滤值参数化绑定;有 symbol 列的表可按代码过滤。
        """
        if table not in self.table_names():
            raise ValueError(f"未知数据表: {table}")
        if limit < 1 or offset < 0:
            raise ValueError("limit 必须 ≥ 1,offset 必须 ≥ 0")
        where = ""
        params: tuple = ()
        if symbol is not None:
            if "symbol" not in self._table_columns(table):
                raise ValueError(f"{table} 没有 symbol 列,无法按代码过滤")
            where = " WHERE symbol = ?"
            params = (symbol,)
        total = self._conn.execute(f"SELECT COUNT(*) FROM {table}{where}", params).fetchone()[0]
        frame = self._query(
            f"SELECT * FROM {table}{where} ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return frame, total

    def status(self) -> dict:
        """各表行数、行情/快照覆盖区间、未解决 issue 数与库大小。"""
        tables = [
            row["name"]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {
            table: self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
        coverage = {}
        for table in _DATE_TABLES:
            span = self._conn.execute(
                f"SELECT MIN(date), MAX(date), COUNT(DISTINCT symbol) FROM {table}"
            ).fetchone()
            coverage[table] = {"start": span[0], "end": span[1], "symbols": span[2]}
        return {
            "path": str(self.path),
            "size_bytes": self.path.stat().st_size,
            "schema_version": max(
                (row[0] for row in self._conn.execute("SELECT version FROM schema_migrations")),
                default=0,
            ),
            "row_counts": counts,
            "coverage": coverage,
            "unresolved_issues": self._conn.execute(
                "SELECT COUNT(*) FROM data_quality_issues WHERE status = 'unresolved'"
            ).fetchone()[0],
            "verified_until": self.verified_until(),
        }

    def issues(self, symbol: str | None = None, status: str | None = None) -> pd.DataFrame:
        clauses = []
        params: list = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return self._query(
            f"SELECT * FROM data_quality_issues{where} ORDER BY issue_id DESC",
            tuple(params),
        )
