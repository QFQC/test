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
    assert "promotion_observation_done" in sql
    assert "l.rollout_state='active'" in sql
    assert "promoted.action='promoted'" in sql
    assert "completed.action='promotion_observation_done'" in sql
    assert "SHA2(" in sql
    assert "promotion-observation-complete:" in sql
    assert "INSERT IGNORE INTO schema_migrations" in sql
    assert "0019_v1_2_1_promotion_observation" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()


def test_v121_paired_incumbent_comparison_migration_creates_scoped_tables():
    sql = (PROJECT_ROOT / "sql" / "v1.2.1_paired_incumbent_comparison_mysql.sql").read_text(encoding="utf-8")
    created = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-zA-Z0-9_]+)", sql, re.I))
    assert created == {
        "ml_stock_pool_paired_comparison_runs",
        "ml_stock_pool_paired_comparison_accounts",
        "ml_stock_pool_paired_comparison_nav",
    }
    assert "uq_pair_run_candidate(owner_id,pool_id,horizon_days,candidate_version_id)" in sql
    assert "uq_pair_run_idempotency(owner_id,idempotency_key)" in sql
    assert "uq_pair_account_role(comparison_run_id,role)" in sql
    assert "uq_pair_nav_run_day(comparison_run_id,trade_date)" in sql


def test_v121_paired_incumbent_comparison_migration_enforces_identity_and_evidence():
    sql = (PROJECT_ROOT / "sql" / "v1.2.1_paired_incumbent_comparison_mysql.sql").read_text(encoding="utf-8")
    for constraint in (
        "fk_pair_run_lifecycle", "fk_pair_run_candidate_version",
        "fk_pair_run_incumbent_version", "fk_pair_account_run_scope",
        "fk_pair_account_owner", "fk_pair_account_account",
        "fk_pair_account_model_version", "fk_pair_nav_run",
        "fk_pair_nav_candidate_binding", "fk_pair_nav_incumbent_binding",
    ):
        assert constraint in sql
    assert "execution_fingerprint CHAR(64) NOT NULL" in sql
    assert "candidate_ledger_sha256 CHAR(64) NOT NULL" in sql
    assert "incumbent_ledger_sha256 CHAR(64) NOT NULL" in sql
    assert "candidate_version_id <> incumbent_version_id" in sql
    assert "FOREIGN KEY(owner_id,pool_id,horizon_days,candidate_version_id)" in sql
    assert "FOREIGN KEY(owner_id,pool_id,horizon_days,incumbent_version_id)" in sql
    assert "FOREIGN KEY(comparison_run_id,owner_id,pool_id,horizon_days)" in sql
    assert "candidate_role='candidate' AND incumbent_role='incumbent'" in sql
    assert "candidate_account_id <> incumbent_account_id" in sql
    assert "0020_v1_2_1_paired_incumbent_comparison" in sql
    assert "INSERT IGNORE INTO schema_migrations" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()


def test_v121_mysql_workflow_applies_promotion_and_paired_comparison_migrations_in_order():
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "project-ci.yml").read_text(encoding="utf-8")
    promotion = "sql/v1.2.1_promotion_observation_mysql.sql"
    paired = "sql/v1.2.1_paired_incumbent_comparison_mysql.sql"
    order_batch = "sql/v1.2.1_paired_order_batch_mysql.sql"
    market_input = "sql/v1.2.1_paired_market_input_fingerprint_mysql.sql"
    assert workflow.count(promotion) >= 3
    assert workflow.count(paired) >= 3
    assert workflow.count(order_batch) >= 3
    assert workflow.count(market_input) >= 3
    assert workflow.index(promotion) < workflow.index(paired) < workflow.index(order_batch) < workflow.index(market_input)
    assert "paired_order_batch_migration_count" in workflow
    assert "market_input_migration_count" in workflow
    assert "market_input_column_count" in workflow


def test_v121_paired_market_input_migration_adds_shared_fingerprint():
    sql=(PROJECT_ROOT/"sql"/"v1.2.1_paired_market_input_fingerprint_mysql.sql").read_text(encoding="utf-8")
    assert "market_input_sha256 CHAR(64) NULL" in sql
    assert "information_schema.columns" in sql
    assert "0022_v1_2_1_paired_market_input_fingerprint" in sql
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()
