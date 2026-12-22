-- V1.3.0 owner-scoped saved stock screener definitions.
CREATE TABLE IF NOT EXISTS stock_saved_scans (
    id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    name VARCHAR(100) NOT NULL,
    criteria_json JSON NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_stock_saved_scan_owner_name (owner_id,name),
    KEY idx_stock_saved_scan_owner_updated (owner_id,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0027_v1_3_0_saved_screener_scans', REPEAT('0', 64));

-- V1.3.0 owner-scoped immutable screener execution history.
CREATE TABLE IF NOT EXISTS stock_screener_runs (
    id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    scanned_at DATETIME NOT NULL,
    source VARCHAR(30) NOT NULL,
    adjust_type VARCHAR(8) NOT NULL,
    criteria_json JSON NOT NULL,
    result_count INT UNSIGNED NOT NULL,
    matched_codes_json JSON NOT NULL,
    quality_policy VARCHAR(255) NOT NULL,
    financial_pit_policy VARCHAR(255) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_stock_screener_run_owner_time (owner_id,scanned_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0028_v1_3_0_screener_run_history', REPEAT('0', 64));
