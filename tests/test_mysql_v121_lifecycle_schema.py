from pathlib import Path
import re
from ashare.config import PROJECT_ROOT

def test_v121_mysql_migration_creates_scoped_lifecycle_tables():
    sql=(PROJECT_ROOT/"sql"/"v1.2.1_model_lifecycle_mysql.sql").read_text(encoding="utf-8")
    created=set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-zA-Z0-9_]+)",sql,re.I))
    assert created == {
        "ml_stock_pool_model_versions",
        "ml_stock_pool_model_lifecycle",
        "ml_stock_pool_model_audit",
        "ml_stock_pool_rollout_accounts",
    }
    assert "PRIMARY KEY(owner_id,pool_id,horizon_days)" in sql
    assert "UNIQUE KEY uq_pool_model_version(owner_id,pool_id,horizon_days,model_version)" in sql
    assert "UNIQUE KEY uq_pool_model_audit_idempotency(owner_id,idempotency_key)" in sql

def test_v121_mysql_migration_has_state_constraints_and_foreign_keys():
    sql=(PROJECT_ROOT/"sql"/"v1.2.1_model_lifecycle_mysql.sql").read_text(encoding="utf-8")
    for state in ("candidate","champion","previous","rejected","rolled_back","shadow","active","safe_disabled"):
        assert state in sql
    assert "REFERENCES ml_stock_pool_model_versions(id)" in sql
    assert "0014_v1_2_1_model_lifecycle" in sql
    assert "0015_v1_2_1_rollout_account_binding" in sql
    assert "REFERENCES app_user_paper_accounts(user_id,account_id)" in sql
    assert "UNIQUE KEY uq_pool_rollout_account(account_id)" in sql
    assert "market_source VARCHAR(30) NOT NULL DEFAULT 'baostock'" in sql
    assert "adjust_type VARCHAR(10) NOT NULL DEFAULT 'qfq'" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()


def test_v121_rollout_nav_migration_is_scoped_and_idempotent():
    sql=(PROJECT_ROOT/"sql"/"v1.2.1_rollout_nav_mysql.sql").read_text(encoding="utf-8")
    assert "ml_stock_pool_rollout_nav_snapshots" in sql
    assert "uq_pool_rollout_nav_day(owner_id,pool_id,horizon_days,candidate_version_id,trade_date)" in sql
    assert "input_sha256 CHAR(64) NOT NULL" in sql
    assert "0016_v1_2_1_rollout_nav_snapshots" in sql
    assert "REFERENCES ml_stock_pool_model_lifecycle(owner_id,pool_id,horizon_days)" in sql
    assert "REFERENCES ml_stock_pool_model_versions(id)" in sql
    assert "REFERENCES ml_stock_pool_model_versions(id)" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()


def test_v121_rollout_account_source_compatibility_migration_is_idempotent():
    from pathlib import Path

    sql = Path("sql/v1.2.1_rollout_account_source_mysql.sql").read_text(encoding="utf-8")
    assert "information_schema.columns" in sql
    assert "market_source" in sql
    assert "adjust_type" in sql
    assert "0017_v1_2_1_rollout_account_source" in sql


def test_v121_candidate_scoped_rollout_account_migration_is_idempotent():
    sql=(PROJECT_ROOT/"sql"/"v1.2.1_candidate_scoped_rollout_accounts_mysql.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT UNIQUE FIRST" in sql
    assert "candidate_version_id BIGINT UNSIGNED NULL" in sql
    assert "uq_pool_rollout_candidate(owner_id,pool_id,horizon_days,candidate_version_id)" in sql
    assert "fk_pool_rollout_candidate" in sql
    assert "REFERENCES ml_stock_pool_model_versions(owner_id,pool_id,horizon_days,id)" in sql
    assert "uq_pool_model_version_identity(owner_id,pool_id,horizon_days,id)" in sql
    assert "a.action='shadow_started'" in sql
    assert "a.created_at<=b.created_at" in sql
    assert "ix_pool_rollout_account_lifecycle(owner_id,pool_id,horizon_days)" in sql
    assert "information_schema.statistics" in sql
    assert sql.index("ADD KEY ix_pool_rollout_account_lifecycle") < sql.index("DROP PRIMARY KEY")
    assert "0018_v1_2_1_candidate_scoped_rollout_accounts" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()


def test_v121_promotion_observation_migration_backfills_only_legacy_active_champions():
    sql = (PROJECT_ROOT / "sql" / "v1.2.1_promotion_observation_mysql.sql").read_text(
        encoding="utf-8"
    )
    assert "promotion_observation_completed" in sql
    assert "l.rollout_state='active'" in sql
    assert "promoted.action='promoted'" in sql
    assert "completed.action='promotion_observation_completed'" in sql
    assert "SHA2(" in sql
    assert "promotion-observation-complete:" in sql
    assert "INSERT IGNORE INTO schema_migrations" in sql
    assert "0019_v1_2_1_promotion_observation" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()
