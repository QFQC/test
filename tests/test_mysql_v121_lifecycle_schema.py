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
    assert "DROP TABLE" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()
