#!/usr/bin/env bash
# Host-side installation: dirs, collector, watchdog, NAS collector, systemd units. No apt/GRUB/kernel/modules/networking.

write_text() {
    local path="$1"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ write %s\n' "$path"
        cat >/dev/null
        return 0
    fi
    mkdir -p "$(dirname "$path")"
    cat >"$path"
}

make_dirs() {
    local d
    for d in "$OPT_DIR" "$OPT_DIR/collector" "$OPT_DIR/agent" "$OPT_DIR/nas" "$OPT_DIR/watchdog" \
             "$ETC_DIR" "$VAR_DIR" "$LOG_DIR"; do
        if [[ "$DRY_RUN" == "1" ]]; then
            printf '+ mkdir -p %s\n' "$d"
        else
            mkdir -p "$d"
        fi
    done
    if [[ "$DRY_RUN" != "1" ]]; then
        chmod 0755 "$OPT_DIR" "$OPT_DIR/collector" "$OPT_DIR/agent" "$OPT_DIR/nas" "$OPT_DIR/watchdog" 2>/dev/null || true
        # The host data dir is bind-mounted read-only into the CT: the mapped
        # root-owned files must stay traversable/readable there.
        chmod 0755 "$VAR_DIR" "$LOG_DIR" 2>/dev/null || true
        chmod 0750 "$ETC_DIR" 2>/dev/null || true
    fi
    record dir "$REAL_OPT"
    record dir "$REAL_ETC"
    record dir "$REAL_VAR"
    record dir "$REAL_LOG"
}

install_collector() {
    run install -m 0755 "$COLLECTOR_SRC" "$OPT_DIR/collector/hm_collect.py"
    record file "$REAL_OPT/collector/hm_collect.py"
    local snap_src
    snap_src="$(dirname "$COLLECTOR_SRC")/hm_snapshot.py"
    if [[ -f "$snap_src" ]]; then
        run install -m 0644 "$snap_src" "$OPT_DIR/collector/hm_snapshot.py"
        record file "$REAL_OPT/collector/hm_snapshot.py"
    else
        warn "hm_snapshot.py not found next to the collector; snapshot tasks disabled"
    fi
    apply_snapshot_mark

    write_text "$UNIT_DIR/proxmox-monitor-collect.service" <<'EOF'
[Unit]
Description=Proxmox Monitor host collector (read-only)
After=network.target

[Service]
Type=oneshot
UMask=0022
ExecStart=/usr/bin/python3 /opt/proxmox-monitor/collector/hm_collect.py --out /var/lib/proxmox-monitor/status.json --history /var/lib/proxmox-monitor/history.json --raw-state /var/lib/proxmox-monitor/.raw_state.json
# mkstemp creates 0600; the unprivileged CT reads these through a ro mount.
ExecStartPost=/bin/sh -c 'chmod 0644 /var/lib/proxmox-monitor/status.json /var/lib/proxmox-monitor/history.json 2>/dev/null || true'
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=170s
TimeoutStopSec=5s
EOF

    write_text "$UNIT_DIR/proxmox-monitor-collect.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor host collector every 2 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=2min
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF
    record unit proxmox-monitor-collect.service
    record timer proxmox-monitor-collect.timer
}

# Owner decision (--allow-snapshots / --no-snapshots, kept in install.conf):
# a root-only marker file. Without it hm_snapshot.py ignores every task.
apply_snapshot_mark() {
    local mark="$ETC_DIR/allow-snapshots"
    if [[ "${ALLOW_SNAPSHOTS:-0}" == "1" ]]; then
        if [[ "$DRY_RUN" == "1" ]]; then
            printf '+ write %s (0600 root): snapshots allowed\n' "$mark"
        else
            mkdir -p "$ETC_DIR"
            printf 'snapshots allowed by the owner (installer --allow-snapshots)\n' >"$mark"
            chown root:root "$mark" 2>/dev/null || true
            chmod 0600 "$mark"
        fi
        record file "$REAL_ETC/allow-snapshots"
        log "snapshots: ALLOWED (the web may create pm-* snapshots and delete only pm-YYYYMMDD-HHMMSS ones, on every guest of this host)"
    else
        if [[ "$DRY_RUN" == "1" ]]; then
            printf '+ rm -f %s\n' "$mark"
        else
            rm -f "$mark"
        fi
        log "snapshots: off (use --allow-snapshots to enable)"
    fi
}

