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
if [[ "$STOCK1_MIGRATION_CONFIRM" != "apply-0057" ]]; then
  echo "Refusing migration without STOCK1_MIGRATION_CONFIRM=apply-0057." >&2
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

table_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='collect_tasks'")"
if [[ "$table_count" != "1" ]]; then
  echo "Refusing migration: existing collect_tasks table was not found." >&2
  exit 3
fi

column_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='collect_tasks' AND column_name='adjust_type'")"
migration_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version='0057_market_collection_adjust_type'")"

if [[ "$column_count" == "1" && "$migration_count" == "1" ]]; then
  echo "Already applied: 0057_market_collection_adjust_type"
  exit 0
fi
if [[ "$column_count" != "0" && "$column_count" != "1" ]]; then
  echo "Unexpected collect_tasks.adjust_type column state: $column_count" >&2
  exit 4
fi
if [[ "$migration_count" != "0" && "$migration_count" != "1" ]]; then
  echo "Unexpected migration registry state: $migration_count" >&2
  exit 5
fi

echo "Applying 0057_market_collection_adjust_type to existing database $MYSQL_DATABASE"
mysql_cli "$MYSQL_DATABASE" < "$ROOT_DIR/sql/0057_market_collection_adjust_type.sql"

column_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='collect_tasks' AND column_name='adjust_type'")"
migration_count="$(mysql_cli --batch --skip-column-names "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM schema_migrations WHERE version='0057_market_collection_adjust_type'")"
if [[ "$column_count" != "1" || "$migration_count" != "1" ]]; then
  echo "Migration verification failed: column=$column_count registry=$migration_count" >&2
  exit 6
fi

echo "Migration 0057 verified. Existing collection tasks default to qfq; market data rows were not modified."
