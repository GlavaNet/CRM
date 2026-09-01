#!/bin/bash
#
# GlavaNet CRM - Weekly Encrypted Backup (3-2-1 rule)
#
# Copy 1: live production DB (untouched by this script)
# Copy 2: local backup on a second disk/mount
# Copy 3: offsite - choose ONE or BOTH of the methods below
#
# Requires: sqlite3, age (https://github.com/FiloSottile/age)
# Optional: rclone (for cloud offsite), tailscale + ssh (for remote-device offsite)
#
# Setup once:
#   age-keygen -o ~/.age/backup-key.txt
#   chmod 600 ~/.age/backup-key.txt
#   -> back up this key file SEPARATELY from your backups (password manager, printed copy, etc.)
#   -> the public key it prints goes into BACKUP_AGE_RECIPIENT in .env
#
# All values below are read from .env (same file/loader the rest of GlavaNet CRM uses).
# Nothing sensitive is hardcoded here, so this script is safe to commit as-is.
#
# Add to .env:
#   CRM_DATA_DIR=/path/to/data
#   BACKUP_LOCAL_DIR=/path/to/backups
#   BACKUP_SECOND_DISK_DIR=/mnt/second-disk/backups
#   BACKUP_AGE_RECIPIENT=age1xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
#   BACKUP_RETENTION_DAYS=56
#   BACKUP_USE_TAILSCALE=true
#   BACKUP_REMOTE_HOST=user@remote-device
#   BACKUP_REMOTE_PATH=/backups/glavanet
#   BACKUP_USE_RCLONE=true
#   BACKUP_RCLONE_REMOTE=b2backup
#   BACKUP_RCLONE_PATH=glavanet-crm-backups

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/../.env}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
else
    echo "ERROR: .env not found at $ENV_FILE (set ENV_FILE to override)" >&2
    exit 1
fi

# ---------- CONFIG (sourced from .env, with fallback defaults) ----------
DB_PATH="${CRM_DATA_DIR:?CRM_DATA_DIR must be set in .env}/glavanet.db"
LOCAL_BACKUP_DIR="${BACKUP_LOCAL_DIR:?BACKUP_LOCAL_DIR must be set in .env}"
SECOND_DISK_DIR="${BACKUP_SECOND_DISK_DIR:-}"          # Copy 2: different physical media
AGE_RECIPIENT="${BACKUP_AGE_RECIPIENT:?BACKUP_AGE_RECIPIENT must be set in .env}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-56}"          # keep ~8 weekly backups

# Offsite method toggles
USE_TAILSCALE_REMOTE="${BACKUP_USE_TAILSCALE:-false}"
USE_RCLONE_CLOUD="${BACKUP_USE_RCLONE:-false}"

# --- Tailscale remote device settings ---
REMOTE_HOST="${BACKUP_REMOTE_HOST:-}"
REMOTE_PATH="${BACKUP_REMOTE_PATH:-}"

# --- rclone cloud settings ---
RCLONE_REMOTE="${BACKUP_RCLONE_REMOTE:-}"
RCLONE_PATH="${BACKUP_RCLONE_PATH:-glavanet-crm-backups}"

DATE=$(date +%Y%m%d)
STAMP="glavanet_$DATE"
# -----------------------------

# ---------- Config validation (fail fast, before touching the DB) ----------
CONFIG_ERRORS=0

if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    if [ -z "$REMOTE_HOST" ]; then
        echo "ERROR: BACKUP_USE_TAILSCALE=true but BACKUP_REMOTE_HOST is empty." >&2
        CONFIG_ERRORS=1
    fi
    if [ -z "$REMOTE_PATH" ]; then
        echo "ERROR: BACKUP_USE_TAILSCALE=true but BACKUP_REMOTE_PATH is empty." >&2
        CONFIG_ERRORS=1
    fi
fi

if [ "$USE_RCLONE_CLOUD" = true ]; then
    if [ -z "$RCLONE_REMOTE" ]; then
        echo "ERROR: BACKUP_USE_RCLONE=true but BACKUP_RCLONE_REMOTE is empty." >&2
        CONFIG_ERRORS=1
    fi
fi

if [ "$USE_TAILSCALE_REMOTE" != true ] && [ "$USE_RCLONE_CLOUD" != true ]; then
    echo "WARNING: no offsite method enabled (BACKUP_USE_TAILSCALE and BACKUP_USE_RCLONE are both false)." >&2
    echo "         This backup will NOT satisfy the 3-2-1 rule's offsite requirement." >&2
fi

if [ "$CONFIG_ERRORS" -ne 0 ]; then
    echo "ERROR: fix the .env issues above before running backup.sh." >&2
    exit 1
