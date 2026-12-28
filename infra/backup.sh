#!/usr/bin/env bash
set -euo pipefail
trap 'echo "[backup] ERROR at line $LINENO (exit $?)" >&2' ERR

# Online-safe backup for BangBoom (SQLite WAL + memory + files).
# Uses Python's sqlite3.Connection.backup() instead of raw cp on a live WAL DB.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

DATA_DIR="${DATA_DIR:-$REPO_ROOT/data}"
BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"

if ! [[ "$KEEP_DAYS" =~ ^[0-9]+$ ]]; then
  echo "[backup] ERROR: KEEP_DAYS must be a non-negative integer (got '$KEEP_DAYS')." >&2
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "[backup] ERROR: python3/python not found; required for safe SQLite backup." >&2
  exit 1
fi

if [ ! -d "$DATA_DIR" ]; then
  echo "[backup] ERROR: DATA_DIR does not exist: $DATA_DIR" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true

TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
ARCHIVE_NAME="mini-muse-${TIMESTAMP}.tar.gz"
ARCHIVE_PATH="$BACKUP_DIR/$ARCHIVE_NAME"
TMP_ARCHIVE="$BACKUP_DIR/.${ARCHIVE_NAME}.tmp"
STAGING_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "$STAGING_DIR" "$TMP_ARCHIVE"
}
trap cleanup EXIT

mkdir -p "$STAGING_DIR/data"

HAS_CONTENT=0
DB_SRC="$DATA_DIR/db/muse.sqlite"
if [ -f "$DB_SRC" ]; then
  mkdir -p "$STAGING_DIR/data/db"
  DB_DST="$STAGING_DIR/data/db/muse.sqlite"
  if [ -w "$DB_SRC" ] && [ -w "$(dirname "$DB_SRC")" ]; then
    "$PYTHON_BIN" - "$DB_SRC" "$DB_DST" <<'PY'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
src_conn = sqlite3.connect(src_path, timeout=30.0)
dst_conn = sqlite3.connect(dst_path)
try:
    src_conn.execute("PRAGMA busy_timeout = 5000;")
    src_conn.backup(dst_conn)
    row = dst_conn.execute("PRAGMA integrity_check;").fetchone()
    status = row[0] if row else "unknown"
    if status != "ok":
        raise SystemExit(f"SQLite backup integrity_check failed: {status}")
finally:
    dst_conn.close()
    src_conn.close()
PY
  elif command -v docker >/dev/null 2>&1 && [ "$(docker inspect -f '{{.State.Running}}' mini-muse-api 2>/dev/null || true)" = "true" ]; then
    CONTAINER_TMP="/tmp/muse-backup-${TIMESTAMP}.sqlite"
    docker exec mini-muse-api python - "$CONTAINER_TMP" <<'PY'
import sqlite3
import sys

dst_path = sys.argv[1]
src_conn = sqlite3.connect("/data/db/muse.sqlite", timeout=30.0)
dst_conn = sqlite3.connect(dst_path)
try:
    src_conn.execute("PRAGMA busy_timeout = 5000;")
    src_conn.backup(dst_conn)
    row = dst_conn.execute("PRAGMA integrity_check;").fetchone()
    status = row[0] if row else "unknown"
    if status != "ok":
        raise SystemExit(f"SQLite backup integrity_check failed: {status}")
finally:
    dst_conn.close()
    src_conn.close()
PY
    docker cp "mini-muse-api:${CONTAINER_TMP}" "$DB_DST"
    docker exec mini-muse-api rm -f "$CONTAINER_TMP" >/dev/null 2>&1 || true
  else
    echo "[backup] ERROR: Cannot open $DB_SRC as non-root $(id -un). Re-run with: sudo bash infra/backup.sh" >&2
    exit 1
  fi
  chmod 600 "$DB_DST" 2>/dev/null || true
  HAS_CONTENT=1
  echo "[backup] SQLite online backup + integrity_check OK: muse.sqlite"
else
  echo "[backup] WARN: SQLite database not found at $DB_SRC (skipping DB backup)."
fi

# Preserve auto-generated local key files if present so backups stay decryptable.
for key_file in .fernet_key .jwt_secret; do
  if [ -r "$DATA_DIR/db/$key_file" ]; then
    mkdir -p "$STAGING_DIR/data/db"
    cp "$DATA_DIR/db/$key_file" "$STAGING_DIR/data/db/$key_file"
    chmod 600 "$STAGING_DIR/data/db/$key_file" 2>/dev/null || true
    HAS_CONTENT=1
  fi
done

for subdir in memory files users; do
  if [ -d "$DATA_DIR/$subdir" ]; then
    cp -R "$DATA_DIR/$subdir" "$STAGING_DIR/data/$subdir"
    HAS_CONTENT=1
  elif [ "$subdir" != "users" ]; then
    echo "[backup] WARN: Optional directory missing: $DATA_DIR/$subdir"
  fi
done

if [ "$HAS_CONTENT" -eq 0 ]; then
  echo "[backup] ERROR: Nothing found to back up under $DATA_DIR." >&2
  exit 1
fi

tar -czf "$TMP_ARCHIVE" -C "$STAGING_DIR" data
chmod 600 "$TMP_ARCHIVE" 2>/dev/null || true

# Verify gzip + tar structure before promoting archive (write TOC to file to avoid SIGPIPE with grep -q under pipefail).
tar -tzf "$TMP_ARCHIVE" > "$STAGING_DIR/toc.txt"
if [ -f "$DB_SRC" ]; then
  grep -qx "data/db/muse.sqlite" "$STAGING_DIR/toc.txt"
fi

mv "$TMP_ARCHIVE" "$ARCHIVE_PATH"

# Retention pruning (only removes mini-muse-*.tar.gz in BACKUP_DIR).
PRUNED_COUNT=0
while IFS= read -r old_file; do
  [ -n "$old_file" ] || continue
  rm -f "$old_file"
  PRUNED_COUNT=$((PRUNED_COUNT + 1))
done < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name "mini-muse-*.tar.gz" -mtime +"$KEEP_DAYS" -print)

ARCHIVE_SIZE="$(du -h "$ARCHIVE_PATH" | awk '{print $1}')"
FREE_DISK="$(df -h "$BACKUP_DIR" | awk 'NR==2 {print $4}')"

echo "[backup] OK: $ARCHIVE_PATH ($ARCHIVE_SIZE)"
echo "[backup] Retention: KEEP_DAYS=$KEEP_DAYS, pruned=$PRUNED_COUNT, free_disk=$FREE_DISK"
echo "[backup] Note: Archive contains encrypted DB/files (and local key files if auto-generated); keep BACKUP_DIR restricted (chmod 700)."
