-- V1.3.0 account-isolated price threshold alert rules and idempotent events.
CREATE TABLE IF NOT EXISTS stock_price_alert_rules (
    id BIGINT NOT NULL AUTO_INCREMENT,
    owner_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    direction VARCHAR(8) NOT NULL,
    target_price DECIMAL(20,4) NOT NULL,
    source VARCHAR(30) NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    last_evaluated_date DATE NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    KEY idx_price_alert_owner_active (owner_id,is_active,created_at),
    KEY idx_price_alert_code_source (code,source),
    CONSTRAINT ck_price_alert_direction CHECK (direction IN ('above','below')),
    CONSTRAINT ck_price_alert_target CHECK (target_price > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS stock_price_alert_events (
    id BIGINT NOT NULL AUTO_INCREMENT,
    rule_id BIGINT NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    trade_date DATE NOT NULL,
    observed_price DECIMAL(20,4) NOT NULL,
    target_price DECIMAL(20,4) NOT NULL,
    is_read TINYINT(1) NOT NULL DEFAULT 0,
    read_at DATETIME NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_price_alert_event_once (rule_id,trade_date),
    KEY idx_price_alert_events_owner_created (owner_id,created_at),
    CONSTRAINT fk_price_alert_event_rule FOREIGN KEY (rule_id)
        REFERENCES stock_price_alert_rules(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0024_v1_3_0_price_alert_rules', REPEAT('0', 64));