# Host with the web (NAS mode): snapshot requests from the web arrive as
# snap-<16hex>.json through the same writable request queue as SMART tests.
install_snapshot_path() {
    write_text "$UNIT_DIR/proxmox-monitor-snap.service" <<'EOF'
[Unit]
Description=Proxmox Monitor snapshot task from the web (create pm-*, delete only pm-YYYYMMDD-HHMMSS; owner opt-in)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/proxmox-monitor/collector/hm_snapshot.py --requests-dir /var/lib/proxmox-monitor/nas-requests
TimeoutStartSec=960
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectControlGroups=yes
EOF
    write_text "$UNIT_DIR/proxmox-monitor-snap.path" <<'EOF'
[Unit]
Description=Proxmox Monitor: wait for a snapshot request

[Path]
PathExistsGlob=/var/lib/proxmox-monitor/nas-requests/snap-*
Unit=proxmox-monitor-snap.service
TriggerLimitIntervalSec=60
TriggerLimitBurst=10

[Install]
WantedBy=paths.target
EOF
    record unit proxmox-monitor-snap.service
    record path proxmox-monitor-snap.path
}

install_watchdog() {
    local dry="true"
    [[ "${WATCHDOG_LIVE:-0}" == "1" ]] && dry="false"
    run install -m 0755 "$WATCHDOG_SRC" "$OPT_DIR/watchdog/hm_watchdog.py"
    record file "$REAL_OPT/watchdog/hm_watchdog.py"

    local json="$ETC_DIR/watchdog.json"
    if [[ -f "$json" && "${WATCHDOG_LIVE_SET:-0}" != "1" ]]; then
        log "watchdog.json exists; preserving it (use --watchdog-live to change the mode)"
    elif [[ "$DRY_RUN" == "1" ]]; then
        printf '+ write %s (mode.dry_run=%s, rules=*:notify)\n' "$json" "$dry"
    else
        mkdir -p "$ETC_DIR"
        printf '{\n  "mode": {"dry_run": %s},\n  "rules": {"*": "notify"},\n  "ntfy": {}\n}\n' \
            "$dry" >"$json"
        chmod 0600 "$json"
    fi
    record file "$REAL_ETC/watchdog.json"

    write_text "$UNIT_DIR/proxmox-monitor-watchdog.service" <<'EOF'
[Unit]
Description=Proxmox Monitor watchdog (safe by default)
After=network.target

[Service]
Type=oneshot
# Not sandboxed on purpose: it runs pct/qm start, and a VM started by qm would inherit this unit's mount namespace.
# No status.json yet (first install before the collector ran): nothing to do,
# exit 0 so the unit is not left failed.
ExecStart=/bin/sh -c 'if [ ! -r /var/lib/proxmox-monitor/status.json ]; then echo "watchdog: no data yet (status.json missing)"; exit 0; fi; exec /usr/bin/python3 /opt/proxmox-monitor/watchdog/hm_watchdog.py --status /var/lib/proxmox-monitor/status.json --rules /etc/proxmox-monitor/watchdog.json --state /var/lib/proxmox-monitor/watchdog-state.json --log /var/log/proxmox-monitor/actions.log --pause /etc/proxmox-monitor/PAUSE'
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=120s
TimeoutStopSec=5s
EOF

    write_text "$UNIT_DIR/proxmox-monitor-watchdog.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor watchdog every minute

[Timer]
OnBootSec=5min
OnUnitActiveSec=1min
AccuracySec=10s

[Install]
WantedBy=timers.target
EOF
    record unit proxmox-monitor-watchdog.service
    record timer proxmox-monitor-watchdog.timer
}

