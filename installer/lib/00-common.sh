#!/usr/bin/env bash
# Common helpers for the Proxmox Monitor installer.
# Sourced by install.sh and uninstall.sh. Bash 4+; no external deps for logic.

# --- Product constants -------------------------------------------------------
export PM_NAME="Proxmox Monitor"
export PM_VERSION="${PM_VERSION:-1.4.0}"
export PM_TAG="proxmox-monitor"
export PM_SETUP_CODE="${PM_SETUP_CODE:-}"

# Release bootstrap. A release pipeline fills these in. Until then `--source`
# (or PM_SRC_DIR) must point at an unpacked source tree.
export PM_RELEASE_URL="${PM_RELEASE_URL:-}"
export PM_RELEASE_SHA256="${PM_RELEASE_SHA256:-}"
# Raw URL of install.sh, used only for automatic cluster agent rollout.
export PM_INSTALL_RAW_URL="${PM_INSTALL_RAW_URL:-}"

# --- Dry-run / root simulation ----------------------------------------------
export DRY_RUN="${DRY_RUN:-0}"
export PM_ROOT="${PM_ROOT:-}"
if [[ -n "$PM_ROOT" ]]; then
    PM_ROOT="${PM_ROOT%/}"
fi

hpath() { printf '%s%s' "$PM_ROOT" "$1"; }

# Host paths (read-only defaults; may be overridden by install.conf).
OPT_DIR="$(hpath /opt/proxmox-monitor)"; export OPT_DIR
ETC_DIR="$(hpath /etc/proxmox-monitor)"; export ETC_DIR
VAR_DIR="$(hpath /var/lib/proxmox-monitor)"; export VAR_DIR
LOG_DIR="$(hpath /var/log/proxmox-monitor)"; export LOG_DIR
UNIT_DIR="$(hpath /etc/systemd/system)"; export UNIT_DIR
export INSTALL_CONF="$ETC_DIR/install.conf"
export AGENT_TOKEN="$ETC_DIR/agent.token"
# Web certificate pinned by the agent (fingerprint checked against --fp).
export WEB_CERT="$ETC_DIR/web-cert.pem"
export INSTALLED_LIST="$VAR_DIR/installed.list"
export INSTALL_LOG="$LOG_DIR/install.log"
# Firewall rules for the web CT (only written when the PVE firewall is on).
export FIREWALL_DIR="${PM_FIREWALL_DIR:-$(hpath /etc/pve/firewall)}"

# Canonical data paths used on a real host (never prefixed with PM_ROOT here;
# hpath() is applied only when touching the filesystem).
export REAL_OPT=/opt/proxmox-monitor
export REAL_ETC=/etc/proxmox-monitor
export REAL_VAR=/var/lib/proxmox-monitor
export REAL_LOG=/var/log/proxmox-monitor
export REAL_UNIT=/etc/systemd/system
export REAL_FIREWALL_DIR=/etc/pve/firewall
export REAL_AGENT_TOKEN=/etc/proxmox-monitor/agent.token
export REAL_WEB_CERT=/etc/proxmox-monitor/web-cert.pem

# --- Logging ----------------------------------------------------------------
log_init() {
    [[ "$DRY_RUN" == "1" ]] && return 0
    mkdir -p "$LOG_DIR" || return 0
    chmod 0755 "$LOG_DIR" 2>/dev/null || true
    touch "$INSTALL_LOG" 2>/dev/null || true
    chmod 0600 "$INSTALL_LOG" 2>/dev/null || true
    exec > >(tee -a "$INSTALL_LOG") 2>&1
}

