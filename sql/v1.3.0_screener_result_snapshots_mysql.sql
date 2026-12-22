-- V1.3.0 immutable result rows for owner-scoped screener history.
CREATE TABLE IF NOT EXISTS stock_screener_run_results (
    run_id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    ordinal SMALLINT UNSIGNED NOT NULL,
    code VARCHAR(16) NOT NULL,
    result_json JSON NOT NULL,
    PRIMARY KEY (run_id,ordinal),
    KEY idx_stock_screener_result_owner_run (owner_id,run_id),
    KEY idx_stock_screener_result_owner_code (owner_id,code),
    CONSTRAINT fk_stock_screener_result_run
        FOREIGN KEY (run_id) REFERENCES stock_screener_runs(id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0029_v1_3_0_screener_result_snapshots', REPEAT('0', 64));
