#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MYSQL_DATABASE="$(printenv MYSQL_DATABASE || true)"
MYSQL_DEFAULTS_EXTRA_FILE="$(printenv MYSQL_DEFAULTS_EXTRA_FILE || true)"
STOCK1_MIGRATION_CONFIRM="$(printenv STOCK1_MIGRATION_CONFIRM || true)"

if [[ -z "$MYSQL_DATABASE" || -z "$MYSQL_DEFAULTS_EXTRA_FILE" ]]; then
  echo "Set MYSQL_DATABASE and MYSQL_DEFAULTS_EXTRA_FILE explicitly." >&2
  exit 2
fi
if [[ "$STOCK1_MIGRATION_CONFIRM" != "apply-v1.3.0" ]]; then
  echo "Refusing migration without STOCK1_MIGRATION_CONFIRM=apply-v1.3.0." >&2
  exit 2
fi
if [[ ! "$MYSQL_DATABASE" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "MYSQL_DATABASE must be a simple existing database identifier." >&2
  exit 2
fi
if [[ ! -f "$MYSQL_DEFAULTS_EXTRA_FILE" ]]; then
  echo "MySQL client credentials file does not exist." >&2
  exit 2
fi
case "$MYSQL_DEFAULTS_EXTRA_FILE" in
  /*) ;;
  *) MYSQL_DEFAULTS_EXTRA_FILE="$PWD/$MYSQL_DEFAULTS_EXTRA_FILE" ;;
esac
mode="$(stat -c '%a' "$MYSQL_DEFAULTS_EXTRA_FILE")"
if [[ "$mode" != "600" && "$mode" != "400" ]]; then
  echo "MySQL client credentials file must have mode 600 or 400." >&2
  exit 2
fi

cd "$ROOT_DIR"
mysql_cli() {
  mysql --defaults-extra-file="$MYSQL_DEFAULTS_EXTRA_FILE" "$@"
}

legacy_versions="'0013_v1_2_0_accounts_and_ml','0014_v1_2_1_model_lifecycle','0015_v1_2_1_rollout_account_binding','0016_v1_2_1_rollout_nav_snapshots','0017_v1_2_1_rollout_account_source','0018_v1_2_1_candidate_scoped_rollout_accounts','0019_v1_2_1_promotion_observation','0020_v1_2_1_paired_incumbent_comparison','0021_v1_2_1_paired_order_batch','0022_v1_2_1_paired_market_input_fingerprint'"
legacy_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version IN ($legacy_versions)")"
if [[ "$legacy_count" != "10" ]]; then
  echo "Refusing V1.3.0 migration: expected all 10 V1.2.0/V1.2.1 prerequisite migrations; found $legacy_count." >&2
  exit 3
fi

apply_migration() {
  local versions="$1"
  local expected="$2"
  local migration="$3"
  local applied
  applied="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version IN ($versions)")"
  if [[ "$applied" == "$expected" ]]; then
    echo "Already applied: $migration"
    return
  fi
  if [[ "$applied" != "0" ]]; then
    echo "Partial migration registry for $migration ($applied of $expected versions); stop and reconcile before continuing." >&2
    exit 4
  fi
  if [[ ! -f "$ROOT_DIR/$migration" ]]; then
    echo "Migration file is missing: $migration" >&2
    exit 5
  fi
  echo "Applying $migration to $MYSQL_DATABASE"
  mysql_cli "$MYSQL_DATABASE" < "$ROOT_DIR/$migration"
  applied="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version IN ($versions)")"
  if [[ "$applied" != "$expected" ]]; then
    echo "Migration $migration did not register all expected versions ($applied of $expected)." >&2
    exit 7
  fi
}

apply_migration "'0023_v1_3_0_stock_money_flows'" 1 "sql/v1.3.0_stock_money_flows_mysql.sql"
apply_migration "'0024_v1_3_0_price_alert_rules'" 1 "sql/v1.3.0_price_alert_rules_mysql.sql"
apply_migration "'0025_v1_3_0_strategy_versions'" 1 "sql/v1.3.0_strategy_versions_mysql.sql"
apply_migration "'0026_v1_3_0_research_notes'" 1 "sql/v1.3.0_research_notes_mysql.sql"
apply_migration "'0027_v1_3_0_saved_screener_scans','0028_v1_3_0_screener_run_history'" 2 "sql/v1.3.0_saved_screener_scans_mysql.sql"
apply_migration "'0029_v1_3_0_screener_result_snapshots'" 1 "sql/v1.3.0_screener_result_snapshots_mysql.sql"
apply_migration "'0030_v1_3_0_price_alert_delivery_receipts'" 1 "sql/v1.3.0_price_alert_delivery_receipts_mysql.sql"
apply_migration "'0031_v1_3_0_paper_fill_attribution'" 1 "sql/v1.3.0_paper_fill_attribution_mysql.sql"
apply_migration "'0032_v1_3_0_workspace_layouts'" 1 "sql/v1.3.0_workspace_layouts_mysql.sql"
apply_migration "'0033_v1_3_0_stock_pool_training_tasks'" 1 "sql/v1.3.0_stock_pool_training_tasks_mysql.sql"
apply_migration "'0034_v1_3_0_stock_public_events'" 1 "sql/v1.3.0_public_events_mysql.sql"
apply_migration "'0035_v1_3_0_research_note_lock_version'" 1 "sql/v1.3.0_research_note_lock_version_mysql.sql"
apply_migration "'0036_v1_3_0_public_event_security_identity'" 1 "sql/v1.3.0_public_event_security_identity_mysql.sql"
apply_migration "'0037_v1_3_0_public_event_scan_manifests'" 1 "sql/v1.3.0_public_event_scan_manifests_mysql.sql"
apply_migration "'0038_v1_3_0_public_event_document_observations'" 1 "sql/v1.3.0_public_event_document_observations_mysql.sql"
apply_migration "'0039_v1_3_0_public_event_candidate_reviews'" 1 "sql/v1.3.0_public_event_candidate_reviews_mysql.sql"
apply_migration "'0040_v1_3_0_public_event_candidate_evidence'" 1 "sql/v1.3.0_public_event_candidate_evidence_mysql.sql"
apply_migration "'0041_v1_3_0_public_event_page_response_digests'" 1 "sql/v1.3.0_public_event_page_response_digests_mysql.sql"
apply_migration "'0042_v1_3_0_candidate_review_corrections'" 1 "sql/v1.3.0_candidate_review_corrections_mysql.sql"
apply_migration "'0043_v1_3_0_stock_pool_training_task_cancellation'" 1 "sql/v1.3.0_stock_pool_training_task_cancellation_mysql.sql"
apply_migration "'0044_v1_3_0_stock_pool_training_task_logs'" 1 "sql/v1.3.0_stock_pool_training_task_logs_mysql.sql"
apply_migration "'0045_v1_3_0_stock_pool_prediction_monitoring'" 1 "sql/v1.3.0_stock_pool_prediction_monitoring_mysql.sql"
apply_migration "'0046_v1_3_0_stock_pool_training_task_queue'" 1 "sql/v1.3.0_stock_pool_training_task_queue_mysql.sql"
apply_migration "'0047_v1_3_0_paper_corporate_action_applications'" 1 "sql/0047_v1_3_0_paper_corporate_action_applications.sql"
apply_migration "'0048_v1_3_0_paper_strategy_signal_linkage'" 1 "sql/0048_v1_3_0_paper_strategy_signal_linkage.sql"
apply_migration "'0049_v1_3_0_paper_cash_dividend_applications'" 1 "sql/0049_v1_3_0_paper_cash_dividend_applications.sql"
apply_migration "'0050_v1_3_0_paper_rights_issue_subscriptions'" 1 "sql/0050_v1_3_0_paper_rights_issue_subscriptions.sql"
apply_migration "'0051_v1_3_0_paper_rights_issue_allotment_settlement'" 1 "sql/0051_v1_3_0_paper_rights_issue_allotment_settlement.sql"
apply_migration "'0052_v1_3_0_paper_dividend_fifo_tax'" 1 "sql/0052_v1_3_0_paper_dividend_fifo_tax.sql"
apply_migration "'0053_v1_3_0_alert_rules_and_preferences'" 1 "sql/0053_v1_3_0_alert_rules_and_preferences.sql"
apply_migration "'0054_v1_3_0_watchlist_notes_preferences'" 1 "sql/0054_v1_3_0_watchlist_notes_preferences.sql"
apply_migration "'0055_v1_3_0_research_note_strategy_link','0056_v1_3_0_corporate_action_fact_versions'" 1 "sql/0055_v1_3_0_research_note_strategy_link.sql"
apply_migration "'0056_v1_3_0_corporate_action_fact_versions'" 1 "sql/0056_v1_3_0_corporate_action_fact_versions.sql"

all_v130_versions="'0023_v1_3_0_stock_money_flows','0024_v1_3_0_price_alert_rules','0025_v1_3_0_strategy_versions','0026_v1_3_0_research_notes','0027_v1_3_0_saved_screener_scans','0028_v1_3_0_screener_run_history','0029_v1_3_0_screener_result_snapshots','0030_v1_3_0_price_alert_delivery_receipts','0031_v1_3_0_paper_fill_attribution','0032_v1_3_0_workspace_layouts','0033_v1_3_0_stock_pool_training_tasks','0034_v1_3_0_stock_public_events','0035_v1_3_0_research_note_lock_version','0036_v1_3_0_public_event_security_identity','0037_v1_3_0_public_event_scan_manifests','0038_v1_3_0_public_event_document_observations','0039_v1_3_0_public_event_candidate_reviews','0040_v1_3_0_public_event_candidate_evidence','0041_v1_3_0_public_event_page_response_digests','0042_v1_3_0_candidate_review_corrections','0043_v1_3_0_stock_pool_training_task_cancellation','0044_v1_3_0_stock_pool_training_task_logs','0045_v1_3_0_stock_pool_prediction_monitoring','0046_v1_3_0_stock_pool_training_task_queue','0047_v1_3_0_paper_corporate_action_applications','0048_v1_3_0_paper_strategy_signal_linkage','0049_v1_3_0_paper_cash_dividend_applications','0050_v1_3_0_paper_rights_issue_subscriptions','0051_v1_3_0_paper_rights_issue_allotment_settlement','0052_v1_3_0_paper_dividend_fifo_tax','0053_v1_3_0_alert_rules_and_preferences','0054_v1_3_0_watchlist_notes_preferences','0055_v1_3_0_research_note_strategy_link','0056_v1_3_0_corporate_action_fact_versions'"
applied_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version IN ($all_v130_versions)")"
if [[ "$applied_count" != "34" ]]; then
  echo "V1.3.0 migration registry incomplete: expected 34 versions, found $applied_count." >&2
  exit 6
fi

echo "V1.3.0 MySQL migrations verified for database $MYSQL_DATABASE."
