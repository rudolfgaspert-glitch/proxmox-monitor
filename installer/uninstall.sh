#!/usr/bin/env bash
# Remove everything Proxmox Monitor installed, using installed.list.
# The container itself is destroyed only with explicit consent.
set -uo pipefail

HERE="${BASH_SOURCE[0]:-}"
# находка №8 (installer): при запуске из pipe / process substitution
# BASH_SOURCE — /dev/fd/63 или пусто; тогда lib не найдётся. Выходим с внятной
# ошибкой, а не продолжаем с неверным DIR.
case "$HERE" in
    ""|/dev/fd/*|/dev/stdin)
        printf 'uninstall.sh: must be run as a file (bash uninstall.sh), not from a pipe\n' >&2
        exit 2
        ;;
esac
DIR="$(cd "$(dirname "$HERE")" && pwd)"
if [[ ! -f "$DIR/lib/00-common.sh" ]]; then
    printf 'uninstall.sh: lib/ not found next to the script (DIR=%s)\n' "$DIR" >&2
    exit 2
fi
INSTALLER_LIB="$DIR/lib"; export INSTALLER_LIB
# shellcheck source=lib/00-common.sh
. "$DIR/lib/00-common.sh"

ASSUME_YES=0
DESTROY_CT=0
KEEP_DATA=0
DRY_RUN="${DRY_RUN:-0}"

usage_uninstall() {
    cat <<EOF
Usage: uninstall.sh [--yes] [--dry-run] [--destroy-ct] [--keep-data]

  --destroy-ct   destroy the web container too (explicit separate consent)
  --keep-data    keep /var/lib/proxmox-monitor and /var/log/proxmox-monitor
  --yes          non-interactive; does NOT imply --destroy-ct
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes|-y) ASSUME_YES=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --destroy-ct) DESTROY_CT=1; shift ;;
        --keep-data) KEEP_DATA=1; shift ;;
        -h|--help) usage_uninstall; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

require_root

if [[ ! -f "$INSTALLED_LIST" ]]; then
    echo "No $INSTALLED_LIST found: nothing recorded to remove."
    exit 0
fi

# Read the list before any directory can disappear.
mapfile -t ENTRIES <"$INSTALLED_LIST"

removed=0
leftovers=()

_allowed_host_path() {
    local p="$1"
    case "$p" in
        "$REAL_OPT"|"$REAL_OPT"/*) return 0 ;;
        "$REAL_ETC"|"$REAL_ETC"/*) return 0 ;;
        "$REAL_VAR"|"$REAL_VAR"/*) return 0 ;;
        "$REAL_LOG"|"$REAL_LOG"/*) return 0 ;;
        "$REAL_UNIT"/*) return 0 ;;
        *) return 1 ;;
    esac
}

rm_host_path() {
    local kind="$1" p="$2"
    _allowed_host_path "$p" || { warn "refusing to remove unexpected path: $p"; return 0; }
    if [[ "$KEEP_DATA" == "1" ]]; then
        case "$p" in
            "$REAL_VAR"|"$REAL_VAR"/*|"$REAL_LOG"|"$REAL_LOG"/*) return 0 ;;
        esac
    fi
    local hp
    hp="$(hpath "$p")"
    if [[ ! -e "$hp" ]]; then
        return 0
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ rm -rf %s\n' "$hp"
        return 0
    fi
    if [[ "$kind" == "dir" ]]; then
        rm -rf "$hp"
    else
        rm -f "$hp"
    fi
    removed=$((removed + 1))
}

# --- 1. disable host units and CT service ------------------------------------
declare -a CT_IDS=()
for entry in "${ENTRIES[@]}"; do
    read -r kind value _rest <<<"$entry"
    case "$kind" in
        ct) CT_IDS+=("$value") ;;
        unit|timer|path)
            if [[ "$DRY_RUN" == "1" ]]; then
                printf '+ systemctl disable --now %s\n' "$value"
            else
                systemctl disable --now "$value" >/dev/null 2>&1 || true
            fi
            ;;
    esac
done
if [[ "$DRY_RUN" != "1" ]]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi

ct_exec_cleanup() {
    local id="$1"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- systemctl disable --now proxmox-monitor-web.service\n' "$id"
        printf '+ pct exec %s -- rm -rf %s %s %s %s\n' \
            "$id" "$CT_WEB_DIR" "$CT_ETC_DIR" "$CT_VAR_DIR" "$CT_WEB_DATA"
        return 0
    fi
    if [[ "$(ct_status "$id")" == "none" ]]; then
        warn "container $id not found; skipping inside-CT cleanup"
        return 0
    fi
    local was_stopped=0
    if [[ "$(ct_status "$id")" == "stopped" ]]; then
        was_stopped=1
        run_optional pct start "$id"
        for _ in $(seq 1 30); do
            pct exec "$id" -- true >/dev/null 2>&1 && break
            sleep 1
        done
    fi
    run pct exec "$id" -- systemctl disable --now proxmox-monitor-web.service
    run pct exec "$id" -- rm -rf "$CT_WEB_DIR" "$CT_ETC_DIR" "$CT_VAR_DIR" "$CT_WEB_DATA"
    if [[ "$was_stopped" == "1" ]]; then
        run pct stop "$id"
    fi
}

destroy_container() {
    local id="$1"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct stop %s\n+ pct destroy %s\n' "$id" "$id"
        return 0
    fi
    if [[ "$(ct_status "$id")" == "none" ]]; then
        return 0
    fi
    run_optional pct stop "$id"
    run pct destroy "$id"
}

# ct_status comes from the detect lib; firewall cleanup from its own lib.
# shellcheck source=lib/02-detect.sh
. "$DIR/lib/02-detect.sh"
# shellcheck source=lib/10-firewall.sh
. "$DIR/lib/10-firewall.sh"
CT_WEB_DIR=/opt/proxmox-monitor-web
CT_VAR_DIR=/var/lib/proxmox-monitor
CT_WEB_DATA=/var/lib/proxmox-monitor-web
CT_ETC_DIR=/etc/proxmox-monitor

for id in "${CT_IDS[@]}"; do
    [[ -n "$id" ]] || continue
    if [[ "$DESTROY_CT" == "1" ]]; then
        destroy_container "$id"
    else
        if [[ "$ASSUME_YES" != "1" ]] && confirm "Destroy container $id as well?" no; then
            destroy_container "$id"
        else
            echo "Keeping container $id; removing its installed files."
            ct_exec_cleanup "$id"
        fi
    fi
done

# --- 2. firewall rules first: their state file lives under /var/lib ----------
for entry in "${ENTRIES[@]}"; do
    read -r kind value _rest <<<"$entry"
    [[ "$kind" == "fwrule" ]] && remove_firewall_rules "$value"
done

# --- 3. remove host files and units -----------------------------------------
for entry in "${ENTRIES[@]}"; do
    read -r kind value rest <<<"$entry"
    case "$kind" in
        dir|file) rm_host_path "$kind" "$value" ;;
        unit|timer|path) rm_host_path file "$REAL_UNIT/$value" ;;
        ctdir|ctfile|ctunit|ct|note|fwrule) : ;;
    esac
done

# --- 4. verify ---------------------------------------------------------------
if [[ "$DRY_RUN" != "1" ]]; then
    for entry in "${ENTRIES[@]}"; do
        read -r kind value _rest <<<"$entry"
        case "$kind" in
            dir|file)
                if [[ "$KEEP_DATA" == "1" ]]; then
                    case "$value" in
                        "$REAL_VAR"|"$REAL_VAR"/*|"$REAL_LOG"|"$REAL_LOG"/*) continue ;;
                    esac
                fi
                [[ -e "$(hpath "$value")" ]] && leftovers+=("$value")
                ;;
            unit|timer|path)
                [[ -e "$(hpath "$REAL_UNIT/$value")" ]] && leftovers+=("$REAL_UNIT/$value")
                ;;
        esac
    done
fi

if [[ ${#leftovers[@]} -gt 0 ]]; then
    warn "still present after uninstall:"
    printf '  %s\n' "${leftovers[@]}"
    exit 1
fi

echo "Removed $removed host path(s). Container(s): ${CT_IDS[*]:-none}."
echo "Uninstall complete."
