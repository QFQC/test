-- V1.3.0 append-only owner-scoped training task lifecycle log.
CREATE TABLE IF NOT EXISTS stock_pool_training_task_logs (
 id BIGINT NOT NULL AUTO_INCREMENT,
 task_id BIGINT NOT NULL,
 owner_id VARCHAR(64) NOT NULL,
 event VARCHAR(40) NOT NULL,
 message VARCHAR(240) NOT NULL,
 detail_json LONGTEXT NOT NULL,
 created_at DATETIME(6) NOT NULL,
 PRIMARY KEY(id),
 KEY idx_stock_pool_training_log_task(task_id,id),
 KEY idx_stock_pool_training_log_owner(owner_id,created_at),
 CONSTRAINT fk_stock_pool_training_log_task FOREIGN KEY(task_id)
   REFERENCES stock_pool_training_tasks(id) ON DELETE CASCADE,
 CONSTRAINT ck_stock_pool_training_log_event CHECK(event REGEXP '^[a-z][a-z0-9_]{1,39}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0044_v1_3_0_stock_pool_training_task_logs', REPEAT('0',64));
