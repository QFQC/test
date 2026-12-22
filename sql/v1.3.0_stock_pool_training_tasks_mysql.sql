-- V1.3.0 owner-scoped durable stock-pool model training task history.
CREATE TABLE IF NOT EXISTS stock_pool_training_tasks (
    id BIGINT NOT NULL AUTO_INCREMENT,
    owner_id VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    source VARCHAR(30) NOT NULL,
    adjust_type VARCHAR(8) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    horizon INT NOT NULL,
    stock_pool_id CHAR(16) NOT NULL,
    request_json LONGTEXT NOT NULL,
    result_json LONGTEXT NULL,
    error_code VARCHAR(80) NULL,
    created_at DATETIME(6) NOT NULL,
    started_at DATETIME(6) NOT NULL,
    finished_at DATETIME(6) NULL,
    heartbeat_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_stock_pool_training_owner_created (owner_id, created_at),
    KEY idx_stock_pool_training_status_created (status, created_at),
    CONSTRAINT ck_stock_pool_training_task_status
        CHECK (status IN ('running','succeeded','failed')),
    CONSTRAINT ck_stock_pool_training_task_dates
        CHECK (start_date < end_date),
    CONSTRAINT ck_stock_pool_training_task_horizon
        CHECK (horizon BETWEEN 1 AND 60)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0033_v1_3_0_stock_pool_training_tasks', REPEAT('0', 64));
