#!/bin/bash
#
# Weekly Encrypted Database Backup (3-2-1 rule)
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
# All values below are read from .env. Nothing sensitive or project-specific
# is hardcoded here, so this script is safe to commit as-is.
#
# Add to .env:
#   PROJECT_NAME=myapp                       # used to name/tag backup files - defaults to "backup" if unset
#   CRM_DATA_DIR=/path/to/data
#   BACKUP_LOCAL_DIR=/path/to/backups
#   BACKUP_SECOND_DISK_DIR=/mnt/second-disk/backups
#   BACKUP_AGE_RECIPIENT=age1xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
#   BACKUP_RETENTION_DAYS=56
#   BACKUP_USE_TAILSCALE=true
#   BACKUP_REMOTE_HOST=user@remote-device
#   BACKUP_REMOTE_PATH=/backups/myapp
#   BACKUP_USE_RCLONE=true
#   BACKUP_RCLONE_REMOTE=b2backup
#   BACKUP_RCLONE_PATH=myapp-backups
#   BACKUP_DB_PATH=/optional/explicit/path/to/db  (skips auto-detection if set)
#   BACKUP_LOG_MAX_BYTES=5242880              # rotate backup.log past this size, default 5MB
#   BACKUP_LOG_KEEP=8                         # how many rotated (gzipped) logs to keep
#
# Log rotation is handled by this script itself (see bottom) - no logrotate,
# cron, or systemd config needed for it. Only relevant if you're redirecting
# output into backup.log yourself, e.g. via install-backup-cron.sh.
#
# Each backup also produces a <stamp>.db.sha256 sidecar file next to the
# encrypted backup, at every destination it's copied to. restore.sh uses
# this to verify the restored database is byte-for-byte identical to what
# was backed up here, not just structurally valid SQLite.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/../.env}"

# ---------- Colors (auto-disabled if not a terminal, e.g. redirected to backup.log via cron) ----------
if [ -t 1 ]; then
    C_RED=$'\033[0;31m'; C_GREEN=$'\033[0;32m'; C_YELLOW=$'\033[0;33m'
    C_BLUE=$'\033[0;34m'; C_BOLD=$'\033[1m'; C_RESET=$'\033[0m'
else
    C_RED=""; C_GREEN=""; C_YELLOW=""; C_BLUE=""; C_BOLD=""; C_RESET=""
fi
info()    { echo "${C_BLUE}[$(date)]${C_RESET} $1"; }
success() { echo "${C_GREEN}[$(date)] OK:${C_RESET} $1"; }
warn()    { echo "${C_YELLOW}[$(date)] WARNING:${C_RESET} $1" >&2; }
error()   { echo "${C_RED}[$(date)] ERROR:${C_RESET} $1" >&2; }

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
else
    error ".env not found at $ENV_FILE (set ENV_FILE to override)"
    exit 1
fi

# ---------- CONFIG (sourced from .env, with fallback defaults) ----------
PROJECT_NAME="${PROJECT_NAME:-backup}"                 # used for backup filenames/tags - set in .env to customize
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
RCLONE_PATH="${BACKUP_RCLONE_PATH:-${PROJECT_NAME}-backups}"

DATE=$(date +%Y%m%d)
STAMP="${PROJECT_NAME}_$DATE"

# Log self-rotation (no logrotate/cron/systemd config needed - see bottom of script)
LOG_FILE="$SCRIPT_DIR/../backup.log"
LOG_MAX_BYTES="${BACKUP_LOG_MAX_BYTES:-5242880}"       # 5 MB default
LOG_KEEP="${BACKUP_LOG_KEEP:-8}"                       # how many rotated logs to keep
# -----------------------------

# ---------- Resolve the database file ----------
# Explicit override wins if set; otherwise auto-detect the single .db file in
# DATA_DIR, since the app doesn't force a fixed filename.
# DATA_DIR is the generic name; CRM_DATA_DIR is kept as a fallback for
# existing installs that predate this rename.
DATA_DIR="${DATA_DIR:-${CRM_DATA_DIR:-}}"

if [ -n "${BACKUP_DB_PATH:-}" ]; then
    DB_PATH="$BACKUP_DB_PATH"
    if [ ! -f "$DB_PATH" ]; then
        error "BACKUP_DB_PATH is set to '$DB_PATH' but that file doesn't exist."
        exit 1
    fi
