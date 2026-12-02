#!/usr/bin/env bash
# Detection helpers: source tree layout, PVE tools, ZFS, templates, CT ids.

export WEBAPP_SRC=""
export COLLECTOR_SRC=""
export WATCHDOG_SRC=""
export NAS_DIR=""
export HAVE_NAS_SRC=0
export HAS_ZFS=0
export HAS_SMARTCTL=0
export HOST_NAME=""
export HOST_IP=""

_first_existing() {
    local p
    for p in "$@"; do
        if [[ -e "$p" ]]; then
            printf '%s' "$p"
            return 0
        fi
    done
    return 1
}

resolve_sources() {
    [[ -n "$SOURCE_DIR" ]] || die "source tree not found: pass --source DIR or set PM_SRC_DIR"
    [[ -d "$SOURCE_DIR" ]] || die "source tree does not exist: $SOURCE_DIR"
    WEBAPP_SRC="$(_first_existing \
        "$SOURCE_DIR/webapp" \
        "$SOURCE_DIR/host-monitor/webapp" \
        "$SOURCE_DIR/src/webapp")" || die "webapp/ not found under $SOURCE_DIR"
    COLLECTOR_SRC="$(_first_existing \
        "$SOURCE_DIR/host-monitor/host-collector/hm_collect.py" \
        "$SOURCE_DIR/host-collector/hm_collect.py" \
        "$SOURCE_DIR/src/host/hm_collect.py" \
        "$SOURCE_DIR/host/hm_collect.py")" || die "hm_collect.py not found under $SOURCE_DIR"
    WATCHDOG_SRC="$(_first_existing \
        "$SOURCE_DIR/host-monitor/host-watchdog/hm_watchdog.py" \
        "$SOURCE_DIR/host-watchdog/hm_watchdog.py" \
        "$SOURCE_DIR/src/host/hm_watchdog.py" \
        "$SOURCE_DIR/host/hm_watchdog.py")" || die "hm_watchdog.py not found under $SOURCE_DIR"
    NAS_DIR="$(_first_existing \
        "$SOURCE_DIR/nas-monitor/host" \
        "$SOURCE_DIR/src/nas" \
        "$SOURCE_DIR/nas")" || true
    if [[ -n "$NAS_DIR" && -f "$NAS_DIR/nas_collector.py" ]]; then
        HAVE_NAS_SRC=1
    fi
}

resolve_agent_sources() {
    [[ -n "$SOURCE_DIR" ]] || die "source tree not found: pass --source DIR or set PM_SRC_DIR"
    [[ -d "$SOURCE_DIR" ]] || die "source tree does not exist: $SOURCE_DIR"
    COLLECTOR_SRC="$(_first_existing \
        "$SOURCE_DIR/host-monitor/host-collector/hm_collect.py" \
        "$SOURCE_DIR/host-collector/hm_collect.py" \
        "$SOURCE_DIR/src/host/hm_collect.py" \
        "$SOURCE_DIR/host/hm_collect.py")" || die "hm_collect.py not found under $SOURCE_DIR"
    WATCHDOG_SRC="$(_first_existing \
        "$SOURCE_DIR/host-monitor/host-watchdog/hm_watchdog.py" \
        "$SOURCE_DIR/host-watchdog/hm_watchdog.py" \
        "$SOURCE_DIR/src/host/hm_watchdog.py" \
        "$SOURCE_DIR/host/hm_watchdog.py")" || die "hm_watchdog.py not found under $SOURCE_DIR"
}

detect_tools() {
    if [[ -n "${PM_HAS_ZFS:-}" ]]; then
        HAS_ZFS="$PM_HAS_ZFS"
    elif have zpool && have zfs; then
        HAS_ZFS=1
    else
        HAS_ZFS=0
    fi
    if [[ -n "${PM_HAS_SMARTCTL:-}" ]]; then
        HAS_SMARTCTL="$PM_HAS_SMARTCTL"
    elif have smartctl; then
        HAS_SMARTCTL=1
    else
        HAS_SMARTCTL=0
    fi
}

detect_host_identity() {
    HOST_NAME="$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo pve)"
    HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
    [[ -n "$HOST_IP" ]] || HOST_IP="127.0.0.1"
}

# Host key used by the web UI: lowercase [a-z0-9_-], max 32 chars (KEY_RE).
local_host_key() {
    local raw
    raw="$(printf '%s' "${HOST_NAME:-pve}" | tr '[:upper:]' '[:lower:]' \
        | sed -e 's/[^a-z0-9]\+/-/g' -e 's/^-//' -e 's/-$//' | cut -c1-24)"
    printf '%s' "${raw:-pve}"
}

discover_zfs_pools() {
    local -a _pools=()
    if [[ -n "${PM_ZFS_POOLS:-}" ]]; then
        read -ra _pools <<<"$PM_ZFS_POOLS"
        printf '%s\n' "${_pools[@]}"
        return 0
    fi
    if [[ -n "$NAS_POOLS" ]]; then
        read -ra _pools <<<"$NAS_POOLS"
        printf '%s\n' "${_pools[@]}"
        return 0
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] zpool list -H -o name\n' >&2
        return 0
    fi
    command -v zpool >/dev/null 2>&1 || return 0
    zpool list -H -o name 2>/dev/null || true
}