install_nas() {
    local pools="$1"
    [[ "$HAVE_NAS_SRC" == "1" ]] || { warn "NAS collector sources not found; skipping NAS"; return 0; }

    run install -m 0755 "$NAS_DIR/nas_collector.py" "$OPT_DIR/nas/nas_collector.py"
    run install -m 0755 "$NAS_DIR/nas_discover.py" "$OPT_DIR/nas/nas_discover.py"
    record file "$REAL_OPT/nas/nas_collector.py"
    record file "$REAL_OPT/nas/nas_discover.py"

    if [[ "$DRY_RUN" != "1" ]]; then
        mkdir -p "$VAR_DIR/nas" "$VAR_DIR/nas-requests"
        # nas/ is exposed read-only to the unprivileged CT. The request queue is
        # created safe (0750) here; fix_nas_requests_owner then hands it to the
        # shifted pmmon ids with 0770 so the web can actually write requests.
        chmod 0755 "$VAR_DIR/nas" 2>/dev/null || true
        chmod 0750 "$VAR_DIR/nas-requests" 2>/dev/null || true
    fi
    record dir "$REAL_VAR/nas"
    record dir "$REAL_VAR/nas-requests"

    write_text "$UNIT_DIR/proxmox-monitor-nas.service" <<EOF
[Unit]
Description=Proxmox Monitor NAS collector (read-only)
After=zfs-import.target
Wants=zfs-import.target

[Service]
Type=oneshot
Environment=NAS_MONITOR_DATA=/var/lib/proxmox-monitor/nas
Environment=NAS_MONITOR_REQUESTS=/var/lib/proxmox-monitor/nas-requests
Environment=NAS_POOLS=$pools
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
ExecStart=/usr/bin/python3 /opt/proxmox-monitor/nas/nas_collector.py /var/lib/proxmox-monitor/nas/status.json
ExecStartPost=/bin/sh -c 'chmod 0644 /var/lib/proxmox-monitor/nas/status.json 2>/dev/null || true'
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=300
EOF

    write_text "$UNIT_DIR/proxmox-monitor-nas.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor NAS collector every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
AccuracySec=30s

[Install]
WantedBy=timers.target
EOF
    record unit proxmox-monitor-nas.service
    record timer proxmox-monitor-nas.timer

    if [[ "$HAS_SMARTCTL" == "1" && -f "$NAS_DIR/nas_smart_test.py" ]]; then
        run install -m 0755 "$NAS_DIR/nas_smart_test.py" "$OPT_DIR/nas/nas_smart_test.py"
        record file "$REAL_OPT/nas/nas_smart_test.py"
        write_text "$UNIT_DIR/proxmox-monitor-smart.service" <<'EOF'
[Unit]
Description=Proxmox Monitor SMART test on request (per disk or all disks)

[Service]
Type=oneshot
Environment=NAS_MONITOR_DATA=/var/lib/proxmox-monitor/nas
Environment=NAS_MONITOR_REQUESTS=/var/lib/proxmox-monitor/nas-requests
Environment=NAS_MONITOR_COLLECTOR_UNIT=proxmox-monitor-nas.service
ExecStart=/usr/bin/python3 /opt/proxmox-monitor/nas/nas_smart_test.py
TimeoutStartSec=300
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectControlGroups=yes
PrivateNetwork=yes
EOF
        # Every request file starts with "smart-": per-disk smart-<hash>.json from
        # the web and the legacy smart-test-all. The web writes .smart-*.tmp first,
        # so a half-written file never matches.
        write_text "$UNIT_DIR/proxmox-monitor-smart.path" <<'EOF'
[Unit]
Description=Proxmox Monitor: wait for a SMART test request

[Path]
PathExistsGlob=/var/lib/proxmox-monitor/nas-requests/smart-*
Unit=proxmox-monitor-smart.service
TriggerLimitIntervalSec=60
TriggerLimitBurst=10

[Install]
WantedBy=paths.target
EOF
        record unit proxmox-monitor-smart.service
        record path proxmox-monitor-smart.path
    else
        warn "smartctl not found: SMART tests disabled, installation continues"
        record note smartctl-missing
    fi
}

# Wait for the collector to produce the first status.json before the watchdog
# timer is enabled. The watchdog refuses to run without data; starting it first
# used to leave the unit failed on a fresh install.
wait_for_status_json() {
    local timeout="${1:-60}" i
    local file
    file="$(hpath /var/lib/proxmox-monitor/status.json)"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] wait for collector: %s\n' "$file" >&2
        return 0
    fi
    [[ -n "$PM_ROOT" ]] && timeout=1
    for (( i = 1; i <= timeout; i++ )); do
        [[ -r "$file" ]] && return 0
        sleep 1
    done
    warn "status.json was not produced within ${timeout}s; the watchdog stays idle until the collector writes it"
    return 0
}