log() {
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# --- Command execution -------------------------------------------------------
# run: execute a mutating command. In dry-run only print it.
# Any failure aborts the installation: silently continuing after a failed step
# was how the real install printed "installed" while writing nothing.
run() {
    printf '+ %s\n' "$*" >&2
    [[ "$DRY_RUN" == "1" ]] && return 0
    "$@"
    local rc=$?
    if (( rc != 0 )); then
        die "command failed (exit $rc): $* — see $INSTALL_LOG"
    fi
    return 0
}

# run_optional: an explicitly optional step. Failures are reported but do not
# abort the installation. Use only where the task says "ошибка не валит".
run_optional() {
    printf '+ %s\n' "$*" >&2
    [[ "$DRY_RUN" == "1" ]] && return 0
    "$@" || warn "optional step failed (continuing): $*"
    return 0
}

# probe: read-only detection. Skipped (returns 127) in dry-run.
probe() {
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] %s\n' "$*" >&2
        return 127
    fi
    "$@"
}

# run_shell_str: small fixed shell snippets (pipes). Callers must build the
# string from trusted constants and quoted variables only.
run_shell_str() {
    printf '+ bash -c %q\n' "$1" >&2
    [[ "$DRY_RUN" == "1" ]] && return 0
    bash -c "$1"
    local rc=$?
    if (( rc != 0 )); then
        die "shell step failed (exit $rc): $1 — see $INSTALL_LOG"
    fi
    return 0
}

# --- Guards ------------------------------------------------------------------
require_root() {
    if [[ -n "$PM_ROOT" || "$DRY_RUN" == "1" ]]; then
        return 0
    fi
    [[ "$(id -u)" == "0" ]] || die "install.sh must run as root on the Proxmox host"
}

require_pve_tools() {
    local tool
    for tool in pct pveam pvesm; do
        command -v "$tool" >/dev/null 2>&1 \
            || die "$tool not found: this does not look like a Proxmox VE host"
    done
}

have() { command -v "$1" >/dev/null 2>&1; }

# --- installed.list ----------------------------------------------------------
# Format: "<type> <value>" (space separated). Values are real absolute paths,
# unit names, a CT id or a key marker. Removing the file is the goal of
# uninstall; duplicate entries are avoided.
record() {
    local kind="$1" value
    shift
    value="$*"
    [[ "$DRY_RUN" == "1" ]] && { printf '[record] %s %s\n' "$kind" "$value" >&2; return 0; }
    mkdir -p "$VAR_DIR"
    touch "$INSTALLED_LIST"
    grep -Fxq "$kind $value" "$INSTALLED_LIST" 2>/dev/null && return 0
    printf '%s %s\n' "$kind" "$value" >>"$INSTALLED_LIST"
}

run_recorded() {
    local kind="$1" value="$2"
    shift 2
    record "$kind" "$value"
    run "$@"
}

# --- Config persistence ------------------------------------------------------
# Values chosen on the first run are reused by update and by re-runs.
write_install_conf() {
    [[ "$DRY_RUN" == "1" ]] && return 0
    mkdir -p "$ETC_DIR"
    # находка №11 (installer): umask 077 до создания файла — окно 0644
    # между create и chmod исключено (как токен агента в 06-agent.sh)
    (
    umask 077
    {
        printf 'PM_ROLE=%q\n' "${PM_ROLE:-host}"
        printf 'PM_HOST_KEY=%q\n' "${LOCAL_HOST_KEY:-}"
        printf 'PM_WEB=%q\n' "${WEB_IP:-}"
        printf 'PM_CTID=%q\n' "${CTID:-}"
        printf 'PM_STORAGE=%q\n' "${STORAGE:-}"
        printf 'PM_BRIDGE=%q\n' "${BRIDGE:-}"
        printf 'PM_IP=%q\n' "${CT_IP_ARG:-}"
        printf 'PM_GW=%q\n' "${CT_GW:-}"
        printf 'PM_PORT=%q\n' "${PORT:-8090}"
        printf 'PM_NAS=%q\n' "${NAS_ENABLED:-0}"
        printf 'PM_POOLS=%q\n' "${NAS_POOLS:-}"
        printf 'PM_DATASETS=%q\n' "${NAS_DATASETS:-}"
        printf 'PM_WATCHDOG_LIVE=%q\n' "${WATCHDOG_LIVE:-0}"
        printf 'PM_SNAPSHOTS=%q\n' "${ALLOW_SNAPSHOTS:-0}"
        printf 'PM_SCAN=%q\n' "${SCAN_CIDR:-}"
        printf 'PM_INSECURE_HTTP=%q\n' "${INSECURE_HTTP:-0}"
        printf 'PM_SOURCE=%q\n' "${SOURCE_DIR:-}"
        printf 'PM_VERSION=%q\n' "$PM_VERSION"
    } >"$INSTALL_CONF"
    )
    chmod 0600 "$INSTALL_CONF" 2>/dev/null || true
    record file "$REAL_ETC/install.conf"
}

