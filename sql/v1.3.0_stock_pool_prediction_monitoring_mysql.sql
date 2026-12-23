-- V1.3.0 real inference monitoring evidence from authenticated requests.
CREATE TABLE IF NOT EXISTS ml_stock_pool_prediction_monitor_events (
 id BIGINT NOT NULL AUTO_INCREMENT,
 owner_id VARCHAR(64) NOT NULL,
 pool_id CHAR(16) NOT NULL,
 horizon_days INT NOT NULL,
 model_version VARCHAR(120) NOT NULL,
 status VARCHAR(16) NOT NULL,
 error_code VARCHAR(80) NULL,
 feature_missingness_json LONGTEXT NOT NULL,
 input_drift_json LONGTEXT NOT NULL,
 prediction_distribution_json LONGTEXT NOT NULL,
 created_at DATETIME(6) NOT NULL,
 PRIMARY KEY(id),
 KEY idx_ml_prediction_monitor_owner_pool(owner_id,pool_id,horizon_days,id),
 CONSTRAINT ck_ml_prediction_monitor_status CHECK(status IN ('succeeded','failed')),
 CONSTRAINT ck_ml_prediction_monitor_horizon CHECK(horizon_days BETWEEN 1 AND 60)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO schema_migrations(version,checksum)
VALUES ('0045_v1_3_0_stock_pool_prediction_monitoring', REPEAT('0',64));
