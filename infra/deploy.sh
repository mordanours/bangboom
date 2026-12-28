#!/usr/bin/env bash
set -euo pipefail
trap 'echo "[deploy] ERROR at line $LINENO (exit $?)" >&2' ERR

# Safe, idempotent production deploy script for BangBoom.
# Target host: 4 vCPU / 3.6 GiB RAM / 40 GB SSD (mordanours.site).
# NEVER wipes data/ or prunes live Docker volumes.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.production}"
NGINX_CONF="${NGINX_CONF:-infra/nginx.conf}"
MIN_FREE_GB="${MIN_FREE_GB:-3}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-60}"

echo "[deploy] Repo root: $REPO_ROOT"

# 1. Required tools
for cmd in docker awk df grep; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "[deploy] ERROR: Required command not found: $cmd" >&2
    exit 1
  fi
done
if ! docker compose version >/dev/null 2>&1; then
  echo "[deploy] ERROR: Docker Compose v2 plugin ('docker compose') is required." >&2
  exit 1
fi
if [ ! -f "$COMPOSE_FILE" ]; then
  echo "[deploy] ERROR: Compose file not found: $COMPOSE_FILE" >&2
  exit 1
fi

# 2. Validate .env.production (never print secret values)
if [ ! -f "$ENV_FILE" ]; then
  echo "[deploy] ERROR: Missing $ENV_FILE. Copy .env.production.example -> $ENV_FILE, fill secrets, and run: chmod 600 $ENV_FILE" >&2
  exit 1
fi

ENV_MODE="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || true)"
if [ -n "$ENV_MODE" ] && [ "$ENV_MODE" != "600" ] && [ "$ENV_MODE" != "400" ]; then
  echo "[deploy] WARN: $ENV_FILE permissions are $ENV_MODE (recommended: chmod 600 $ENV_FILE)."
fi

if grep -Eq '^[[:space:]]*[^#[:space:]][^=]*=.*CHANGE_ME' "$ENV_FILE"; then
  echo "[deploy] ERROR: $ENV_FILE still contains CHANGE_ME placeholder values. Replace them before deploying." >&2
  exit 1
fi

MISSING_KEYS=0
for required_key in ADMIN_PASSWORD JWT_SECRET FERNET_KEY APP_PUBLIC_URL; do
  line="$(grep -E "^[[:space:]]*${required_key}=" "$ENV_FILE" | tail -n 1 || true)"
  val="${line#*=}"
  val="${val%\"}"
  val="${val#\"}"
  val="${val%\'}"
  val="${val#\'}"
  val="$(printf '%s' "$val" | awk '{$1=$1; print}')"
  if [ -z "$line" ] || [ -z "$val" ]; then
    echo "[deploy] ERROR: Required env key missing or empty in $ENV_FILE: $required_key" >&2
    MISSING_KEYS=1
  fi
done
if [ "$MISSING_KEYS" -ne 0 ]; then
  exit 1
fi

APP_PUBLIC_URL_LINE="$(grep -E '^[[:space:]]*APP_PUBLIC_URL=' "$ENV_FILE" | tail -n 1 || true)"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_LINE#*=}"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_VAL%\"}"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_VAL#\"}"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_VAL%\'}"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_VAL#\'}"
APP_PUBLIC_URL_VAL="${APP_PUBLIC_URL_VAL%/}"

# 3. Disk check (>= MIN_FREE_GB)
if ! [[ "$MIN_FREE_GB" =~ ^[0-9]+$ ]]; then
  echo "[deploy] ERROR: MIN_FREE_GB must be an integer (got '$MIN_FREE_GB')." >&2
  exit 1
fi
MIN_FREE_MB=$((MIN_FREE_GB * 1024))
FREE_MB="$(df -Pm "$REPO_ROOT" | awk 'NR==2 {print $4}')"
if [ -z "$FREE_MB" ] || [ "$FREE_MB" -lt "$MIN_FREE_MB" ]; then
  echo "[deploy] ERROR: Free disk ${FREE_MB:-unknown} MiB is below required minimum ${MIN_FREE_MB} MiB (${MIN_FREE_GB} GB)." >&2
  echo "[deploy] Clean old backups or unused build cache manually before retrying (do NOT delete data/)." >&2
  exit 1
fi
echo "[deploy] Disk check OK: ${FREE_MB} MiB free (>= ${MIN_FREE_MB} MiB)."

