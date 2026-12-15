#!/usr/bin/env bash
# NyumbaFlow daily backup (M8 Stage 4).
# Usage: BACKUP_DIR=/path ./scripts/backup.sh
# Env: PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE (defaults: localhost/postgres/nyumbaflow)
# Writes a custom-format dump; retention deletes dumps older than RETENTION_DAYS (default 7).
# Copy $BACKUP_DIR off-host (object storage) — a local-only backup is not a backup.
set -euo pipefail
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
mkdir -p "$BACKUP_DIR"
TS="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUP_DIR/nyumbaflow-$TS.dump"
pg_dump -Fc -f "$OUT"
ls -lh "$OUT"
find "$BACKUP_DIR" -name 'nyumbaflow-*.dump' -mtime +"$RETENTION_DAYS" -delete
echo "backup complete: $OUT"
