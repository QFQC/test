-- Owner-scoped strategy definitions with append-only reproducible parameter snapshots.
CREATE TABLE IF NOT EXISTS stock_strategy_definitions (
    id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    name VARCHAR(100) NOT NULL,
    strategy_key VARCHAR(80) NOT NULL,
    is_archived TINYINT(1) NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_stock_strategy_owner_name (owner_id,name),
    KEY idx_stock_strategy_owner_updated (owner_id,is_archived,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS stock_strategy_versions (
    id BIGINT NOT NULL AUTO_INCREMENT,
    strategy_id CHAR(36) NOT NULL,
    version_number INT NOT NULL,
    params_json JSON NOT NULL,
    change_note VARCHAR(500) NOT NULL,
    config_sha256 CHAR(64) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_stock_strategy_version (strategy_id,version_number),
    CONSTRAINT fk_stock_strategy_version_definition
        FOREIGN KEY (strategy_id) REFERENCES stock_strategy_definitions(id)
        ON DELETE RESTRICT,
    CONSTRAINT ck_stock_strategy_version_positive CHECK (version_number > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0025_v1_3_0_strategy_versions', REPEAT('0', 64));