# 4. RAM & swap check (warnings only; frontend vite build sets max-old-space-size=1536)
if [ -r /proc/meminfo ]; then
  MEM_AVAIL_KB="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo || true)"
  SWAP_TOTAL_KB="$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo || true)"
  if [ -n "${MEM_AVAIL_KB:-}" ]; then
    MEM_AVAIL_MB=$((MEM_AVAIL_KB / 1024))
    if [ "$MEM_AVAIL_MB" -lt 1800 ]; then
      echo "[deploy] WARN: MemAvailable is ${MEM_AVAIL_MB} MiB (< 1800 MiB). Frontend build (NODE_OPTIONS=1536m) may OOM without swap."
    else
      echo "[deploy] Memory check OK: ${MEM_AVAIL_MB} MiB available."
    fi
  fi
  if [ "${SWAP_TOTAL_KB:-0}" -eq 0 ]; then
    echo "[deploy] WARN: No swap detected. Consider adding a 2 GB swapfile on the 3.6 GiB host to protect image builds."
  fi
elif command -v free >/dev/null 2>&1; then
  MEM_AVAIL_MB="$(free -m | awk '/^Mem:/ {print $7}')"
  if [ -n "${MEM_AVAIL_MB:-}" ] && [ "$MEM_AVAIL_MB" -lt 1800 ]; then
    echo "[deploy] WARN: Available RAM is ${MEM_AVAIL_MB} MiB (< 1800 MiB). Ensure swap is configured before building."
  fi
fi

# 5. SSL cert preflight (prevents mini-muse-web crash loop on fresh server)
if [ -f "$NGINX_CONF" ]; then
  CERT_PATH="$(awk '/^[[:space:]]*ssl_certificate[[:space:]]+/ {sub(/;$/, "", $2); print $2; exit}' "$NGINX_CONF" || true)"
  KEY_PATH="$(awk '/^[[:space:]]*ssl_certificate_key[[:space:]]+/ {sub(/;$/, "", $2); print $2; exit}' "$NGINX_CONF" || true)"
  _check_tls_file() {
    local path="$1"
    local label="$2"
    [ -z "$path" ] && return 0
    if [ -r "$path" ]; then
      return 0
    fi
    if [ "$(id -u)" -ne 0 ]; then
      if command -v sudo >/dev/null 2>&1 && sudo -n test -r "$path" 2>/dev/null; then
        return 0
      fi
      # /etc/letsencrypt/live is normally 0700 root:root; Docker reads it as root when mounting.
      local parent_dir
      parent_dir="$(dirname "$path")"
      if [ ! -x "$parent_dir" ] && [ -d "/etc/letsencrypt" ]; then
        echo "[deploy] WARN: Running as non-root ($(id -un)); cannot inspect root-only $label ($path). Continuing (Docker mounts it as root)."
        return 0
      fi
    fi
    echo "[deploy] ERROR: TLS $label not found: $path" >&2
    echo "[deploy] Issue it first (see docs/mini-muse/deploy-phase-b.md), e.g.:" >&2
    echo "  sudo certbot certonly --standalone -d mordanours.site -d www.mordanours.site" >&2
    exit 1
  }
  _check_tls_file "$CERT_PATH" "certificate"
  _check_tls_file "$KEY_PATH" "private key"
  if [ -n "$CERT_PATH" ] && [ -r "$CERT_PATH" ] && [ -n "$KEY_PATH" ] && [ -r "$KEY_PATH" ]; then
    echo "[deploy] TLS cert check OK: $CERT_PATH"
  fi
fi

# 6. Ensure persistent bind-mount directories exist (never wipes data/)
mkdir -p "$REPO_ROOT/data/db" "$REPO_ROOT/data/memory" "$REPO_ROOT/data/files/general" "$REPO_ROOT/data/files/spaces" "$REPO_ROOT/data/users"
DB_MODE="$(stat -c '%a' "$REPO_ROOT/data/db" 2>/dev/null || true)"
if [ -n "$DB_MODE" ] && [[ "$DB_MODE" =~ [0-7][0-7][4-7]$ ]]; then
  echo "[deploy] WARN: data/db is world-readable ($DB_MODE). Consider: chmod 700 data/db"
fi