load_install_conf() {
    [[ -f "$INSTALL_CONF" ]] || return 0
    # shellcheck disable=SC1090
    . "$INSTALL_CONF"
    # Restore shell variable names used by the rest of the installer.
    [[ -n "${PM_HOST_KEY:-}" ]] && LOCAL_HOST_KEY="${LOCAL_HOST_KEY:-$PM_HOST_KEY}"
    [[ -n "${PM_WEB:-}" ]] && WEB_IP="${WEB_IP:-$PM_WEB}"
    [[ -n "${PM_CTID:-}" ]] && CTID="${CTID:-$PM_CTID}"
    [[ -n "${PM_STORAGE:-}" ]] && STORAGE="${STORAGE:-$PM_STORAGE}"
    [[ -n "${PM_BRIDGE:-}" ]] && BRIDGE="${BRIDGE:-$PM_BRIDGE}"
    [[ -n "${PM_PORT:-}" ]] && PORT="${PORT:-$PM_PORT}"
    [[ -n "${PM_SOURCE:-}" ]] && SOURCE_DIR="${SOURCE_DIR:-$PM_SOURCE}"
    [[ -n "${PM_SCAN:-}" ]] && SCAN_CIDR="${SCAN_CIDR:-$PM_SCAN}"
    [[ "${PM_INSECURE_HTTP:-0}" == "1" ]] && INSECURE_HTTP=1
    if [[ "${NAS_MODE_SET:-0}" != "1" && -n "${PM_NAS:-}" ]]; then
        if [[ "$PM_NAS" == "1" ]]; then NAS_MODE=yes; else NAS_MODE=no; fi
        export NAS_MODE
    fi
    [[ -n "${PM_POOLS:-}" ]] && NAS_POOLS="${NAS_POOLS:-$PM_POOLS}"
    [[ -n "${PM_DATASETS:-}" ]] && NAS_DATASETS="${NAS_DATASETS:-$PM_DATASETS}"
    if [[ "${ALLOW_SNAPSHOTS_SET:-0}" != "1" && -n "${PM_SNAPSHOTS:-}" ]]; then
        ALLOW_SNAPSHOTS="$PM_SNAPSHOTS"
    fi
    if [[ "${WATCHDOG_LIVE_SET:-0}" != "1" && -n "${PM_WATCHDOG_LIVE:-}" ]]; then
        WATCHDOG_LIVE="$PM_WATCHDOG_LIVE"
    fi
    return 0
}

# --- Misc --------------------------------------------------------------------
is_dry() { [[ "$DRY_RUN" == "1" ]]; }

confirm() {
    local prompt="$1" default="${2:-no}"
    if [[ "${ASSUME_YES:-0}" == "1" ]]; then
        [[ "$default" == "yes" ]]
        return
    fi
    if have whiptail && [[ -t 0 ]]; then
        whiptail --title "$PM_NAME" --yesno "$prompt" 10 70
        return
    fi
    local answer
    read -r -p "$prompt [${default}] " answer
    answer="${answer:-$default}"
    [[ "$answer" =~ ^([yY]([eE][sS])?)$ ]]
}

# Wrap systemctl so PM_ROOT simulations can still call the real binary while
# unit files are written under $PM_ROOT.
sysctl() { run systemctl "$@"; }
