#!/usr/bin/env bash
# Container lifecycle: Debian 13 template, unprivileged LXC, read-only binds.

TEMPLATE_STORAGE="${TEMPLATE_STORAGE:-local}"
CT_HOSTNAME="proxmox-monitor"

ensure_template() {
    local name="$1"
    if template_present "$name"; then
        log "template already present: $name"
        return 0
    fi
    run pveam download "$TEMPLATE_STORAGE" "$name"
    record note "template:$name"
}

_net_config() {
    if [[ "$CT_IP_ARG" == "dhcp" ]]; then
        printf 'name=eth0,bridge=%s,ip=dhcp' "$BRIDGE"
    else
        printf 'name=eth0,bridge=%s,ip=%s,gw=%s' "$BRIDGE" "$CT_IP_ARG" "$(choose_gateway)"
    fi
}

# A pre-existing container may only be reused if we created it.
ct_is_ours() {
    local id="$1" tags
    tags="$(pct config "$id" 2>/dev/null \
        | awk -F': *' '$1 == "tags" {print $2}')" || return 1
    [[ -n "$tags" ]] || return 1
    printf '%s' "$tags" | tr ';,' '  ' | grep -qw "$PM_TAG"
}

create_ct() {
    local template="$1"
    local rootfs="${STORAGE}:4"
    local net
    net="$(_net_config)"

    if [[ "$(ct_status "$CTID")" != "none" ]]; then
        ct_is_ours "$CTID" \
            || die "container $CTID exists and is not tagged '$PM_TAG'; refusing to modify it"
        log "container $CTID already exists and belongs to $PM_NAME; keeping it"
        run pct set "$CTID" --cores 1 --memory 512 --swap 512 \
            --onboot 1 --tags "$PM_TAG" --hostname "$CT_HOSTNAME"
        return 0
    fi

    run pct create "$CTID" "${TEMPLATE_STORAGE}:vztmpl/${template}" \
        --hostname "$CT_HOSTNAME" \
        --cores 1 --memory 512 --swap 512 \
        --rootfs "$rootfs" \
        --net0 "$net" \
        --unprivileged 1 --onboot 1 --tags "$PM_TAG" \
        --ostype debian
    record ct "$CTID"
}

start_ct() {
    local id="$1"
    local status
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct start %s\n' "$id"
        return 0
    fi
    status="$(ct_status "$id")"
    case "$status" in
        running) log "container $id already running" ;;
        stopped) run pct start "$id" ;;
        none)    die "container $id does not exist" ;;
        *)       run pct start "$id" ;;
    esac
    if [[ "$DRY_RUN" != "1" ]]; then
        for _ in $(seq 1 60); do
            if pct exec "$id" -- true >/dev/null 2>&1; then
                return 0
            fi
            sleep 1
        done
        warn "container $id did not answer within 60s"
    fi
}