# 7. Online-safe pre-deploy backup if SQLite DB already exists
BACKUP_NOTE="skipped (first deploy; no data/db/muse.sqlite yet)"
if [ -f "$REPO_ROOT/data/db/muse.sqlite" ]; then
  echo "[deploy] Running online-safe pre-deploy backup..."
  bash "$SCRIPT_DIR/backup.sh"
  BACKUP_NOTE="completed (latest file in backups/)"
fi

# 8. Record previous commit & validate compose config
PREV_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo 'unknown')"
docker compose -f "$COMPOSE_FILE" config --quiet

# 9. Build & start services (never passes --volumes / -v or prunes live volumes)
echo "[deploy] Building and starting containers via $COMPOSE_FILE ..."
docker compose -f "$COMPOSE_FILE" up -d --build

# 10. Poll API /api/health inside mini-muse-api (up to HEALTH_TIMEOUT_SECONDS)
echo "[deploy] Waiting for mini-muse-api /api/health (timeout ${HEALTH_TIMEOUT_SECONDS}s)..."
START_TS="$(date +%s)"
HEALTH_RESPONSE=""
while true; do
  if HEALTH_RESPONSE="$(docker exec mini-muse-api python -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3); body = r.read().decode('utf-8'); assert r.status == 200; print(body)" 2>/dev/null)"; then
    break
  fi
  NOW_TS="$(date +%s)"
  ELAPSED=$((NOW_TS - START_TS))
  if [ "$ELAPSED" -ge "$HEALTH_TIMEOUT_SECONDS" ]; then
    echo "[deploy] ERROR: mini-muse-api did not become healthy within ${HEALTH_TIMEOUT_SECONDS}s." >&2
    docker compose -f "$COMPOSE_FILE" ps >&2 || true
    docker compose -f "$COMPOSE_FILE" logs --tail=60 api >&2 || true
    exit 1
  fi
  sleep 2
done

# 11. Verify web container status, reload nginx.conf (bind-mounted), and check HTTPS endpoint
WEB_STATE="$(docker inspect -f '{{.State.Status}}' mini-muse-web 2>/dev/null || echo 'missing')"
if [ "$WEB_STATE" != "running" ]; then
  echo "[deploy] ERROR: mini-muse-web is not running (state: $WEB_STATE)." >&2
  docker compose -f "$COMPOSE_FILE" logs --tail=60 web >&2 || true
  exit 1
fi
docker exec mini-muse-web nginx -s reload >/dev/null 2>&1 || true

HTTPS_CHECK="skipped (curl not installed)"
if command -v curl >/dev/null 2>&1; then
  PROBE_HOST="${APP_PUBLIC_URL_VAL#https://}"
  PROBE_HOST="${PROBE_HOST#http://}"
  PROBE_HOST="${PROBE_HOST%%/*}"
  PROBE_HOST="${PROBE_HOST%%:*}"
  PROBE_HOST="${PROBE_HOST:-mordanours.site}"
  if curl -fsSk --max-time 5 --resolve "${PROBE_HOST}:443:127.0.0.1" "https://${PROBE_HOST}/api/health" >/dev/null 2>&1; then
    HTTPS_CHECK="OK (https://${PROBE_HOST}/api/health -> 127.0.0.1)"
  else
    HTTPS_CHECK="WARN (local HTTPS probe failed; verify firewall/DNS/nginx logs)"
  fi
fi

# 12. Clean summary & rollback hint
WS_BASE="${APP_PUBLIC_URL_VAL/https:\/\//wss://}"
WS_BASE="${WS_BASE/http:\/\//ws://}"

echo ""
echo "========================================"
echo " BangBoom Deploy Complete"
echo "========================================"
docker compose -f "$COMPOSE_FILE" ps
echo ""
echo "API health : $HEALTH_RESPONSE"
echo "HTTPS probe: $HTTPS_CHECK"
echo "Backup     : $BACKUP_NOTE"
echo "Public URL : $APP_PUBLIC_URL_VAL"
echo "OAuth CB   : ${APP_PUBLIC_URL_VAL}/api/connectors/oauth/callback"
echo "Bridge WS  : ${WS_BASE}/api/bridge/ws"
echo "Prev commit: $PREV_COMMIT"
echo ""
echo "Rollback hint (NEVER run 'docker compose down -v'):"
echo "  1) Code rollback: git checkout <previous-commit> && docker compose -f $COMPOSE_FILE up -d --build"
echo "  2) Data restore : stop api, extract backup tarball to ./data (see docs/mini-muse/deploy-phase-b.md), restart api"
echo "========================================"
