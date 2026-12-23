-- Idempotent MySQL schema for confirmed paper-account share entitlements.
CREATE TABLE IF NOT EXISTS paper_corporate_action_applications (
    id VARCHAR(36) NOT NULL,
    account_id VARCHAR(36) NOT NULL,
    event_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    record_date DATE NOT NULL,
    effective_date DATE NOT NULL,
    record_date_quantity INT NOT NULL,
    entitlement_quantity INT NOT NULL,
    shares_per_10 DECIMAL(20,8) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    contract_sha256 CHAR(64) NOT NULL,
    applied_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_paper_corporate_action_account_event (account_id,event_id),
    KEY idx_paper_corporate_action_account_effective (account_id,effective_date),
    KEY idx_paper_corporate_action_event (event_id,code),
    CONSTRAINT fk_paper_corporate_action_account
        FOREIGN KEY (account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
    CONSTRAINT fk_paper_corporate_action_event
        FOREIGN KEY (event_id) REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT ck_paper_corporate_action_quantities
        CHECK (record_date_quantity > 0 AND entitlement_quantity > 0),
    CONSTRAINT ck_paper_corporate_action_dates_ratio
        CHECK (effective_date >= record_date AND shares_per_10 > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0047_v1_3_0_paper_corporate_action_applications', REPEAT('0', 64));
