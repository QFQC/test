-- V1.3.0 durable in-app alert delivery receipts.
CREATE TABLE IF NOT EXISTS stock_price_alert_deliveries (
    id BIGINT NOT NULL AUTO_INCREMENT,
    event_id BIGINT NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    channel VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempt_count INT NOT NULL DEFAULT 0,
    delivered_at DATETIME NULL,
    last_error_code VARCHAR(64) NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_price_alert_delivery_channel (event_id,channel),
    KEY idx_price_alert_delivery_owner_status (owner_id,status,created_at),
    CONSTRAINT ck_price_alert_delivery_channel CHECK (channel IN ('in_app')),
    CONSTRAINT ck_price_alert_delivery_status CHECK (status IN ('pending','delivered','failed')),
    CONSTRAINT ck_price_alert_delivery_attempts CHECK (attempt_count >= 0),
    CONSTRAINT fk_price_alert_delivery_event FOREIGN KEY (event_id)
        REFERENCES stock_price_alert_events(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0030_v1_3_0_price_alert_delivery_receipts', REPEAT('0', 64));
