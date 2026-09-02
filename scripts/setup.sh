#!/bin/bash
#
# Project setup script
#
# - Installs the system binaries scripts/backup.sh & friends need
#   (sqlite3, age, gzip, plus optional rclone/tailscale/rsync/logrotate)
# - Creates a Python virtual environment at <repo-root>/.venv
# - Installs Python dependencies from requirements.txt into it
#
# Colorized terminal output + a full timestamped log written to
# setup.log in the repo root. Safe to re-run.
#
# Works from either location:
#   ./setup.sh                            # run directly from the repo root
#   ./scripts/setup.sh                    # or from inside scripts/
#
# Usage:
#   ./setup.sh                            # install everything, prompt before sudo actions
#   ./setup.sh --yes                      # don't prompt, assume yes to all installs
#   ./setup.sh --skip-system              # only do the venv + pip steps
#   ./setup.sh --skip-python              # only do the system-binary steps

set -uo pipefail   # deliberately no -e: we want to run every step and report all failures

# ---------- Paths ----------
# Repo root is wherever this script actually lives, UNLESS it's inside a
# directory literally named "scripts" (the scripts/setup.sh layout), in
# which case the parent directory is the repo root. This lets the same
# script work whether it's invoked as ./setup.sh from the repo root or as
# ./scripts/setup.sh from inside the scripts/ subdirectory - assuming a
# fixed one-level-up path broke the former case.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "$(basename "$SCRIPT_DIR")" = "scripts" ]; then
    REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
else
    REPO_ROOT="$SCRIPT_DIR"
fi
VENV_DIR="$REPO_ROOT/.venv"
REQUIREMENTS_FILE="$REPO_ROOT/requirements.txt"
LOG_FILE="$REPO_ROOT/setup.log"

# ---------- Colors (auto-disabled if not a terminal) ----------
if [ -t 1 ]; then
    C_RED=$'\033[0;31m'; C_GREEN=$'\033[0;32m'; C_YELLOW=$'\033[0;33m'
    C_BLUE=$'\033[0;34m'; C_BOLD=$'\033[1m'; C_RESET=$'\033[0m'
else
    C_RED=""; C_GREEN=""; C_YELLOW=""; C_BLUE=""; C_BOLD=""; C_RESET=""
fi

# ---------- Args ----------
ASSUME_YES=false
SKIP_SYSTEM=false
SKIP_PYTHON=false
while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y)      ASSUME_YES=true; shift ;;
        --skip-system) SKIP_SYSTEM=true; shift ;;
        --skip-python) SKIP_PYTHON=true; shift ;;
        *)
            echo "Unknown argument: $1" >&2
            echo "Usage: $0 [--yes] [--skip-system] [--skip-python]" >&2
            exit 1
            ;;
    esac
done

# ---------- Logging ----------
# Everything printed also gets a plain (non-colored), timestamped copy in
# setup.log. Start it fresh each run so it reflects the latest attempt.
: > "$LOG_FILE"

log_line() {
    # $1 = level, $2 = message (plain, no color codes)
    printf '[%s] %-5s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" "$2" >> "$LOG_FILE"
}

info()    { echo "${C_BLUE}[INFO]${C_RESET} $1";                  log_line "INFO"  "$1"; }
success() { echo "${C_GREEN}[ OK ]${C_RESET} $1";                 log_line "OK"    "$1"; }
warn()    { echo "${C_YELLOW}[WARN]${C_RESET} $1" >&2;            log_line "WARN"  "$1"; }
error()   { echo "${C_RED}[FAIL]${C_RESET} $1" >&2;               log_line "FAIL"  "$1"; }
header()  { echo ""; echo "${C_BOLD}== $1 ==${C_RESET}"; log_line "----" "== $1 =="; }

ERRORS=0

confirm() {
    # $1 = prompt. Returns 0 (yes) or 1 (no). Always yes if --yes was passed
    # or stdin isn't a terminal (e.g. running non-interactively/CI).
    if [ "$ASSUME_YES" = true ] || [ ! -t 0 ]; then
        return 0
    fi
    read -r -p "$1 [y/N] " reply
    case "$reply" in
        [yY][eE][sS]|[yY]) return 0 ;;
        *) return 1 ;;
    esac
}

header "Project setup starting"
info "Repo root: $REPO_ROOT"
info "Log file:  $LOG_FILE"

# =========================================================================
# PART 1: system binaries for the backup scripts
# =========================================================================
if [ "$SKIP_SYSTEM" = true ]; then
    header "Skipping system dependency installation (--skip-system)"
