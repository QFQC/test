-- V1.3.0 provider-attributed daily capital-flow observations.
-- Amount columns preserve Tushare Pro moneyflow semantics and units.
CREATE TABLE IF NOT EXISTS stock_money_flows (
    code VARCHAR(10) NOT NULL,
    trade_date DATE NOT NULL,
    source VARCHAR(30) NOT NULL,
    buy_small_amount DOUBLE NULL,
    sell_small_amount DOUBLE NULL,
    buy_medium_amount DOUBLE NULL,
    sell_medium_amount DOUBLE NULL,
    buy_large_amount DOUBLE NULL,
    sell_large_amount DOUBLE NULL,
    buy_extra_large_amount DOUBLE NULL,
    sell_extra_large_amount DOUBLE NULL,
    net_amount DOUBLE NULL,
    collected_at DATETIME NOT NULL,
    PRIMARY KEY (code, trade_date, source),
    KEY idx_stock_money_flows_date_source (trade_date, source, code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations(version, checksum)
VALUES ('0023_v1_3_0_stock_money_flows', REPEAT('0', 64));
