-- Explicit rights subscriptions debit paper cash but never assume allotment.
CREATE TABLE IF NOT EXISTS paper_rights_issue_subscriptions (
    id VARCHAR(36) NOT NULL,
    account_id VARCHAR(36) NOT NULL,
    event_id VARCHAR(64) NOT NULL,
    code VARCHAR(10) NOT NULL,
    record_date DATE NOT NULL,
    subscription_start_date DATE NOT NULL,
    subscription_end_date DATE NOT NULL,
    new_shares_listing_date DATE NOT NULL,
    entitled_quantity INT NOT NULL,
    subscribed_quantity INT NOT NULL,
    unsubscribed_quantity INT NOT NULL,
    subscription_price DECIMAL(20,8) NOT NULL,
    subscription_amount DECIMAL(20,4) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'pending_allotment',
    document_sha256 CHAR(64) NOT NULL,
    contract_sha256 CHAR(64) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_paper_rights_subscription_account_event (account_id,event_id),
    KEY idx_paper_rights_subscription_account_window (account_id,subscription_end_date),
    KEY idx_paper_rights_subscription_event (event_id,code),
    CONSTRAINT fk_paper_rights_subscription_account FOREIGN KEY (account_id)
        REFERENCES paper_accounts(id) ON DELETE RESTRICT,
    CONSTRAINT fk_paper_rights_subscription_event FOREIGN KEY (event_id)
        REFERENCES stock_public_events(id) ON DELETE RESTRICT,
    CONSTRAINT ck_paper_rights_subscription_quantities
        CHECK (entitled_quantity > 0 AND subscribed_quantity > 0 AND unsubscribed_quantity >= 0
               AND subscribed_quantity + unsubscribed_quantity = entitled_quantity),
    CONSTRAINT ck_paper_rights_subscription_amounts
        CHECK (subscription_price > 0 AND subscription_amount > 0),
    CONSTRAINT ck_paper_rights_subscription_dates
        CHECK (record_date <= subscription_start_date
               AND subscription_start_date <= subscription_end_date
               AND subscription_end_date <= new_shares_listing_date),
    CONSTRAINT ck_paper_rights_subscription_status CHECK (status = 'pending_allotment')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0050_v1_3_0_paper_rights_issue_subscriptions', REPEAT('0', 64));
