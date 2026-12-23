-- V1.3.0 training task cancellation request and terminal state.
ALTER TABLE stock_pool_training_tasks
    DROP CHECK ck_stock_pool_training_task_status,
    ADD COLUMN cancel_requested BOOLEAN NOT NULL DEFAULT FALSE AFTER heartbeat_at,
    ADD CONSTRAINT ck_stock_pool_training_task_status
        CHECK (status IN ('running','succeeded','failed','cancelled'));

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0043_v1_3_0_stock_pool_training_task_cancellation', REPEAT('0', 64));
