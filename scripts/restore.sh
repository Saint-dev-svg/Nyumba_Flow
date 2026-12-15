#!/usr/bin/env bash
# NyumbaFlow restore (M8 Stage 4). Destructive: requires CONFIRM_RESTORE=yes.
# Usage: CONFIRM_RESTORE=yes ./scripts/restore.sh <dump-file> [target-database]
# Env: PGHOST PGPORT PGUSER PGPASSWORD (defaults localhost/postgres)
set -euo pipefail
SRC="${1:?usage: restore.sh <dump-file> [target-database]}"
TARGET_DB="${2:-${PGDATABASE:-nyumbaflow}}"
if [[ "${CONFIRM_RESTORE:-}" != "yes" ]]; then
  echo "Refusing to restore without CONFIRM_RESTORE=yes" >&2
  exit 1
fi
case "$SRC" in
  *.dump)
    # Recreate target database then restore custom-format dump.
    dropdb --if-exists "$TARGET_DB"
    createdb "$TARGET_DB"
    pg_restore --no-owner --no-privileges -d "$TARGET_DB" "$SRC"
    ;;
  *.sql.gz)
    dropdb --if-exists "$TARGET_DB"
    createdb "$TARGET_DB"
    gunzip -c "$SRC" | psql -d "$TARGET_DB" -v ON_ERROR_STOP=1 -q
    ;;
  *)
    echo "Unsupported dump format: $SRC (expected .dump or .sql.gz)" >&2
    exit 1
    ;;
esac
echo "restore complete into $TARGET_DB from $SRC"
