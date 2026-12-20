-- FreedomQuant 初始模型(与 docs/DATABASE_VALIDATION.md 附录 A 一致)。
-- PRAGMA 与 schema_migrations 由 Store 迁移器负责,本文件只含业务 DDL。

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
