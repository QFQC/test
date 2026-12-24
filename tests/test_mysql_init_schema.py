from pathlib import Path
import re

from ashare.database import Base, PROJECT_ROOT


def _all_schema_sql() -> str:
    sql_dir = PROJECT_ROOT / "sql"
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(sql_dir.glob("*.sql")))


def _table_definition(sql: str, table_name: str) -> str:
    matches = list(re.finditer(
        rf"CREATE TABLE(?: IF NOT EXISTS)?\s+{re.escape(table_name)}\s*\(",
        sql, re.IGNORECASE,
    ))
    assert matches, f"missing MySQL DDL for {table_name}"
    start = matches[-1].end()
    depth, quote, index = 1, None, start
    while index < len(sql) and depth:
        char = sql[index]
        if quote:
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        index += 1
    assert depth == 0, f"unclosed CREATE TABLE for {table_name}"
    body = sql[start:index - 1]
    for statement in sql.split(";"):
        if not re.search(rf"ALTER TABLE\s+{re.escape(table_name)}\b", statement, re.IGNORECASE):
            continue
        for column in re.finditer(
            r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z0-9_]+)\s+([A-Z][A-Z0-9_]*(?:\s*\([^)]*\))?)",
            statement, re.IGNORECASE,
        ):
            body += f"\n{column.group(1)} {column.group(2)}"
    return body



def test_mysql_bootstrap_and_migrations_cover_every_orm_table():
    sql = _all_schema_sql()
    created = set(re.findall(r"CREATE TABLE(?: IF NOT EXISTS)?\s+([a-zA-Z0-9_]+)", sql, re.IGNORECASE))
    assert set(Base.metadata.tables).issubset(created)


def test_mysql_init_script_contains_bootstrap_and_all_legacy_migration_versions():
    sql = (PROJECT_ROOT / "sql" / "v1.2.0_init_mysql.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS schema_migrations" in sql
    assert "CREATE TABLE IF NOT EXISTS schema_migration_bootstrap" in sql
    for version in (
        "0001_stock_master", "0002_market_data_base", "0003_collect_task_items",
        "0004_collect_task_lease", "0005_collect_log_lookup", "0006_daily_bar_market_fields",
        "0007_daily_valuation_fields", "0008_market_coverage_indexes", "0009_paper_trading",
        "0010_daily_price_limits", "0011_paper_execution_watermark", "0012_paper_order_expiry",
    ):
        assert version in sql


def test_mysql_collection_adjustment_migration_is_additive_and_registered():
    migration = (PROJECT_ROOT / "sql" / "0057_market_collection_adjust_type.sql").read_text(
        encoding="utf-8"
    )
    assert "ADD COLUMN adjust_type VARCHAR(8) NOT NULL DEFAULT ''qfq''" in migration
    assert "information_schema.columns" in migration
    assert "PREPARE stock1_0057_stmt" in migration
    assert "0057_market_collection_adjust_type" in migration
    assert "DELETE FROM" not in migration.upper()
    assert "DROP TABLE" not in migration.upper()
    assert "daily_bars" not in migration


def test_mysql_init_script_has_user_account_ownership_constraints():
    sql = (PROJECT_ROOT / "sql" / "v1.2.0_init_mysql.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS app_users" in sql
    assert "CREATE TABLE IF NOT EXISTS app_sessions" in sql
    assert "CREATE TABLE IF NOT EXISTS password_reset_tokens" in sql
    assert "password_reset_tokens" in sql
    assert "CREATE TABLE IF NOT EXISTS app_user_paper_accounts" in sql
    assert "REFERENCES app_users(id)" in sql
    assert "REFERENCES paper_accounts(id)" in sql

def test_mysql_bootstrap_and_migrations_cover_every_orm_column():
    sql = _all_schema_sql()
    for table_name, table in Base.metadata.tables.items():
        definition = _table_definition(sql, table_name)
        for column in table.columns:
            column_pattern = rf"^\s*{re.escape(column.name)}\s+[A-Z][A-Z0-9_]*(?:\s*\([^)]*\))?"
            assert re.search(column_pattern, definition, re.IGNORECASE | re.MULTILINE), (
                f"missing column {table_name}.{column.name} in MySQL bootstrap"
            )

def test_mysql_v120_incremental_upgrade_adds_only_new_application_tables():
    sql = (PROJECT_ROOT / "sql" / "v1.2.0_upgrade_mysql.sql").read_text(encoding="utf-8")
    created = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-zA-Z0-9_]+)", sql, re.IGNORECASE))
    expected = {
        "app_users", "app_sessions", "password_reset_tokens",
        "user_watchlists", "user_watchlist_stocks",
        "ml_model_versions", "ml_stock_predictions",
        "app_user_paper_accounts",
    }
    assert created == expected
    assert "0013_v1_2_0_accounts_and_ml" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()
    assert "CREATE TABLE IF NOT EXISTS daily_bars" not in sql