else
    header "System dependencies (for scripts/backup.sh and friends)"

    # Required by backup.sh / restore.sh always. Others are optional,
    # needed only if you enable that particular offsite method / feature.
    # (logrotate is not needed - backup.sh self-rotates its own log file.)
    REQUIRED_BINS="sqlite3 age gzip"
    OPTIONAL_BINS="rclone tailscale rsync"

    # ---- Detect package manager ----
    PKG_MANAGER=""
    if command -v apt-get >/dev/null 2>&1; then
        PKG_MANAGER="apt"
    elif command -v dnf >/dev/null 2>&1; then
        PKG_MANAGER="dnf"
    elif command -v yum >/dev/null 2>&1; then
        PKG_MANAGER="yum"
    elif command -v brew >/dev/null 2>&1; then
        PKG_MANAGER="brew"
    elif command -v pacman >/dev/null 2>&1; then
        PKG_MANAGER="pacman"
    fi

    if [ -z "$PKG_MANAGER" ]; then
        warn "No supported package manager found (looked for apt-get, dnf, yum, brew, pacman)."
        warn "Install these manually: $REQUIRED_BINS (required), $OPTIONAL_BINS (optional)."
        ERRORS=$((ERRORS + 1))
    else
        info "Detected package manager: $PKG_MANAGER"

        # Map generic binary name -> package name per manager, where they differ.
        pkg_name_for() {
            local bin="$1"
            case "$PKG_MANAGER:$bin" in
                apt:age)      echo "age" ;;
                dnf:age|yum:age) echo "age" ;;
                pacman:age)   echo "age" ;;
                brew:age)     echo "age" ;;
                *)            echo "$bin" ;;
            esac
        }

        # If we're already root, or sudo isn't installed, run package manager
        # commands directly instead of prefixing with sudo (which would
        # otherwise fail outright in minimal containers with no sudo binary).
        SUDO=""
        if [ "$(id -u)" -ne 0 ]; then
            if command -v sudo >/dev/null 2>&1; then
                SUDO="sudo"
            else
                warn "Not running as root and 'sudo' is not installed - package installs will likely fail."
            fi
        fi

        install_pkg() {
            local pkg="$1"
            case "$PKG_MANAGER" in
                apt)    $SUDO apt-get install -y "$pkg" ;;
                dnf)    $SUDO dnf install -y "$pkg" ;;
                yum)    $SUDO yum install -y "$pkg" ;;
                brew)   brew install "$pkg" ;;
                pacman) $SUDO pacman -S --noconfirm "$pkg" ;;
            esac
        }

        NEED_UPDATE_APT=false
        MISSING_REQUIRED=""
        MISSING_OPTIONAL=""

        for bin in $REQUIRED_BINS; do
            command -v "$bin" >/dev/null 2>&1 || MISSING_REQUIRED="$MISSING_REQUIRED $bin"
        done
        for bin in $OPTIONAL_BINS; do
            command -v "$bin" >/dev/null 2>&1 || MISSING_OPTIONAL="$MISSING_OPTIONAL $bin"
        done

        for bin in $REQUIRED_BINS; do
            if command -v "$bin" >/dev/null 2>&1; then
                success "$bin already installed ($(command -v "$bin"))"
                continue
            fi
            pkg=$(pkg_name_for "$bin")
            if confirm "Install required dependency '$pkg' via $PKG_MANAGER?"; then
                info "Installing $pkg ..."
                if [ "$PKG_MANAGER" = "apt" ] && [ "$NEED_UPDATE_APT" = false ]; then
                    $SUDO apt-get update -y >> "$LOG_FILE" 2>&1
                    NEED_UPDATE_APT=true
                fi
                if install_pkg "$pkg" >> "$LOG_FILE" 2>&1; then
                    success "$bin installed"
                else
                    error "Failed to install $bin - see $LOG_FILE for details"
                    ERRORS=$((ERRORS + 1))
                fi
            else
                warn "Skipped $bin (required by backup.sh - it will fail without this)"
                ERRORS=$((ERRORS + 1))
            fi
        done

        for bin in $OPTIONAL_BINS; do
            if command -v "$bin" >/dev/null 2>&1; then
                success "$bin already installed ($(command -v "$bin"))"
                continue
            fi
            if [ "$bin" = "tailscale" ]; then
                info "tailscale isn't installed. It's not available via $PKG_MANAGER on most systems -"
                info "  install it from https://tailscale.com/download if you plan to use BACKUP_USE_TAILSCALE."
                continue
            fi
            pkg=$(pkg_name_for "$bin")
            if confirm "Install optional dependency '$pkg' via $PKG_MANAGER? (only needed if you enable it in .env)"; then
                info "Installing $pkg ..."
                if [ "$PKG_MANAGER" = "apt" ] && [ "$NEED_UPDATE_APT" = false ]; then
                    $SUDO apt-get update -y >> "$LOG_FILE" 2>&1
                    NEED_UPDATE_APT=true
                fi
                if install_pkg "$pkg" >> "$LOG_FILE" 2>&1; then
                    success "$bin installed"
                else
                    warn "Failed to install $bin (optional) - see $LOG_FILE for details"
                fi
            else
                info "Skipped optional dependency: $bin"
            fi
        done
    fi
