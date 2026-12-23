-- V1.3.0 durable stock-pool training queue, worker lease and finite retry.
ALTER TABLE stock_pool_training_tasks
    DROP CHECK ck_stock_pool_training_task_status,
    MODIFY COLUMN started_at DATETIME(6) NULL,
    ADD COLUMN attempt_count INT NOT NULL DEFAULT 0 AFTER cancel_requested,
    ADD COLUMN max_attempts INT NOT NULL DEFAULT 3 AFTER attempt_count,
    ADD COLUMN next_retry_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) AFTER max_attempts,
    ADD COLUMN lease_token VARCHAR(64) NULL AFTER next_retry_at,
    ADD COLUMN lease_expires_at DATETIME(6) NULL AFTER lease_token,
    ADD CONSTRAINT ck_stock_pool_training_task_status
        CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
    ADD CONSTRAINT ck_stock_pool_training_attempts
        CHECK (attempt_count >= 0 AND max_attempts BETWEEN 1 AND 5);

CREATE INDEX idx_stock_pool_training_queue
    ON stock_pool_training_tasks(status,next_retry_at,created_at);

INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0046_v1_3_0_stock_pool_training_task_queue', REPEAT('0',64));