# Prints "<dataset>\t<mountpoint>" for one pool.
discover_zfs_datasets() {
    local pool="$1"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] zfs list -H -o name,mountpoint -r %s\n' "$pool" >&2
        return 0
    fi
    command -v zfs >/dev/null 2>&1 || return 0
    zfs list -H -o name,mountpoint -r "$pool" 2>/dev/null || true
}

# Paths of "dir" storages in storage.cfg that hold guest data (content backup,
# images, rootdir or iso; a dir storage without "content" defaults to
# iso,vztmpl,backup, so it counts too). One path per line, no trailing slash.
pve_storage_paths() {
    local cfg
    cfg="$(hpath /etc/pve/storage.cfg)"
    [[ -r "$cfg" ]] || return 0
    awk '
        function flush() {
            if (type != "dir" || path == "") return
            if (content == "" || content ~ /(^|,)(backup|images|rootdir|iso)(,|$)/) print path
        }
        /^[A-Za-z]/ { flush(); type = $1; sub(/:$/, "", type); path = ""; content = ""; next }
        $1 == "path" { path = $2; sub(/\/+$/, "", path) }
        $1 == "content" { content = $2 }
        END { flush() }
    ' "$cfg"
}

# True when a dataset backs a Proxmox storage (guest disks, backups, templates):
# these must never be exposed to the web CT by auto-detection.
# Args: <dataset name> <mountpoint>.
dataset_is_pve_storage() {
    local name="$1" mp="${2%/}" p
    case "$name" in
        *subvol-*|*vm-*|*base-*|*/data|*/ROOT*|*var-lib-vz*) return 0 ;;
    esac
    [[ -n "$mp" ]] || return 1
    while IFS= read -r p; do
        [[ -n "$p" ]] || continue
        [[ "$p" == "$mp" || "$p" == "$mp"/* ]] && return 0
    done < <(pve_storage_paths)
    return 1
}

select_ctid() {
    if [[ -n "$CTID" ]]; then
        return 0
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        CTID=200
        return 0
    fi
    local used id
    used="$(pct list 2>/dev/null | awk 'NR>1 {print $1}')" || used=""
    id=200
    while printf '%s\n' "$used" | grep -qx "$id"; do
        id=$((id + 1))
    done
    CTID="$id"
}

ct_status() {
    local id="$1"
    [[ "$DRY_RUN" == "1" ]] && { echo none; return 0; }
    if ! pct status "$id" >/dev/null 2>&1; then
        echo none
        return 0
    fi
    pct status "$id" 2>/dev/null | awk '{print $2}'
}

select_template() {
    if [[ -n "$TEMPLATE" ]]; then
        echo "$TEMPLATE"
        return 0
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        echo "debian-13-standard_13.6-1_amd64.tar.zst"
        return 0
    fi
    local storage="${TEMPLATE_STORAGE:-local}" found
    # Prefer the newest debian-13 already present locally (a host may have
    # 13.6-1 while the remote index still advertises an older 13.1-2).
    found="$(pveam list "$storage" 2>/dev/null \
        | awk '/debian-13/ {print $1}' | sed 's#.*/##' | sort -V | tail -1)"
    if [[ -n "$found" ]]; then
        echo "$found"
        return 0
    fi
    pveam update >/dev/null 2>&1 || warn "pveam update failed; using the current index"
    found="$(pveam available --section system 2>/dev/null \
        | awk '/debian-13/ {print $2}' | sort -V | tail -1)"
    [[ -n "$found" ]] || die "no Debian 13 template available via pveam"
    echo "$found"
}

template_present() {
    local name="$1"
    [[ "$DRY_RUN" == "1" ]] && return 1
    pveam list "${TEMPLATE_STORAGE:-local}" 2>/dev/null | grep -q "$name"
}

validate_storage() {
    local name="$1"
    [[ "$DRY_RUN" == "1" ]] && return 0
    pvesm status 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx "$name" \
        || die "storage '$name' not found (pvesm status)"
}

ct_ip() {
    local id="$1"
    if [[ -n "$CT_IP_OVERRIDE" ]]; then
        echo "$CT_IP_OVERRIDE"
        return 0
    fi
    if [[ "$CT_IP_ARG" != "dhcp" ]]; then
        echo "${CT_IP_ARG%%/*}"
        return 0
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        echo "<ct-ip>"
        return 0
    fi
    # DHCP: the address may not be assigned immediately after start.
    local ip=""
    for _ in $(seq 1 60); do
        ip="$(pct exec "$id" -- hostname -I 2>/dev/null | awk '{print $1}')"
        [[ -n "$ip" ]] && break
        sleep 1
    done
    printf '%s' "$ip"
}

choose_gateway() {
    if [[ -n "$CT_GW" ]]; then
        echo "$CT_GW"
        return 0
    fi
    if [[ "$CT_IP_ARG" == "dhcp" ]]; then
        echo ""
        return 0
    fi
    local addr="${CT_IP_ARG%%/*}"
    local prefix="${CT_IP_ARG#*/}"
    [[ "$prefix" == "$CT_IP_ARG" ]] && prefix=24
    local a b c
    IFS=. read -r a b c _ <<<"$addr"
    if (( prefix >= 24 )); then
        echo "$a.$b.$c.1"
    else
        echo "$a.$b.0.1"
    fi
}