fi

# =========================================================================
# PART 2: Python virtual environment + pip requirements
# =========================================================================
if [ "$SKIP_PYTHON" = true ]; then
    header "Skipping Python environment setup (--skip-python)"
else
    header "Python virtual environment"

    PYTHON_BIN=""
    for candidate in python3.12 python3.11 python3.10 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    done

    if [ -z "$PYTHON_BIN" ]; then
        error "No python3 interpreter found in PATH. Install Python 3.10+ and re-run."
        ERRORS=$((ERRORS + 1))
    else
        PY_VERSION=$("$PYTHON_BIN" --version 2>&1)
        info "Using $PYTHON_BIN ($PY_VERSION)"

        if [ -d "$VENV_DIR" ]; then
            success ".venv already exists at $VENV_DIR (leaving it in place)"
        else
            info "Creating virtual environment at $VENV_DIR ..."
            if "$PYTHON_BIN" -m venv "$VENV_DIR" >> "$LOG_FILE" 2>&1; then
                success ".venv created"
            else
                error "Failed to create .venv - see $LOG_FILE for details"
                ERRORS=$((ERRORS + 1))
            fi
        fi

        if [ -x "$VENV_DIR/bin/python" ]; then
            VENV_PY="$VENV_DIR/bin/python"
        elif [ -x "$VENV_DIR/Scripts/python.exe" ]; then
            VENV_PY="$VENV_DIR/Scripts/python.exe"   # Windows/Git Bash
        else
            VENV_PY=""
        fi

        if [ -z "$VENV_PY" ]; then
            error ".venv exists but no python executable found inside it - venv may be corrupt."
            error "Try: rm -rf $VENV_DIR && re-run this script."
            ERRORS=$((ERRORS + 1))
        else
            info "Upgrading pip ..."
            if "$VENV_PY" -m pip install --upgrade pip >> "$LOG_FILE" 2>&1; then
                success "pip upgraded"
            else
                warn "Failed to upgrade pip (continuing anyway) - see $LOG_FILE"
            fi

            if [ ! -f "$REQUIREMENTS_FILE" ]; then
                warn "No requirements.txt found at $REQUIREMENTS_FILE - skipping pip install."
            else
                info "Installing Python packages from requirements.txt ..."
                if "$VENV_PY" -m pip install -r "$REQUIREMENTS_FILE" >> "$LOG_FILE" 2>&1; then
                    success "Python dependencies installed"
                else
                    error "pip install failed - see $LOG_FILE for details"
                    ERRORS=$((ERRORS + 1))
                fi
            fi

            echo ""
            info "To activate the virtual environment:"
            info "  source $VENV_DIR/bin/activate"
        fi
    fi
fi

# =========================================================================
# PART 3: backup scheduler (cron or systemd) - detect, prompt if missing
# =========================================================================
header "Backup scheduler"

SCRIPTS_DIR="$REPO_ROOT/scripts"
CRON_INSTALLER="$SCRIPTS_DIR/install-backup-cron.sh"
SYSTEMD_INSTALLER="$SCRIPTS_DIR/install-backup-systemd.sh"

# PROJECT_NAME determines the cron marker / systemd unit name that the
# installer scripts use (see their own headers), so read it the same way
# they do: from .env if present, defaulting to "backup" otherwise. This has
# to match exactly or detection will miss an install that's actually there.
ENV_FILE_FOR_SCHEDULER="$REPO_ROOT/.env"
SCHED_PROJECT_NAME="backup"
if [ -f "$ENV_FILE_FOR_SCHEDULER" ]; then
    ENV_PROJECT_NAME=$(grep -E '^PROJECT_NAME=' "$ENV_FILE_FOR_SCHEDULER" 2>/dev/null | tail -1 | cut -d= -f2- || true)
    [ -n "$ENV_PROJECT_NAME" ] && SCHED_PROJECT_NAME="$ENV_PROJECT_NAME"
