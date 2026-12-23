-- Persist owner-scoped strategy signals and bind paper orders/fills structurally.
CREATE TABLE IF NOT EXISTS paper_strategy_signals (
    signal_id CHAR(36) NOT NULL,
    signal_run_id CHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    strategy_definition_id CHAR(36) NOT NULL,
    strategy_version_number INT NOT NULL,
    strategy_key VARCHAR(80) NOT NULL,
    config_sha256 CHAR(64) NOT NULL,
    signal_date DATE NOT NULL,
    execute_date DATE NULL,
    code VARCHAR(10) NOT NULL,
    action VARCHAR(8) NOT NULL,
    score DECIMAL(20,8) NOT NULL,
    reason TEXT NOT NULL,
    target_weight DECIMAL(12,8) NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (signal_id),
    UNIQUE KEY uq_paper_strategy_signal_run_code (signal_run_id,code),
    KEY idx_paper_strategy_signal_owner_date (owner_id,signal_date,execute_date),
    KEY idx_paper_strategy_signal_strategy_version (strategy_definition_id,strategy_version_number),
    CONSTRAINT fk_paper_strategy_signal_definition
        FOREIGN KEY (strategy_definition_id) REFERENCES stock_strategy_definitions(id)
        ON DELETE RESTRICT,
    CONSTRAINT ck_paper_strategy_signal_version CHECK (strategy_version_number > 0),
    CONSTRAINT ck_paper_strategy_signal_action CHECK (action IN ('buy','sell','hold')),
    CONSTRAINT ck_paper_strategy_signal_dates CHECK (execute_date IS NULL OR execute_date >= signal_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE paper_orders
    ADD COLUMN strategy_signal_id CHAR(36) NULL,
    ADD KEY idx_paper_orders_strategy_signal (strategy_signal_id),
    ADD CONSTRAINT fk_paper_order_strategy_signal
        FOREIGN KEY (strategy_signal_id) REFERENCES paper_strategy_signals(signal_id)
        ON DELETE RESTRICT;

ALTER TABLE paper_fills
    ADD COLUMN strategy_signal_id CHAR(36) NULL,
    ADD KEY idx_paper_fills_strategy_signal (strategy_signal_id),
    ADD CONSTRAINT fk_paper_fill_strategy_signal
        FOREIGN KEY (strategy_signal_id) REFERENCES paper_strategy_signals(signal_id)
        ON DELETE RESTRICT;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0048_v1_3_0_paper_strategy_signal_linkage', REPEAT('0', 64));
