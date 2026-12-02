#!/usr/bin/env bash
# Host discovery: cluster nodes (corosync/pvecm) + standalone Proxmox hosts in
# the local private subnet(s), in one report. A failure here is explicitly
# optional: it is printed but never aborts the installation.

DISCOVER_SCRIPT="$INSTALLER_LIB/discover.py"
export DISCOVERED_JSON
DISCOVERED_JSON="$(hpath /var/lib/proxmox-monitor/discovered.json)"

run_discovery() {
    local web_ip="${1:-}"
    if [[ "${SCAN_CIDR:-}" == "disabled" ]]; then
        log "host discovery disabled (--no-scan)"
        return 0
    fi
    if ! command -v python3 >/dev/null 2>&1; then
        warn "python3 not found; host discovery skipped"
        return 0
    fi

    local -a net_args=()
    [[ -n "${SCAN_CIDR:-}" ]] && net_args=(--scan-net "$SCAN_CIDR")

    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ python3 %s %s --out %s --web-ip %s\n' \
            "$DISCOVER_SCRIPT" "${net_args[*]:-}" "$DISCOVERED_JSON" "$web_ip" >&2
        return 0
    fi

    mkdir -p "$(dirname "$DISCOVERED_JSON")"
    # Pass every address of this host (not just the first one) so the local node
    # is marked "этот хост" even when HOST_IP is not the address we discover it by.
    local local_ips="${HOST_IP:-}"
    local extra_ips
    extra_ips="$(hostname -I 2>/dev/null || true)"
    [[ -n "$extra_ips" ]] && local_ips="$extra_ips $local_ips"
    local rc=0
    PM_LOCAL_IP="$local_ips" python3 "$DISCOVER_SCRIPT" \
        "${net_args[@]+"${net_args[@]}"}" --out "$DISCOVERED_JSON" --web-ip "$web_ip" || rc=$?
    # Exit 2 means "nothing found / nothing to scan" — normal, not an error.
    # Any other failure is still best-effort and only warns.
    if (( rc != 0 && rc != 2 )); then
        warn "host discovery failed (installation continues; rerun: install.sh scan)"
    elif (( rc == 2 )); then
        log "host discovery: nothing found in the local subnet(s)"
    fi
    if [[ -f "$DISCOVERED_JSON" ]]; then
        chmod 0644 "$DISCOVERED_JSON" 2>/dev/null || true
    fi
    return 0
}

# Web host only: repeat the same discovery every 15 minutes, so a Proxmox host
# that appears later shows up in the web ("found on the network -> bind") by
# itself. Same probe as above: one TCP connect + one GET to :8006, no logins.
# --no-scan turns the timer off as well.
install_discovery_timer() {
    if [[ "${SCAN_CIDR:-}" == "disabled" ]]; then
        disable_unit_if_present proxmox-monitor-discover.timer
        return 0
    fi
    run install -D -m 0755 "$DISCOVER_SCRIPT" "$OPT_DIR/discover/discover.py"
    record file "$REAL_OPT/discover/discover.py"
    local net_arg=""
    [[ -n "${SCAN_CIDR:-}" ]] && net_arg=" --scan-net $SCAN_CIDR"
    write_text "$UNIT_DIR/proxmox-monitor-discover.service" <<EOF
[Unit]
Description=Proxmox Monitor: look for Proxmox hosts on the local network
After=network-online.target

[Service]
Type=oneshot
UMask=0022
# Exit 2 = nothing found / nothing to scan: not a failure.
SuccessExitStatus=2
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
ExecStart=/bin/sh -c 'PM_LOCAL_IP="\$\$(hostname -I)" exec /usr/bin/python3 /opt/proxmox-monitor/discover/discover.py --out /var/lib/proxmox-monitor/discovered.json$net_arg >/dev/null'
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=120s
EOF
    write_text "$UNIT_DIR/proxmox-monitor-discover.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor host discovery every 15 minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=15min
RandomizedDelaySec=60
AccuracySec=1min

[Install]
WantedBy=timers.target
EOF
    record unit proxmox-monitor-discover.service
    record timer proxmox-monitor-discover.timer
    run systemctl daemon-reload
    run systemctl enable --now proxmox-monitor-discover.timer
}

# Answer "how do I connect the other hosts?" when no cluster was found.
print_agent_hint() {
    local web_ip="$1" has_cluster="$2"
    if [[ "$has_cluster" == "1" ]]; then
        return 0
    fi
    log "Другие хосты: Хосты → Добавить (в вебе), затем install.sh agent --web $web_ip --code <код>"
}