fi
CRON_MARKER="# ${SCHED_PROJECT_NAME}-backup"
SYSTEMD_UNIT="${SCHED_PROJECT_NAME}-backup"

CRON_FOUND=false
if command -v crontab >/dev/null 2>&1 && crontab -l 2>/dev/null | grep -qF "$CRON_MARKER"; then
    CRON_FOUND=true
fi

SYSTEMD_FOUND=false
if command -v systemctl >/dev/null 2>&1 && [ -f "/etc/systemd/system/${SYSTEMD_UNIT}.timer" ]; then
    SYSTEMD_FOUND=true
fi

if [ "$CRON_FOUND" = true ] && [ "$SYSTEMD_FOUND" = true ]; then
    warn "Both a cron entry and a systemd timer are installed for '${SYSTEMD_UNIT}' -"
    warn "  backups will run twice. Consider removing one (see BACKUP.md)."
elif [ "$CRON_FOUND" = true ]; then
    success "Cron entry already installed for backups ('$CRON_MARKER' in crontab)."
elif [ "$SYSTEMD_FOUND" = true ]; then
    success "Systemd timer already installed for backups (${SYSTEMD_UNIT}.timer)."
else
    info "No backup scheduler (cron or systemd) is currently installed."

    if [ ! -x "$CRON_INSTALLER" ] && [ ! -x "$SYSTEMD_INSTALLER" ]; then
        warn "Neither install-backup-cron.sh nor install-backup-systemd.sh found in"
        warn "  $SCRIPTS_DIR - skipping scheduler setup. See BACKUP.md to set one up manually."
    elif [ "$ASSUME_YES" = true ] || [ ! -t 0 ]; then
        # Non-interactive: don't guess which the person wants, just say so.
        info "Running non-interactively (--yes or no tty) - skipping scheduler prompt."
        info "  Run '$CRON_INSTALLER' or '$SYSTEMD_INSTALLER' manually when ready,"
        info "  or re-run this script interactively to be prompted."
    else
        echo ""
        echo "How would you like weekly backups scheduled?"
        echo "  1) cron     - simpler, no root required"
        echo "  2) systemd  - requires root, gives journalctl logging + auto catch-up"
        echo "  3) skip     - don't set one up now"
        SCHED_CHOICE=""
        while true; do
            read -r -p "Choice [1/2/3]: " SCHED_CHOICE
            case "$SCHED_CHOICE" in
                1|cron)
                    if [ ! -x "$CRON_INSTALLER" ]; then
                        error "$CRON_INSTALLER not found or not executable."
                        ERRORS=$((ERRORS + 1))
                    else
                        info "Running install-backup-cron.sh ..."
                        if "$CRON_INSTALLER"; then
                            success "Cron backup schedule installed."
                        else
                            error "install-backup-cron.sh failed - see output above."
                            ERRORS=$((ERRORS + 1))
                        fi
                    fi
                    break
                    ;;
                2|systemd)
                    if [ ! -x "$SYSTEMD_INSTALLER" ]; then
                        error "$SYSTEMD_INSTALLER not found or not executable."
                        ERRORS=$((ERRORS + 1))
                    else
                        info "Running install-backup-systemd.sh (requires root - you may be prompted for sudo) ..."
                        if [ "$(id -u)" -eq 0 ]; then
                            RUN_SYSTEMD_INSTALLER=("$SYSTEMD_INSTALLER")
                        else
                            RUN_SYSTEMD_INSTALLER=(sudo "$SYSTEMD_INSTALLER")
                        fi
                        if "${RUN_SYSTEMD_INSTALLER[@]}"; then
                            success "Systemd backup timer installed."
                        else
                            error "install-backup-systemd.sh failed - see output above."
                            ERRORS=$((ERRORS + 1))
                        fi
                    fi
                    break
                    ;;
                3|skip|"")
                    info "Skipped - no backup scheduler installed. See BACKUP.md to set one up later."
                    break
                    ;;
                *)
                    echo "Please enter 1, 2, or 3."
                    ;;
            esac
        done
    fi
fi

# =========================================================================
# Summary
# =========================================================================
header "Summary"
if [ "$ERRORS" -eq 0 ]; then
    success "Setup completed with no errors."
    log_line "----" "Setup completed with no errors."
    echo ""
    echo "Full log: $LOG_FILE"
    exit 0
else
    error "Setup completed with $ERRORS issue(s) - review the messages above."
    log_line "----" "Setup completed with $ERRORS issue(s)."
    echo ""
    echo "Full log: $LOG_FILE"
    exit 1
fi