fi
# -----------------------------

# ---------- Preflight: required binaries (fail fast, before touching the DB) ----------
MISSING_BINS=0

for bin in sqlite3 age gzip; do
    if ! command -v "$bin" >/dev/null 2>&1; then
        echo "ERROR: required binary '$bin' not found in PATH. See README > Backup script dependencies." >&2
        MISSING_BINS=1
    fi
done

if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    for bin in tailscale rsync; do
        if ! command -v "$bin" >/dev/null 2>&1; then
            echo "ERROR: BACKUP_USE_TAILSCALE=true but '$bin' not found in PATH." >&2
            MISSING_BINS=1
        fi
    done
fi

if [ "$USE_RCLONE_CLOUD" = true ]; then
    if ! command -v rclone >/dev/null 2>&1; then
        echo "ERROR: BACKUP_USE_RCLONE=true but 'rclone' not found in PATH." >&2
        MISSING_BINS=1
    fi
fi

if [ "$MISSING_BINS" -ne 0 ]; then
    echo "ERROR: install the missing binaries above before running backup.sh." >&2
    exit 1
fi
# -----------------------------

mkdir -p "$LOCAL_BACKUP_DIR"

echo "[$(date)] Starting backup: $STAMP"

# 1. Consistent SQLite snapshot (safe even if the DB is actively being written to)
sqlite3 "$DB_PATH" ".backup '$LOCAL_BACKUP_DIR/$STAMP.db'"

# 2. Integrity check before trusting this backup at all
INTEGRITY=$(sqlite3 "$LOCAL_BACKUP_DIR/$STAMP.db" "PRAGMA integrity_check;")
if [ "$INTEGRITY" != "ok" ]; then
    echo "[$(date)] ERROR: integrity check failed: $INTEGRITY" >&2
    exit 1
fi

# 3. Compress
gzip "$LOCAL_BACKUP_DIR/$STAMP.db"

# 4. Encrypt with age (asymmetric - only the private key holder can decrypt)
age -r "$AGE_RECIPIENT" -o "$LOCAL_BACKUP_DIR/$STAMP.db.gz.age" "$LOCAL_BACKUP_DIR/$STAMP.db.gz"
rm "$LOCAL_BACKUP_DIR/$STAMP.db.gz"

ENCRYPTED_FILE="$LOCAL_BACKUP_DIR/$STAMP.db.gz.age"
echo "[$(date)] Encrypted backup ready: $ENCRYPTED_FILE"

# ---------- COPY 2: local, second disk/media ----------
if [ -n "$SECOND_DISK_DIR" ] && [ -d "$SECOND_DISK_DIR" ]; then
    cp "$ENCRYPTED_FILE" "$SECOND_DISK_DIR/"
    echo "[$(date)] Copy 2 (local, second disk) done."
else
    echo "[$(date)] WARNING: second disk path not found, skipping Copy 2." >&2
fi

# ---------- COPY 3a: offsite via Tailscale to a device you own ----------
if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    if command -v tailscale >/dev/null 2>&1; then
        if rsync -avz -e ssh "$ENCRYPTED_FILE" "$REMOTE_HOST:$REMOTE_PATH/"; then
            echo "[$(date)] Copy 3a (Tailscale remote device) done."
        else
            echo "[$(date)] WARNING: Tailscale remote sync failed." >&2
        fi
    else
        echo "[$(date)] WARNING: tailscale not found, skipping remote-device offsite." >&2
    fi
fi

# ---------- COPY 3b: offsite via rclone to encrypted cloud (e.g. Backblaze B2 free tier) ----------
if [ "$USE_RCLONE_CLOUD" = true ]; then
    if command -v rclone >/dev/null 2>&1; then
        if rclone copy "$ENCRYPTED_FILE" "$RCLONE_REMOTE:$RCLONE_PATH/" --quiet; then
            echo "[$(date)] Copy 3b (rclone cloud) done."
        else
            echo "[$(date)] WARNING: rclone upload failed." >&2
        fi
    else
        echo "[$(date)] WARNING: rclone not found, skipping cloud offsite." >&2
    fi
fi

# ---------- Retention: prune old local backups ----------
find "$LOCAL_BACKUP_DIR" -name "glavanet_*.db.gz.age" -mtime "+$RETENTION_DAYS" -delete
if [ -n "$SECOND_DISK_DIR" ] && [ -d "$SECOND_DISK_DIR" ]; then
    find "$SECOND_DISK_DIR" -name "glavanet_*.db.gz.age" -mtime "+$RETENTION_DAYS" -delete
fi

echo "[$(date)] Backup complete: $STAMP"
