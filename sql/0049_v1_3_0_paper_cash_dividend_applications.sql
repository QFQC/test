-- Persist gross cash-dividend entitlement and its source-bound payment posting.
CREATE TABLE IF NOT EXISTS paper_cash_dividend_applications (
    id VARCHAR(36) NOT NULL,
    account_id VARCHAR(36) NOT NULL,
    event_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    record_date DATE NOT NULL,
    payment_date DATE NOT NULL,
    eligible_quantity INT NOT NULL,
    cash_per_share DECIMAL(20,8) NOT NULL,
    gross_amount DECIMAL(20,4) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    contract_sha256 CHAR(64) NOT NULL,
    applied_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_paper_cash_dividend_account_event (account_id,event_id),
    KEY idx_paper_cash_dividend_account_payment (account_id,payment_date),
    KEY idx_paper_cash_dividend_event (event_id,code),
    CONSTRAINT fk_paper_cash_dividend_account FOREIGN KEY (account_id)
        REFERENCES paper_accounts(id) ON DELETE RESTRICT,
    CONSTRAINT fk_paper_cash_dividend_event FOREIGN KEY (event_id)
        REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT ck_paper_cash_dividend_amounts
        CHECK (eligible_quantity > 0 AND cash_per_share > 0 AND gross_amount > 0),
    CONSTRAINT ck_paper_cash_dividend_dates CHECK (payment_date >= record_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0049_v1_3_0_paper_cash_dividend_applications', REPEAT('0', 64));
