#!/usr/bin/env bash
# Proxmox Monitor — one-command installer.
#
# Host:   bash -c "$(curl -fsSL <release-url>/install.sh)"
# Agent:  install.sh agent --web <CT-IP> --code <one-time-code>
# Update: install.sh update
# Remove: uninstall.sh
set -uo pipefail

# Release constants are needed before lib/ is available (curl bootstrap).
# make-release.sh rewrites these defaults in the published bootstrap copy.
PM_VERSION="${PM_VERSION:-1.4.0}"; export PM_VERSION
PM_RELEASE_URL="${PM_RELEASE_URL:-}"; export PM_RELEASE_URL
PM_RELEASE_SHA256="${PM_RELEASE_SHA256:-}"; export PM_RELEASE_SHA256
PM_INSTALL_RAW_URL="${PM_INSTALL_RAW_URL:-}"; export PM_INSTALL_RAW_URL

PM_HERE="${BASH_SOURCE[0]:-}"
PM_INSTALLER_DIR=""
if [[ -n "$PM_HERE" && "$PM_HERE" != "bash" && -e "$PM_HERE" ]]; then
    PM_INSTALLER_DIR="$(cd "$(dirname "$PM_HERE")" && pwd)"
fi

# --- bootstrap (curl mode): fetch the signed release archive -----------------
bootstrap() {
    local version="${PM_VERSION:-1.4.0}"
    local url="${PM_RELEASE_URL:-}"
    local sha="${PM_RELEASE_SHA256:-}"
    if [[ -z "$url" ]]; then
        echo "ERROR: PM_RELEASE_URL is not configured in this bootstrap script." >&2
        echo "       For development run ./install.sh --source <unpacked-src>." >&2
        exit 1
    fi
    [[ -n "$sha" ]] || { echo "ERROR: PM_RELEASE_SHA256 is empty; refusing unverified download." >&2; exit 1; }
    local tmp archive root
    tmp="$(mktemp -d "${TMPDIR:-/tmp}/pm-install.XXXXXX")" || exit 1
    archive="$tmp/release.tar.gz"
    echo "Downloading Proxmox Monitor $version ..."
    curl -fsSL --max-time 120 -o "$archive" "$url" || { echo "ERROR: download failed" >&2; exit 1; }
    echo "$sha  $archive" | sha256sum -c - >/dev/null || { echo "ERROR: sha256 mismatch" >&2; exit 1; }
    tar -xzf "$archive" -C "$tmp" || { echo "ERROR: cannot unpack release" >&2; exit 1; }
    root="$tmp/proxmox-monitor-$version"
    [[ -x "$root/installer/install.sh" ]] || { echo "ERROR: unexpected release layout" >&2; exit 1; }
    export PM_BOOTSTRAPPED=1
    exec "$root/installer/install.sh" --source "$root/src" "$@"
}

if [[ -z "${PM_BOOTSTRAPPED:-}" ]] && { [[ -z "$PM_INSTALLER_DIR" ]] || [[ ! -d "$PM_INSTALLER_DIR/lib" ]]; }; then
    bootstrap "$@"
fi

INSTALLER_DIR="$PM_INSTALLER_DIR"
INSTALLER_LIB="$INSTALLER_DIR/lib"

if [[ "${1:-}" == "uninstall" ]]; then
    shift
    exec "$INSTALLER_DIR/uninstall.sh" "$@"
fi

# shellcheck source=lib/00-common.sh
. "$INSTALLER_LIB/00-common.sh"
# shellcheck source=lib/01-args.sh
. "$INSTALLER_LIB/01-args.sh"

parse_args "$@"
[[ "$SHOW_HELP" == "1" ]] && { usage; exit 0; }

# shellcheck source=lib/02-detect.sh
. "$INSTALLER_LIB/02-detect.sh"
# shellcheck source=lib/03-host.sh
. "$INSTALLER_LIB/03-host.sh"
# shellcheck source=lib/04-ct.sh
. "$INSTALLER_LIB/04-ct.sh"
# shellcheck source=lib/05-ct-setup.sh
. "$INSTALLER_LIB/05-ct-setup.sh"
# shellcheck source=lib/06-agent.sh
. "$INSTALLER_LIB/06-agent.sh"
# shellcheck source=lib/07-discover.sh
. "$INSTALLER_LIB/07-discover.sh"
# shellcheck source=lib/08-agent.sh
. "$INSTALLER_LIB/08-agent.sh"
# shellcheck source=lib/09-update.sh
. "$INSTALLER_LIB/09-update.sh"
# shellcheck source=lib/10-firewall.sh
. "$INSTALLER_LIB/10-firewall.sh"