else
    : "${DATA_DIR:?DATA_DIR (or legacy CRM_DATA_DIR) must be set in .env, or set BACKUP_DB_PATH directly}"
    if [ ! -d "$DATA_DIR" ]; then
        error "DATA_DIR '$DATA_DIR' does not exist."
        exit 1
    fi
    DB_MATCHES=$(find "$DATA_DIR" -maxdepth 1 -name "*.db" -type f 2>/dev/null)
    DB_MATCH_COUNT=$(echo "$DB_MATCHES" | grep -c . || true)

    if [ "$DB_MATCH_COUNT" -eq 0 ]; then
        error "no .db file found in $DATA_DIR. Set BACKUP_DB_PATH in .env to point at it explicitly."
        exit 1
    elif [ "$DB_MATCH_COUNT" -gt 1 ]; then
        error "multiple .db files found in $DATA_DIR - can't auto-detect which one to back up:"
        echo "$DB_MATCHES" | sed 's/^/  /' >&2
        echo "Set BACKUP_DB_PATH in .env to the correct file." >&2
        exit 1
    fi
    DB_PATH="$DB_MATCHES"
fi
# -----------------------------

# ---------- Config validation (fail fast, before touching the DB) ----------
CONFIG_ERRORS=0

if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    if [ -z "$REMOTE_HOST" ]; then
        error "BACKUP_USE_TAILSCALE=true but BACKUP_REMOTE_HOST is empty."
        CONFIG_ERRORS=1
    fi
    if [ -z "$REMOTE_PATH" ]; then
        error "BACKUP_USE_TAILSCALE=true but BACKUP_REMOTE_PATH is empty."
        CONFIG_ERRORS=1
    fi
fi

if [ "$USE_RCLONE_CLOUD" = true ]; then
    if [ -z "$RCLONE_REMOTE" ]; then
        error "BACKUP_USE_RCLONE=true but BACKUP_RCLONE_REMOTE is empty."
        CONFIG_ERRORS=1
    fi
fi

if [ "$USE_TAILSCALE_REMOTE" != true ] && [ "$USE_RCLONE_CLOUD" != true ]; then
    warn "no offsite method enabled (BACKUP_USE_TAILSCALE and BACKUP_USE_RCLONE are both false)."
    warn "This backup will NOT satisfy the 3-2-1 rule's offsite requirement."
fi

if [ "$CONFIG_ERRORS" -ne 0 ]; then
    error "fix the .env issues above before running backup.sh."
    exit 1
fi
# -----------------------------

# ---------- Preflight: required binaries (fail fast, before touching the DB) ----------
MISSING_BINS=0

for bin in sqlite3 age gzip; do
    if ! command -v "$bin" >/dev/null 2>&1; then
        error "required binary '$bin' not found in PATH. See README > Backup script dependencies."
        MISSING_BINS=1
    fi
done

if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    for bin in tailscale rsync; do
        if ! command -v "$bin" >/dev/null 2>&1; then
            error "BACKUP_USE_TAILSCALE=true but '$bin' not found in PATH."
            MISSING_BINS=1
        fi
    done
fi

if [ "$USE_RCLONE_CLOUD" = true ]; then
    if ! command -v rclone >/dev/null 2>&1; then
        error "BACKUP_USE_RCLONE=true but 'rclone' not found in PATH."
        MISSING_BINS=1
    fi
fi

if [ "$MISSING_BINS" -ne 0 ]; then
    error "install the missing binaries above before running backup.sh."
    exit 1
fi
# -----------------------------

mkdir -p "$LOCAL_BACKUP_DIR"

# ---------- Self-rotate backup.log (only relevant if something redirects into it, e.g. cron) ----------
# Runs on every invocation, before anything else, so a huge log never blocks
# a backup and rotation happens even if the run fails downstream. No root,
# no /etc/logrotate.d, no separate script - just this script managing its
# own log file.
#
# Uses copy-then-truncate rather than mv/rename: if the caller redirected
# into this file with shell `>>` (e.g. cron's "backup.sh >> backup.log"),
# that redirection already holds an open file descriptor pointing at the
# file's current inode. Renaming the file out from under that descriptor
# would leave the caller writing into the old, now-unlinked file forever -
# nothing would ever land in a fresh backup.log again. Truncating in place
# keeps the same inode, so the open descriptor keeps working correctly.
if [ -f "$LOG_FILE" ]; then
    LOG_BYTES=$(wc -c < "$LOG_FILE" 2>/dev/null || echo 0)
    if [ "$LOG_BYTES" -ge "$LOG_MAX_BYTES" ]; then
        ROTATED="${LOG_FILE}.$(date +%Y%m%d-%H%M%S)"
        cp "$LOG_FILE" "$ROTATED"
        : > "$LOG_FILE"   # truncate in place - keeps the same inode
        gzip "$ROTATED" 2>/dev/null || true   # best-effort; keep going even if gzip is missing
        # Prune old rotated logs beyond LOG_KEEP, oldest first
        # shellcheck disable=SC2012
        ls -1t "${LOG_FILE}".*.gz 2>/dev/null | tail -n "+$((LOG_KEEP + 1))" | xargs -r rm -f
    fi