enable_units() {
    local units=()
    units+=(proxmox-monitor-collect.timer)
    [[ "${NAS_ENABLED:-0}" == "1" ]] && units+=(proxmox-monitor-nas.timer)
    [[ "$HAS_SMARTCTL" == "1" && "${NAS_ENABLED:-0}" == "1" ]] && units+=(proxmox-monitor-smart.path)
    [[ "${NAS_ENABLED:-0}" == "1" ]] && units+=(proxmox-monitor-snap.path)

    run systemctl daemon-reload
    local u
    for u in "${units[@]}"; do
        run systemctl enable --now "$u"
    done
}

enable_watchdog_unit() {
    run systemctl enable --now proxmox-monitor-watchdog.timer
}

enable_collector_only() {
    run systemctl daemon-reload
    run systemctl enable --now proxmox-monitor-collect.timer
}

# Agent-only: send the latest status.json to the web. The web replies with
# ok/error. Only with --allow-snapshots (root marker) the reply may carry
# snapshot tasks, which hm_snapshot.py validates and runs (create pm-*, delete
# only pm-YYYYMMDD-HHMMSS; any guest of this host).
# TimeoutStartSec covers a snapshot of a large guest.
install_agent_sender() {
    local src="$INSTALLER_LIB/agent_sender.py"
    [[ -f "$src" ]] || die "agent_sender.py not found next to the installer"
    run install -m 0755 "$src" "$OPT_DIR/agent/hm_agent.py"
    record file "$REAL_OPT/agent/hm_agent.py"

    local tls_arg=""
    [[ "$(agent_scheme)" == "https" ]] && tls_arg=" --cafile $REAL_WEB_CERT"
    write_text "$UNIT_DIR/proxmox-monitor-agent.service" <<EOF
[Unit]
Description=Proxmox Monitor status sender (host -> web)
After=network.target proxmox-monitor-collect.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/proxmox-monitor/agent/hm_agent.py --url $(agent_ingest_url) --status /var/lib/proxmox-monitor/status.json --token-file /etc/proxmox-monitor/agent.token$tls_arg
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=960
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectControlGroups=yes
EOF

    write_text "$UNIT_DIR/proxmox-monitor-agent.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor status sender every 2 minutes

[Timer]
OnBootSec=4min
OnUnitActiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
EOF
    record unit proxmox-monitor-agent.service
    record timer proxmox-monitor-agent.timer
}

enable_agent_units() {
    run systemctl daemon-reload
    run systemctl enable --now proxmox-monitor-collect.timer
    run systemctl enable --now proxmox-monitor-agent.timer
}

disable_unit_if_present() {
    local unit="$1"
    [[ -f "$UNIT_DIR/$unit" ]] || return 0
    run_optional systemctl disable --now "$unit"
}

# Turning NAS off on a re-run must stop previously enabled NAS timers.
disable_nas_units() {
    disable_unit_if_present proxmox-monitor-nas.timer
    disable_unit_if_present proxmox-monitor-smart.path
    disable_unit_if_present proxmox-monitor-smart.service
    disable_unit_if_present proxmox-monitor-snap.path
}

install_host_stack() {
    make_dirs
    install_collector
    install_watchdog
    if [[ "${NAS_ENABLED:-0}" == "1" ]]; then
        install_nas "$NAS_POOLS"
        install_snapshot_path
        # pmmon already exists (created by setup_ct_stack); give the host request
        # queue its shifted ids so the unprivileged web can write into it.
        fix_nas_requests_owner "$CTID"
    else
        disable_nas_units
    fi
    if [[ "$HAS_SMARTCTL" != "1" ]]; then
        disable_unit_if_present proxmox-monitor-smart.path
        disable_unit_if_present proxmox-monitor-smart.service
    fi
    enable_units
    # Produce the first status.json/history.json immediately, and only then let
    # the watchdog timer start: otherwise it races the very first collection.
    run_optional systemctl start proxmox-monitor-collect.service
    wait_for_status_json 60
    if [[ "${NAS_ENABLED:-0}" == "1" ]]; then
        run_optional systemctl start proxmox-monitor-nas.service
    fi
    enable_watchdog_unit
}
