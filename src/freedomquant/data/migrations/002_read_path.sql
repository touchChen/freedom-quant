-- 读路径 DB 化:单股财务报表(资产负债表三项 + 报告类型)与快照 PB
ALTER TABLE financial_reports ADD COLUMN report_type TEXT;
ALTER TABLE financial_reports ADD COLUMN total_assets REAL;
ALTER TABLE financial_reports ADD COLUMN total_equity REAL;
ALTER TABLE financial_reports ADD COLUMN total_liabilities REAL;
ALTER TABLE snapshots ADD COLUMN pb REAL;
