-- 004: 策略每日选股归档(strategy_picks)
-- 同一 (day, strategy, params_hash) 重算时整组替换;不同日/不同参数永久保留,
-- 供"历史评估记录"再分析与多策略对比。schema 见 docs/DATABASE_VALIDATION.md §3.13。
CREATE TABLE strategy_picks (
    pick_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    day           TEXT NOT NULL,
    strategy      TEXT NOT NULL,
    params_hash   TEXT NOT NULL,
    params_json   TEXT,
    symbol        TEXT NOT NULL,
    rank          INTEGER NOT NULL CHECK (rank >= 1),
    score         REAL,
    reason        TEXT,
    name          TEXT,
    industry      TEXT,
    close         REAL,
    universe_size INTEGER,
    created_at    TEXT NOT NULL,
    UNIQUE (day, strategy, params_hash, symbol)
);
CREATE INDEX idx_picks_strategy_day ON strategy_picks(strategy, day);
