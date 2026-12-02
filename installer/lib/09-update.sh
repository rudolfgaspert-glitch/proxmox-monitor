#!/usr/bin/env bash
# Update code in the container and on the host. Config, password and data live
# outside the copied tree and are never rewritten by update.

detect_role() {
    if [[ -f "$INSTALL_CONF" ]]; then
        # shellcheck disable=SC1090
        . "$INSTALL_CONF"
        printf '%s' "${PM_ROLE:-host}"
        return 0
    fi
    if [[ -f "$INSTALLED_LIST" ]]; then
        printf 'host'
        return 0
    fi
    printf 'none'
}

update_host() {
    require_root
    load_install_conf
    resolve_sources
    detect_tools
    detect_host_identity
    LOCAL_HOST_KEY="${LOCAL_HOST_KEY:-$(local_host_key)}"
    export LOCAL_HOST_KEY

    case "${NAS_MODE:-auto}" in
        yes) export NAS_ENABLED=1 ;;
        no)  export NAS_ENABLED=0 ;;
        *)   export NAS_ENABLED="${PM_NAS:-0}" ;;
    esac
    export NAS_POOLS="${NAS_POOLS:-${PM_POOLS:-}}"
    export NAS_DATASETS="${NAS_DATASETS:-${PM_DATASETS:-}}"
    filter_explicit_datasets
    PORT="${PORT:-${PM_PORT:-8090}}"
    STORAGE="${STORAGE:-${PM_STORAGE:-local-lvm}}"
    BRIDGE="${BRIDGE:-${PM_BRIDGE:-vmbr0}}"
    CT_IP_ARG="${CT_IP_ARG:-${PM_IP:-dhcp}}"
    CTID="${CTID:-${PM_CTID:-}}"
    [[ -n "$CTID" ]] || die "update: CT id is unknown (run install.sh first)"

    log "updating host files"
    make_dirs
    install_collector
    install_watchdog
    if [[ "$NAS_ENABLED" == "1" ]]; then
        install_nas "$NAS_POOLS"
        install_snapshot_path
    else
        disable_nas_units
    fi
    if [[ "$HAS_SMARTCTL" != "1" ]]; then
        disable_unit_if_present proxmox-monitor-smart.path
        disable_unit_if_present proxmox-monitor-smart.service
    fi

    log "updating container $CTID"
    start_ct "$CTID"
    ensure_local_host_data "$CTID"
    prune_disallowed_mounts "$CTID"
    if [[ "${MOUNTS_PRUNED:-0}" == "1" ]]; then
        log "mount points changed: restarting container $CTID"
        stop_ct "$CTID"
        start_ct "$CTID"
    fi
    ct_push_dir "$CTID" "$WEBAPP_SRC" "$CT_WEB_DIR"
    ct_make_venv "$CTID"
    ct_disable_ssh "$CTID"
    ct_prepare_alerts_file "$CTID"
    ct_link_local_host "$CTID"
    ct_ensure_snmp_tools "$CTID"
    ct_ensure_tls "$CTID"
    ct_write_service "$CTID"
    ct_write_alert_timer "$CTID"
    ct_write_snmp_timer "$CTID"
    ct_fix_permissions "$CTID"
    ct_update_config "$CTID"
    ct_run "$CTID" systemctl daemon-reload
    ct_run "$CTID" systemctl restart proxmox-monitor-web.service
    ct_run "$CTID" systemctl enable --now proxmox-monitor-alerts.timer
    ct_run "$CTID" systemctl enable --now proxmox-monitor-snmp.timer
    ct_generate_setup_code "$CTID"
    configure_firewall "$CTID"

    enable_units
    install_discovery_timer
    write_install_conf
    log "update complete. Web: https://$(ct_ip "$CTID"):$PORT"
    log "Certificate sha256 (for install.sh agent/update --fp): $(ct_tls_fingerprint "$CTID")"
    if [[ -n "${PM_SETUP_CODE:-}" ]]; then
        log "Setup code (one-time): $PM_SETUP_CODE"
    fi
}

run_update() {
    local role
    role="$(detect_role)"
    case "$role" in
        agent) agent_install_or_update update ;;
        host)  update_host ;;
        none)  die "nothing to update: no $INSTALL_CONF or $INSTALLED_LIST" ;;
        *)     die "unknown installed role: $role" ;;
    esac
}
