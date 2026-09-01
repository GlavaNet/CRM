#!/bin/bash
#
# GlavaNet CRM - Restore from encrypted backup
#
# Usage: ./restore.sh /path/to/glavanet_YYYYMMDD.db.gz.age [output_path]
#
# Requires: age, gunzip, sqlite3

set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <encrypted_backup_file> [output_path]"
    exit 1
fi

ENCRYPTED_FILE="$1"
OUTPUT_PATH="${2:-./restored_glavanet.db}"

# AGE_KEY_PATH is intentionally NOT read from .env - the private key should
# never live in the repo's env file. Pass it explicitly or rely on the default.
AGE_KEY="${AGE_KEY_PATH:-$HOME/.age/backup-key.txt}"

if [ ! -f "$AGE_KEY" ]; then
    echo "ERROR: age private key not found at $AGE_KEY" >&2
    echo "Set AGE_KEY_PATH env var if it's stored elsewhere." >&2
    exit 1
fi

TMP_GZ=$(mktemp)
trap 'rm -f "$TMP_GZ"' EXIT

echo "Decrypting $ENCRYPTED_FILE ..."
age -d -i "$AGE_KEY" -o "$TMP_GZ" "$ENCRYPTED_FILE"

echo "Decompressing ..."
gunzip -c "$TMP_GZ" > "$OUTPUT_PATH"

echo "Verifying integrity ..."
INTEGRITY=$(sqlite3 "$OUTPUT_PATH" "PRAGMA integrity_check;")
if [ "$INTEGRITY" != "ok" ]; then
    echo "WARNING: integrity check returned: $INTEGRITY" >&2
    exit 1
fi

echo "Restored successfully to: $OUTPUT_PATH"
echo "Integrity check: ok"