# Drop mountpoints from a previous run so a changed dataset list never leaves
# stale binds behind (including when NAS is turned off).
# находка №3 (installer): удаляем ТОЛЬКО монтирования, которые создавал сам
# установщик (mp=/srv/nas/*, /srv/local-var, /srv/nas-requests). Чужие mpN,
# настроенные администратором вручную, не трогаем.
clear_mounts() {
    local id="$1" line key mpt
    [[ "$DRY_RUN" == "1" ]] && return 0
    while IFS= read -r line; do
        key="${line%%:*}"
        [[ -n "$key" ]] || continue
        mpt="$(sed -n 's/^[^:]*:.*[ ,]mp=\([^,]*\).*$/\1/p' <<<"$line")"
        case "$mpt" in
            /srv/nas/*|/srv/local-var|/srv/nas-requests) ;;
            *)
                log "clear_mounts: keeping CT $id mount $key (not created by the installer)"
                continue
                ;;
        esac
        run pct set "$id" --delete "$key"
    done < <(pct config "$id" 2>/dev/null | grep -E '^mp[0-9]+:')
}

# Fills the caller's associative arrays name_of[mountpoint]=name and
# mp_of[name]=mountpoint from "zfs list" (all pools).
_zfs_maps() {
    local n m
    command -v zfs >/dev/null 2>&1 || return 0
    while IFS=$'\t' read -r n m; do
        [[ -n "$n" && "$m" == /* ]] || continue
        name_of["$m"]="$n"
        mp_of["$n"]="$m"
    done < <(zfs list -H -o name,mountpoint 2>/dev/null || true)
}

# Update: the owner's explicit dataset list (NAS_DATASETS) also passes through
# the Proxmox-storage filter. Matching entries are dropped (logged); the caller
# saves the cleaned list in install.conf. Entries zfs does not know are kept.
filter_explicit_datasets() {
    local want name mp
    local -a keep=() wanted=()
    local -A name_of=() mp_of=()
    [[ -n "${NAS_DATASETS:-}" ]] || return 0
    [[ "$DRY_RUN" == "1" ]] && return 0
    read -ra wanted <<<"$NAS_DATASETS"
    _zfs_maps
    for want in "${wanted[@]}"; do
        name="$want"; mp="${mp_of[$want]:-}"
        if [[ -z "$mp" && -n "${name_of[$want]:-}" ]]; then
            name="${name_of[$want]}"; mp="$want"
        fi
        if [[ -n "$mp" ]] && dataset_is_pve_storage "$name" "$mp"; then
            log "dataset list: dropping $want ($mp backs a Proxmox storage)"
            continue
        fi
        keep+=("$want")
    done
    NAS_DATASETS="${keep[*]:-}"
    export NAS_DATASETS
}

# Update: remove /srv/nas/* mounts that must no longer exist. With an explicit
# list (already filtered) every mount whose source is not in it goes; without a
# list, mounts that back a Proxmox storage go. Other mounts (mp=/srv/local-var,
# /srv/nas-requests, ...) are never touched. Sets MOUNTS_PRUNED=1 on removal.
prune_disallowed_mounts() {
    local id="$1" key src name line want listed
    local -a wanted=()
    local -A name_of=() mp_of=()
    MOUNTS_PRUNED=0
    [[ "$DRY_RUN" == "1" ]] && return 0
    [[ -n "${NAS_DATASETS:-}" ]] && read -ra wanted <<<"$NAS_DATASETS"
    _zfs_maps
    while IFS= read -r line; do
        key="${line%%:*}"
        [[ "$line" == *"mp=/srv/nas/"* ]] || continue
        src="${line#*: }"
        src="${src%%,*}"
        name="${name_of[$src]:-}"
        [[ -n "$name" ]] || name="$(sed -e 's/.*mp=\/srv\/nas\///' -e 's/,.*//' <<<"$line")"
        if (( ${#wanted[@]} > 0 )); then
            listed=0
            for want in "${wanted[@]}"; do
                [[ "$want" == "$name" || "$want" == "$src" ]] && listed=1
            done
            (( listed == 1 )) && continue
            log "removing CT $id mount $key ($src): not in the dataset list"
        elif dataset_is_pve_storage "$name" "$src"; then
            log "removing CT $id mount $key ($src): it backs a Proxmox storage"
        else
            continue
        fi
        run pct set "$id" --delete "$key"
        MOUNTS_PRUNED=1
    done < <(pct config "$id" 2>/dev/null | grep -E '^mp[0-9]+:')
    return 0
}

# Bind selected ZFS datasets read-only inside the container for "Folders".
# NAS_DATASETS, when set, is a space-separated whitelist of dataset names (or
# mountpoints). Empty means "everything under the selected pools".
# Sets NEXT_MP_INDEX so the caller can append more read-only mounts.
bind_nas_datasets() {
    local id="$1" pools="$2" start="${3:-0}"
    local mp_index="$start" pool name mountpoint safe want
    local -a lines=() wanted=() matched=()

    [[ -n "${NAS_DATASETS:-}" ]] && read -ra wanted <<<"$NAS_DATASETS"

    if [[ "$DRY_RUN" == "1" ]]; then
        if (( ${#wanted[@]} > 0 )); then
            for want in "${wanted[@]}"; do
                safe="${want//\//_}"
                printf '+ pct set %s --mp%d <%s-mountpoint>,mp=/srv/nas/%s,ro=1\n' \
                    "$id" "$mp_index" "$want" "$safe"
                mp_index=$((mp_index + 1))
            done
        else
            for pool in $pools; do
                safe="${pool//\//_}"
                printf '+ pct set %s --mp%d /%s,mp=/srv/nas/%s,ro=1\n' \
                    "$id" "$mp_index" "$pool" "$safe"
                mp_index=$((mp_index + 1))
            done
        fi
        NEXT_MP_INDEX="$mp_index"
        return 0
    fi

    for pool in $pools; do
        while IFS=$'\t' read -r name mountpoint; do
            [[ -n "$name" && -n "$mountpoint" ]] || continue
            [[ "$mountpoint" == /* && "$mountpoint" != "/" ]] || continue
            [[ -d "$(hpath "$mountpoint")" ]] || continue
            if (( ${#wanted[@]} == 0 )) && dataset_is_pve_storage "$name" "$mountpoint"; then
                log "NAS auto-detect: skipping $name ($mountpoint backs a Proxmox storage; use --datasets to override)"
                continue
            fi
            if (( ${#wanted[@]} > 0 )); then
                local keep=0
                for want in "${wanted[@]}"; do
                    [[ "$name" == "$want" || "$mountpoint" == "$want" ]] && keep=1
                done
                (( keep == 1 )) || continue
                matched+=("$name")
            fi
            lines+=("$name"$'\t'"$mountpoint")
        done < <(discover_zfs_datasets "$pool")
    done

    local entry
    for entry in "${lines[@]}"; do
        name="${entry%%$'\t'*}"
        mountpoint="${entry#*$'\t'}"
        safe="${name//\//_}"
        run pct set "$id" --mp"$mp_index" "${mountpoint},mp=/srv/nas/${safe},ro=1"
        mp_index=$((mp_index + 1))
        if (( mp_index >= 32 )); then
            warn "stopped after 32 bind mounts"
            break
        fi
    done

    if (( ${#wanted[@]} > 0 )); then
        for want in "${wanted[@]}"; do
            local found=0 w
            for w in "${matched[@]}"; do
                [[ "$w" == "$want" ]] && found=1
            done
            (( found == 1 )) || warn "dataset not found, not mounted: $want"
        done
    fi

    if (( mp_index == 0 )); then
        warn "no usable dataset mountpoints found; Folders will be empty"
    fi
    NEXT_MP_INDEX="$mp_index"
}

# The host's own status.json/history.json reach the CT read-only; the web never
# gets a key or a command channel to the host.
bind_local_host_data() {
    local id="$1" start="${2:-0}" src
    src="$(hpath /var/lib/proxmox-monitor)"
    run pct set "$id" --mp"$start" "${src},mp=/srv/local-var,ro=1"
    NEXT_MP_INDEX=$((start + 1))
}

_next_mp_index() {
    local id="$1" max=0 n
    while read -r n; do
        [[ -n "$n" ]] || continue
        (( n > max )) && max="$n"
    done < <(pct config "$id" 2>/dev/null | sed -n 's/^mp\([0-9][0-9]*\):.*/\1/p')
    printf '%s' "$((max + 1))"
}

# Used by update, where mountpoints are not rebuilt from scratch.
ensure_local_host_data() {
    local id="$1" idx
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct set %s --mpN %s,mp=/srv/local-var,ro=1 (if missing)\n' \
            "$id" "$(hpath /var/lib/proxmox-monitor)"
        return 0
    fi
    if pct config "$id" 2>/dev/null | grep -q 'mp=/srv/local-var'; then
        return 0
    fi
    stop_ct "$id"
    idx="$(_next_mp_index "$id")"
    bind_local_host_data "$id" "$idx"
    start_ct "$id"
}

# Mountpoints are changed while the container is stopped.
stop_ct() {
    local id="$1"
    if [[ "$DRY_RUN" == "1" ]]; then
        return 0
    fi
    [[ "$(ct_status "$id")" == "running" ]] || return 0
    run_optional pct stop "$id"
    for _ in $(seq 1 30); do
        [[ "$(ct_status "$id")" == "running" ]] || return 0
        sleep 1
    done
    warn "container $id is still running; mountpoints may not change"
}

# SMART test requests travel from the web (in the CT) to the host through this
# queue. It is the only writable bind mount; SECURITY.md п.1 describes the strict
# host-side handler (serial from a whitelist, fixed command, 1 test / 6 h).
bind_nas_requests() {
    local id="$1" start="${2:-0}" src
    src="$(hpath /var/lib/proxmox-monitor/nas-requests)"
    run pct set "$id" --mp"$start" "${src},mp=/srv/nas-requests"
    NEXT_MP_INDEX=$((start + 1))
}

# The START field of "root:START:COUNT" in /etc/subuid or /etc/subgid. On a
# Proxmox host the unprivileged CT maps container uid N to host uid START+N.
# Fall back to the calling user's range only when root has none (test hosts).
subid_start() {
    local file="$1" who="$2" start
    [[ -f "$file" ]] || return 1
    start="$(awk -F: '$1 == "root" {print $2; exit}' "$file")"
    if [[ -z "$start" ]]; then
        start="$(awk -F: -v who="$who" '$1 == who {print $2; exit}' "$file")"
    fi
    [[ "$start" =~ ^[0-9]+$ ]] || return 1
    printf '%s' "$start"
}

# The web writes SMART requests as pmmon through the nas-requests bind mount. In
# an unprivileged container uid N is host (subuid_start + N), so the host folder
# must belong to the *shifted* pmmon ids and be 0770 — otherwise it appears as
# nobody:nogroup inside the CT and every request fails with "Permission denied".
# One function for install and update; pmmon must already exist in the CT.
# Errors abort: a silently unwritable queue used to pass acceptance while SMART
# tests still did nothing.
fix_nas_requests_owner() {
    local id="$1" src uid gid ushift gshift host_uid host_gid
    [[ "${NAS_ENABLED:-0}" == "1" ]] || return 0
    src="$(hpath /var/lib/proxmox-monitor/nas-requests)"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ chown <subuid+pmmon-uid>:<subgid+pmmon-gid> %s && chmod 0770 %s\n' "$src" "$src"
        return 0
    fi
    uid="$(pct exec "$id" -- id -u pmmon 2>/dev/null)" \
        || die "cannot read pmmon uid in CT $id; cannot make $src writable"
    gid="$(pct exec "$id" -- id -g pmmon 2>/dev/null)" \
        || die "cannot read pmmon gid in CT $id; cannot make $src writable"
    [[ "$uid" =~ ^[0-9]+$ && "$gid" =~ ^[0-9]+$ ]] \
        || die "unexpected pmmon uid/gid in CT $id: '$uid'/'$gid'"
    ushift="$(subid_start "${PM_SUBUID:-/etc/subuid}" "$(id -un)")" \
        || die "no root subuid range in ${PM_SUBUID:-/etc/subuid}; cannot map pmmon"
    gshift="$(subid_start "${PM_SUBGID:-/etc/subgid}" "$(id -un)")" \
        || die "no root subgid range in ${PM_SUBGID:-/etc/subgid}; cannot map pmmon"
    host_uid=$((ushift + uid))
    host_gid=$((gshift + gid))
    run mkdir -p "$src"
    run chown "$host_uid:$host_gid" "$src"
    run chmod 0770 "$src"
    log "nas-requests $src owned by $host_uid:$host_gid (pmmon $uid:$gid + shift $ushift:$gshift), mode 0770"
}

# Update-side, idempotent: add the writable nas-requests bind mount only when it
# is missing. Mountpoints can only change while the container is stopped, so this
# stops and restarts the CT. The host path and the `pct set` command live only in
# bind_nas_requests() above — this is the single source of truth for both the
# clean-install and update paths, not a copy of it. run/start_ct abort on failure.
# The shifted-pmmon ownership is applied in both cases: a present mount with the
# wrong owner is the exact real-install defect this fixes.
ensure_nas_requests_mount() {
    local id="$1" idx src
    src="$(hpath /var/lib/proxmox-monitor/nas-requests)"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct set %s --mpN %s,mp=/srv/nas-requests (if missing)\n' "$id" "$src"
        return 0
    fi
    if pct config "$id" 2>/dev/null | grep -q 'mp=/srv/nas-requests'; then
        log "nas-requests bind mount already present"
        fix_nas_requests_owner "$id"
        return 0
    fi
    log "nas-requests bind mount missing; adding it (container restart required)"
    run mkdir -p "$src"
    stop_ct "$id"
    idx="$(_next_mp_index "$id")"
    bind_nas_requests "$id" "$idx"
    start_ct "$id"
    fix_nas_requests_owner "$id"
}

configure_ct() {
    local template="$1" pools="$2" idx=0
    ensure_template "$template"
    create_ct "$template"
    stop_ct "$CTID"
    clear_mounts "$CTID"
    if [[ "${NAS_ENABLED:-0}" == "1" && -n "$pools" ]]; then
        bind_nas_datasets "$CTID" "$pools" 0
        idx="$NEXT_MP_INDEX"
        bind_nas_requests "$CTID" "$idx"
        idx="$NEXT_MP_INDEX"
    fi
    bind_local_host_data "$CTID" "$idx"
    start_ct "$CTID"
}
