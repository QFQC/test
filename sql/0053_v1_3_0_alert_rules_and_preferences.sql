-- V1.3.0 configurable alert rules, immutable trigger snapshots and in-app preferences.
ALTER TABLE stock_price_alert_rules
    ADD COLUMN rule_type VARCHAR(24) NOT NULL DEFAULT 'price',
    ADD COLUMN condition_json TEXT NULL,
    ADD COLUMN rule_version INT NOT NULL DEFAULT 1,
    ADD COLUMN valid_from DATE NULL,
    ADD COLUMN valid_until DATE NULL,
    ADD COLUMN frequency VARCHAR(16) NOT NULL DEFAULT 'daily',
    MODIFY COLUMN target_price DECIMAL(20,4) NULL;

UPDATE stock_price_alert_rules
SET condition_json=JSON_OBJECT(
    'operator', CASE WHEN direction='above' THEN 'gte' ELSE 'lte' END,
    'value', CAST(target_price AS CHAR)
)
WHERE condition_json IS NULL OR condition_json='';

ALTER TABLE stock_price_alert_rules
    MODIFY COLUMN condition_json TEXT NOT NULL,
    ADD CONSTRAINT ck_price_alert_rule_type
      CHECK (rule_type IN ('price','indicator','volume_price','financial','announcement','corporate_action','model_signal')),
    ADD CONSTRAINT ck_price_alert_rule_version CHECK (rule_version >= 1),
    ADD CONSTRAINT ck_price_alert_rule_frequency CHECK (frequency IN ('daily','once'));

ALTER TABLE stock_price_alert_events
    MODIFY COLUMN observed_price DECIMAL(20,4) NULL,
    MODIFY COLUMN target_price DECIMAL(20,4) NULL,
    ADD COLUMN rule_version INT NOT NULL DEFAULT 1,
    ADD COLUMN condition_snapshot_json TEXT NULL,
    ADD COLUMN observed_data_json TEXT NULL;

ALTER TABLE stock_price_alert_deliveries
    DROP CHECK ck_price_alert_delivery_status,
    ADD CONSTRAINT ck_price_alert_delivery_status
      CHECK (status IN ('pending','delivered','failed','suppressed'));

CREATE TABLE IF NOT EXISTS stock_alert_notification_preferences (
    owner_id VARCHAR(64) NOT NULL,
    in_app_enabled TINYINT(1) NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (owner_id),
    CONSTRAINT fk_alert_preferences_owner FOREIGN KEY (owner_id)
      REFERENCES app_users(id) ON DELETE CASCADE,
    CONSTRAINT ck_alert_preferences_in_app CHECK (in_app_enabled IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0053_v1_3_0_alert_rules_and_preferences', REPEAT('0', 64));