interactive_menu() {
    [[ "$ASSUME_YES" == "1" || "$DRY_RUN" == "1" ]] && return 0
    [[ -t 0 ]] || return 0
    have whiptail || return 0

    CTID="$(whiptail --title "$PM_NAME" --inputbox "Container ID" 8 60 "${CTID:-200}" 3>&1 1>&2 2>&3)" || exit 1
    STORAGE="$(whiptail --title "$PM_NAME" --inputbox "Storage for the CT disk" 8 60 "${STORAGE:-local-lvm}" 3>&1 1>&2 2>&3)" || exit 1
    BRIDGE="$(whiptail --title "$PM_NAME" --inputbox "Network bridge" 8 60 "${BRIDGE:-vmbr0}" 3>&1 1>&2 2>&3)" || exit 1
    CT_IP_ARG="$(whiptail --title "$PM_NAME" --inputbox "Container IP (dhcp or CIDR)" 8 60 "${CT_IP_ARG:-dhcp}" 3>&1 1>&2 2>&3)" || exit 1
    PORT="$(whiptail --title "$PM_NAME" --inputbox "Web port" 8 60 "${PORT:-8090}" 3>&1 1>&2 2>&3)" || exit 1
    whiptail --title "$PM_NAME" --yesno \
        "Install into CT $CTID on $STORAGE, bridge $BRIDGE, ip $CT_IP_ARG, port $PORT?" \
        10 70 || exit 1
}

decide_nas() {
    local pools="$1"
    NAS_ENABLED=0
    if [[ -z "$pools" ]]; then
        [[ "$NAS_MODE" == "yes" ]] && warn "NAS requested but no ZFS pool was found"
        warn "ZFS not found: NAS collection is disabled, continuing"
        return 0
    fi
    case "$NAS_MODE" in
        no) return 0 ;;
        yes) NAS_ENABLED=1 ;;
        *)
            if confirm "ZFS pools found: $(echo "$pools" | tr '\n' ' '). Enable NAS collection?" yes; then
                NAS_ENABLED=1
            fi
            ;;
    esac
    if [[ "$NAS_ENABLED" == "1" ]]; then
        NAS_POOLS="${NAS_POOLS:-$(echo "$pools" | tr '\n' ' ')}"
        NAS_POOLS="${NAS_POOLS# }"
        log "NAS enabled, pools: $NAS_POOLS"
    fi
}

