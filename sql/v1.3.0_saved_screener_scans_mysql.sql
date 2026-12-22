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
