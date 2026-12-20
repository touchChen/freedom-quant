-- 数据完整性校验:日历缺口检查 + 接口在线比对的结果留痕。
-- status='complete' 的行即"某数据集截至 end_date 已核验完整"的标记。
CREATE TABLE data_verifications (
    verify_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset         TEXT NOT NULL,
    symbol          TEXT,
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('calendar', 'online')),
    status          TEXT NOT NULL CHECK (status IN ('complete', 'gaps', 'mismatch')),
    checked_symbols INTEGER NOT NULL DEFAULT 0,
    gap_count       INTEGER NOT NULL DEFAULT 0,
    mismatch_count  INTEGER NOT NULL DEFAULT 0,
    detail_json     TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX idx_verifications_lookup
    ON data_verifications(dataset, status, end_date);
