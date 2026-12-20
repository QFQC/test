-- Upgrade an existing V1.2.0 MySQL schema to accept explicit no-limit IPO sessions.
-- Fresh databases created with sql/v1.2.0_init_mysql.sql already include this value.
SET @drop_status_check = IF(
    EXISTS (
        SELECT 1
        FROM information_schema.TABLE_CONSTRAINTS
        WHERE CONSTRAINT_SCHEMA = DATABASE()
          AND TABLE_NAME = 'daily_price_limits'
          AND CONSTRAINT_NAME = 'ck_daily_price_limits_security_status'
          AND CONSTRAINT_TYPE = 'CHECK'
    ),
    'ALTER TABLE daily_price_limits DROP CHECK ck_daily_price_limits_security_status',
    'SELECT 1'
);
PREPARE stock1_stmt FROM @drop_status_check;
EXECUTE stock1_stmt;
DEALLOCATE PREPARE stock1_stmt;

SET @add_status_check = IF(
    EXISTS (
        SELECT 1
        FROM information_schema.TABLE_CONSTRAINTS
        WHERE CONSTRAINT_SCHEMA = DATABASE()
          AND TABLE_NAME = 'daily_price_limits'
          AND CONSTRAINT_NAME = 'ck_daily_price_limits_security_status'
          AND CONSTRAINT_TYPE = 'CHECK'
    ),
    'SELECT 1',
    'ALTER TABLE daily_price_limits ADD CONSTRAINT ck_daily_price_limits_security_status CHECK (security_status IN (''active'',''suspended'',''delisted'',''unknown'',''no_limit''))'
);
PREPARE stock1_stmt FROM @add_status_check;
EXECUTE stock1_stmt;
DEALLOCATE PREPARE stock1_stmt;