host_install() {
    require_root
    require_pve_tools
    resolve_sources
    detect_tools
    detect_host_identity
    load_install_conf
    LOCAL_HOST_KEY="${LOCAL_HOST_KEY:-$(local_host_key)}"
    export LOCAL_HOST_KEY

    # находка №7 (installer): явный --ctid не должен молча оставлять CT-сироту —
    # старый контейнер с токеном и юнитом остаётся вне installed.list
    if [[ -n "$CTID" && -n "${PM_CTID:-}" && "$CTID" != "$PM_CTID" ]]; then
        die "container $PM_CTID is already installed; refusing --ctid $CTID (uninstall it first, or re-run with --ctid $PM_CTID)"
    fi
    CTID="${CTID:-${PM_CTID:-}}"
    STORAGE="${STORAGE:-${PM_STORAGE:-local-lvm}}"
    BRIDGE="${BRIDGE:-${PM_BRIDGE:-vmbr0}}"
    CT_IP_ARG="${CT_IP_ARG:-${PM_IP:-dhcp}}"
    PORT="${PORT:-${PM_PORT:-8090}}"
    NAS_MODE="${NAS_MODE:-auto}"
    [[ "${PM_NAS:-0}" == "1" && "$NAS_MODE" == "auto" ]] && NAS_MODE=yes

    interactive_menu
    validate_args
    select_ctid
    validate_storage "$STORAGE"

    local pools template ip
    pools="$(discover_zfs_pools)"
    decide_nas "$pools"

    template="$(select_template)"
    log "using template: $template"

    # The read-only host bind source must exist before `pct set` mounts it.
    make_dirs
    configure_ct "$template" "$NAS_POOLS"
    setup_ct_stack "$CTID"
    configure_firewall "$CTID"

    NAS_ENABLED="${NAS_ENABLED:-0}"
    NAS_POOLS="${NAS_POOLS:-}"
    WATCHDOG_LIVE="${WATCHDOG_LIVE:-0}"
    install_host_stack
    write_install_conf

    ip="$(ct_ip "$CTID")"
    log "================================================================"
    log "$PM_NAME is installed"
    log "Web:  https://$ip:$PORT (self-signed certificate)"
    # находка №13 (installer): отпечаток — наблюдение, а не секрет, но в основном
    # потоке он соседствует с командами; в лог — только «certificate recorded»,
    # сам отпечаток печатаем, если он реально нужен (агентский пин).
    if [[ -n "${PM_PRINT_FP:-}" || ! -t 1 ]]; then
        log "Certificate sha256: $(ct_tls_fingerprint "$CTID")"
    else
        log "Certificate: recorded (install.sh agent --fp prints the fingerprint)"
    fi
    if [[ -n "${PM_SETUP_CODE:-}" ]]; then
        log "Setup code (one-time): $PM_SETUP_CODE"
        log "First login: open https://$ip:$PORT/setup and set the password"
    fi
    log "Host: $HOST_NAME ($HOST_IP)"
    log "Log:  $REAL_LOG/install.log"
    log "Watchdog: dry-run=$([[ "$WATCHDOG_LIVE" == "1" ]] && echo no || echo yes), rules=*:notify"
    log "================================================================"
    # Cluster: print the agent command for each other node (the installer never
    # SSHs to other nodes; the owner runs the printed command on each node).
    local has_cluster=0
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] pvecm nodes\n' >&2
    else
        # находка №4 (installer): имена узлов читаются построчно в массив —
        # word splitting/globbing (имя «*» или с пробелом) исключён
        local names
        names="$(pvecm nodes 2>/dev/null | awk '$1 ~ /^[0-9]+$/ {print $3}')" || names=""
        local -a node_list=()
        while IFS= read -r node; do
            [[ -n "$node" ]] && node_list+=("$node")
        done <<<"$names"
        if (( ${#node_list[@]} > 0 )); then
            has_cluster=1
            for node in "${node_list[@]}"; do
                [[ "$node" == "$HOST_NAME" ]] && continue
                if [[ -n "$PM_INSTALL_RAW_URL" ]]; then
                    # shellcheck disable=SC2016  # $(curl ...) is literal text for the owner to copy
                    printf 'cluster: %s -> bash -c "$(curl -fsSL %s)" -- agent --web %s --code <one-time-code-from-Hosts-Add>\n' \
                        "$node" "$PM_INSTALL_RAW_URL" "$ip"
                else
                    printf 'cluster: %s -> install.sh agent --web %s --code <one-time-code-from-Hosts-Add>\n' \
                        "$node" "$ip"
                fi
            done
        fi
    fi

    # Find both standalone hosts in the network and cluster nodes, in one
    # report. Optional: a scan error is printed but never fails the install.
    run_discovery "$ip"
    install_discovery_timer
    print_agent_hint "$ip" "$has_cluster"

    # Keep the setup code readable only by root (the log is 0600 as well).
    if [[ -f "$INSTALL_LOG" ]]; then
        chmod 0600 "$INSTALL_LOG" 2>/dev/null || true
    fi
}

scan_hosts() {
    require_root
    detect_host_identity
    load_install_conf
    # Print the real web address in the "install.sh agent --web" hint when the
    # host was already installed (install.conf), instead of the placeholder.
    local web_ip="${WEB_IP:-${PM_WEB:-}}" ctid="${CTID:-${PM_CTID:-}}" static_ip="${PM_IP:-}"
    if [[ -z "$web_ip" && -n "$static_ip" && "$static_ip" != "dhcp" ]]; then
        web_ip="${static_ip%%/*}"
    fi
    if [[ -z "$web_ip" && -n "$ctid" ]]; then
        local saved_arg="$CT_IP_ARG"
        CT_IP_ARG=dhcp
        web_ip="$(ct_ip "$ctid" 2>/dev/null || true)"
        CT_IP_ARG="$saved_arg"
    fi
    run_discovery "$web_ip"
    return 0
}

# Print a fresh first-login setup code. The old code file lives in the CT state
# dir; removing it makes ensure_setup_code() mint a new one on the next /setup
# open (and this command prints that new code immediately).
reset_setup_code() {
    require_root
    require_pve_tools
    load_install_conf
    CTID="${CTID:-${PM_CTID:-}}"
    CT_IP_ARG="${CT_IP_ARG:-${PM_IP:-dhcp}}"
    # находка №10 (installer): если установка прервалась до записи install.conf,
    # ищем контейнер по тегу установщика — иначе код сбросить нечем без
    # ручного удаления CT
    if [[ -z "$CTID" && "$DRY_RUN" != "1" ]]; then
        local id line tags
        while read -r id line; do
            [[ "$id" =~ ^[0-9]+$ ]] || continue
            tags="${line#* }"
            if printf '%s' "$tags" | tr ';,' '  ' | grep -qw "$PM_TAG"; then
                CTID="$id"
                log "reset-setup-code: PM_CTID unknown, using tagged container $id"
                break
            fi
        done < <(pct list 2>/dev/null | awk 'NR > 1 && NF >= 3')
    fi
    [[ -n "$CTID" ]] || die "reset-setup-code: CT id unknown (run install.sh first)"
    log "resetting the one-time setup code in CT $CTID"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- rm -f %s/setup_code\n' "$CTID" "$CT_VAR_DIR"
        printf '+ pct exec %s -- rm -f %s/login_attempts.json\n' "$CTID" "$CT_VAR_DIR"
        printf '+ pct exec %s -- runuser -u pmmon -- ... ensure_setup_code\n' "$CTID"
        return 0
    fi
    ct_run "$CTID" rm -f "$CT_VAR_DIR/setup_code"
    ct_generate_setup_code "$CTID"
    # Same state dir/file the web uses for failed logins (core/auth.py).
    ct_run "$CTID" rm -f "$CT_VAR_DIR/login_attempts.json"
    log "login lockout cleared (login_attempts.json removed)"
    log "Open https://$(ct_ip "$CTID"):${PORT:-8090}/setup and enter the code above"
}

log_init
case "$SUBCMD" in
    host)   host_install ;;
    agent)  agent_install_or_update install ;;
    update) run_update ;;
    scan)   scan_hosts ;;
    reset-setup-code) reset_setup_code ;;
    *)      die "unknown command: $SUBCMD" ;;
esac