fi
# -----------------------------

info "Starting backup: $STAMP"
info "Source database: $DB_PATH"

# 1. Consistent SQLite snapshot (safe even if the DB is actively being written to)
sqlite3 "$DB_PATH" ".backup '$LOCAL_BACKUP_DIR/$STAMP.db'"

# 2. Integrity check before trusting this backup at all
INTEGRITY=$(sqlite3 "$LOCAL_BACKUP_DIR/$STAMP.db" "PRAGMA integrity_check;")
if [ "$INTEGRITY" != "ok" ]; then
    error "integrity check failed: $INTEGRITY"
    exit 1
fi

# 2b. Hash the plaintext snapshot before it's touched by compression/encryption.
# gzip and age are both lossless/reversible, so this hash should match the
# hash of the file restore.sh produces after decrypt+decompress, exactly,
# every time. restore.sh compares against this sidecar to prove the restored
# database is byte-for-byte identical to what was backed up here - a
# stronger guarantee than PRAGMA integrity_check alone, which only proves
# the restored file isn't corrupt, not that it matches the original.
sha256sum "$LOCAL_BACKUP_DIR/$STAMP.db" | awk '{print $1}' > "$LOCAL_BACKUP_DIR/$STAMP.db.sha256"

# 3. Compress
gzip "$LOCAL_BACKUP_DIR/$STAMP.db"

# 4. Encrypt with age (asymmetric - only the private key holder can decrypt)
age -r "$AGE_RECIPIENT" -o "$LOCAL_BACKUP_DIR/$STAMP.db.gz.age" "$LOCAL_BACKUP_DIR/$STAMP.db.gz"
rm "$LOCAL_BACKUP_DIR/$STAMP.db.gz"

ENCRYPTED_FILE="$LOCAL_BACKUP_DIR/$STAMP.db.gz.age"
HASH_FILE="$LOCAL_BACKUP_DIR/$STAMP.db.sha256"
success "Encrypted backup ready: $ENCRYPTED_FILE"
success "Hash sidecar ready: $HASH_FILE ($(cat "$HASH_FILE"))"

# ---------- COPY 2: local, second disk/media ----------
if [ -n "$SECOND_DISK_DIR" ] && [ -d "$SECOND_DISK_DIR" ]; then
    cp "$ENCRYPTED_FILE" "$SECOND_DISK_DIR/"
    cp "$HASH_FILE" "$SECOND_DISK_DIR/"
    success "Copy 2 (local, second disk) done."
else
    warn "second disk path not found, skipping Copy 2."
fi

# ---------- COPY 3a: offsite via Tailscale to a device you own ----------
if [ "$USE_TAILSCALE_REMOTE" = true ]; then
    if command -v tailscale >/dev/null 2>&1; then
        if rsync -avz -e ssh "$ENCRYPTED_FILE" "$HASH_FILE" "$REMOTE_HOST:$REMOTE_PATH/"; then
            success "Copy 3a (Tailscale remote device) done."
        else
            warn "Tailscale remote sync failed."
        fi
    else
        warn "tailscale not found, skipping remote-device offsite."
    fi
fi

# ---------- COPY 3b: offsite via rclone to encrypted cloud (e.g. Backblaze B2 free tier) ----------
if [ "$USE_RCLONE_CLOUD" = true ]; then
    if command -v rclone >/dev/null 2>&1; then
        if rclone copy "$ENCRYPTED_FILE" "$RCLONE_REMOTE:$RCLONE_PATH/" --quiet \
            && rclone copy "$HASH_FILE" "$RCLONE_REMOTE:$RCLONE_PATH/" --quiet; then
            success "Copy 3b (rclone cloud) done."
        else
            warn "rclone upload failed."
        fi
    else
        warn "rclone not found, skipping cloud offsite."
    fi
fi

# ---------- Retention: prune old local backups ----------
find "$LOCAL_BACKUP_DIR" -name "${PROJECT_NAME}_*.db.gz.age" -mtime "+$RETENTION_DAYS" -delete
find "$LOCAL_BACKUP_DIR" -name "${PROJECT_NAME}_*.db.sha256" -mtime "+$RETENTION_DAYS" -delete
if [ -n "$SECOND_DISK_DIR" ] && [ -d "$SECOND_DISK_DIR" ]; then
    find "$SECOND_DISK_DIR" -name "${PROJECT_NAME}_*.db.gz.age" -mtime "+$RETENTION_DAYS" -delete
    find "$SECOND_DISK_DIR" -name "${PROJECT_NAME}_*.db.sha256" -mtime "+$RETENTION_DAYS" -delete
fi

success "Backup complete: $STAMP"
