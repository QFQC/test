-- V1.3.0 configurable alert rules, immutable trigger snapshots and in-app preferences.
-- Guard additive DDL for safe release-time replay.
SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN rule_type VARCHAR(24) NOT NULL DEFAULT ''price''',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='rule_type');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN condition_json TEXT NULL',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='condition_json');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN rule_version INT NOT NULL DEFAULT 1',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='rule_version');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN valid_from DATE NULL',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='valid_from');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN valid_until DATE NULL',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='valid_until');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD COLUMN frequency VARCHAR(16) NOT NULL DEFAULT ''daily''',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND column_name='frequency');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

ALTER TABLE stock_price_alert_rules MODIFY COLUMN target_price DECIMAL(20,4) NULL;
UPDATE stock_price_alert_rules
SET condition_json=JSON_OBJECT(
 'operator', CASE WHEN direction='above' THEN 'gte' ELSE 'lte' END,
 'value', CAST(target_price AS CHAR)
)
WHERE condition_json IS NULL OR condition_json='';
ALTER TABLE stock_price_alert_rules MODIFY COLUMN condition_json TEXT NOT NULL;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD CONSTRAINT ck_price_alert_rule_type CHECK (rule_type IN (''price'',''indicator'',''volume_price'',''financial'',''announcement'',''corporate_action'',''model_signal''))',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND constraint_name='ck_price_alert_rule_type');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD CONSTRAINT ck_price_alert_rule_version CHECK (rule_version >= 1)',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND constraint_name='ck_price_alert_rule_version');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_rules ADD CONSTRAINT ck_price_alert_rule_frequency CHECK (frequency IN (''daily'',''once''))',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_price_alert_rules' AND constraint_name='ck_price_alert_rule_frequency');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

ALTER TABLE stock_price_alert_events
 MODIFY COLUMN observed_price DECIMAL(20,4) NULL,
 MODIFY COLUMN target_price DECIMAL(20,4) NULL;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_events ADD COLUMN rule_version INT NOT NULL DEFAULT 1',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_events' AND column_name='rule_version');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_events ADD COLUMN condition_snapshot_json TEXT NULL',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_events' AND column_name='condition_snapshot_json');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_events ADD COLUMN observed_data_json TEXT NULL',
 'SELECT 1') FROM information_schema.columns WHERE table_schema=DATABASE()
 AND table_name='stock_price_alert_events' AND column_name='observed_data_json');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0, 'SELECT 1',
 'ALTER TABLE stock_price_alert_deliveries DROP CHECK ck_price_alert_delivery_status')
 FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_price_alert_deliveries' AND constraint_name='ck_price_alert_delivery_status'
 AND constraint_type='CHECK');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

SET @ddl = (SELECT IF(COUNT(*)=0,
 'ALTER TABLE stock_price_alert_deliveries ADD CONSTRAINT ck_price_alert_delivery_status CHECK (status IN (''pending'',''delivered'',''failed'',''suppressed''))',
 'SELECT 1') FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()
 AND table_name='stock_price_alert_deliveries' AND constraint_name='ck_price_alert_delivery_status');
PREPARE alert_stmt FROM @ddl; EXECUTE alert_stmt; DEALLOCATE PREPARE alert_stmt;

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
