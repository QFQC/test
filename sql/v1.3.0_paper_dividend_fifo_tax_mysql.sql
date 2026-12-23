ALTER TABLE paper_cash_dividend_applications
    ADD COLUMN tax_lots_initialized TINYINT(1) NOT NULL DEFAULT 0;

-- Persist FIFO cash-dividend acquisition batches and sale-level withholding allocations.
CREATE TABLE IF NOT EXISTS paper_dividend_tax_lots (
 id VARCHAR(36) NOT NULL,
 account_id VARCHAR(36) NOT NULL,
 application_id VARCHAR(36) NOT NULL,
 code VARCHAR(10) NOT NULL,
 acquisition_date DATE NOT NULL,
 source_fill_id VARCHAR(36) NULL,
 source_rights_subscription_id VARCHAR(36) NULL,
 original_quantity INT NOT NULL,
 remaining_quantity INT NOT NULL,
 cash_per_share DECIMAL(20,8) NOT NULL,
 created_at DATETIME NOT NULL,
 PRIMARY KEY (id),
 UNIQUE KEY uq_paper_dividend_tax_lot_fill (application_id,source_fill_id),
 UNIQUE KEY uq_paper_dividend_tax_lot_rights (application_id,source_rights_subscription_id),
 KEY idx_paper_dividend_tax_lot_fifo (account_id,code,acquisition_date,application_id),
 CONSTRAINT fk_paper_dividend_tax_lot_account FOREIGN KEY (account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_lot_application FOREIGN KEY (application_id) REFERENCES paper_cash_dividend_applications(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_lot_fill FOREIGN KEY (source_fill_id) REFERENCES paper_fills(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_lot_rights FOREIGN KEY (source_rights_subscription_id) REFERENCES paper_rights_issue_subscriptions(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_dividend_tax_lot_quantity CHECK (original_quantity > 0 AND remaining_quantity >= 0 AND remaining_quantity <= original_quantity),
 CONSTRAINT ck_paper_dividend_tax_lot_cash CHECK (cash_per_share > 0),
 CONSTRAINT ck_paper_dividend_tax_lot_source CHECK ((source_fill_id IS NOT NULL AND source_rights_subscription_id IS NULL) OR (source_fill_id IS NULL AND source_rights_subscription_id IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS paper_dividend_tax_allocations (
 id VARCHAR(36) NOT NULL,
 account_id VARCHAR(36) NOT NULL,
 application_id VARCHAR(36) NOT NULL,
 tax_lot_id VARCHAR(36) NOT NULL,
 fill_id VARCHAR(36) NOT NULL,
 sale_date DATE NOT NULL,
 sold_quantity INT NOT NULL,
 tax_rate DECIMAL(6,4) NOT NULL,
 tax_amount DECIMAL(20,4) NOT NULL,
 created_at DATETIME NOT NULL,
 PRIMARY KEY (id),
 UNIQUE KEY uq_paper_dividend_tax_allocation_lot_fill (tax_lot_id,fill_id),
 KEY idx_paper_dividend_tax_allocation_account_sale (account_id,sale_date),
 KEY idx_paper_dividend_tax_allocation_application (application_id,fill_id),
 CONSTRAINT fk_paper_dividend_tax_allocation_account FOREIGN KEY (account_id) REFERENCES paper_accounts(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_allocation_application FOREIGN KEY (application_id) REFERENCES paper_cash_dividend_applications(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_allocation_lot FOREIGN KEY (tax_lot_id) REFERENCES paper_dividend_tax_lots(id) ON DELETE RESTRICT,
 CONSTRAINT fk_paper_dividend_tax_allocation_fill FOREIGN KEY (fill_id) REFERENCES paper_fills(id) ON DELETE RESTRICT,
 CONSTRAINT ck_paper_dividend_tax_allocation_values CHECK (sold_quantity > 0 AND tax_rate IN (0,0.1,0.2) AND tax_amount >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0052_v1_3_0_paper_dividend_fifo_tax', REPEAT('0', 64));
