#!/usr/bin/env bash
# Inside-container setup: packages, unprivileged user, web app, venv, service.

export CT_WEB_DIR=/opt/proxmox-monitor-web
export CT_VAR_DIR=/var/lib/proxmox-monitor
export CT_WEB_DATA=/var/lib/proxmox-monitor-web
export CT_ETC_DIR=/etc/proxmox-monitor
export CT_TLS_DIR=/etc/proxmox-monitor/tls

ct_run() {
    local id="$1"
    shift
    run pct exec "$id" -- "$@"
}

ct_apt_install() {
    local id="$1"
    ct_run "$id" env LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive apt-get update
    ct_run "$id" env LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive \
        apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip ca-certificates snmp openssl
}

# Older installs lack net-snmp client tools or openssl; add them once (CT only, no recommends).
ct_ensure_snmp_tools() {
    local id="$1"
    if [[ "$DRY_RUN" != "1" ]] && pct exec "$id" -- test -x /usr/bin/snmpget >/dev/null 2>&1 \
        && pct exec "$id" -- test -x /usr/bin/openssl >/dev/null 2>&1; then
        return 0
    fi
    ct_run "$id" env LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive apt-get update
    ct_run "$id" env LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive \
        apt-get install -y --no-install-recommends snmp openssl
}

# Self-signed certificate for the web (HTTPS). Made once and kept on update:
# agents pin its fingerprint. Key 0640 root:pmmon (gunicorn runs as pmmon).
ct_ensure_tls() {
    local id="$1" ip san
    if [[ "$DRY_RUN" != "1" ]] && pct exec "$id" -- test -s "$CT_TLS_DIR/cert.pem" >/dev/null 2>&1; then
        log "web certificate exists; keeping it (agents pin its fingerprint)"
        return 0
    fi
    ip="$(ct_ip "$id")"
    san="IP:127.0.0.1"
    [[ "$ip" =~ ^[0-9.]+$ ]] && san="IP:$ip,$san"
    ct_run "$id" install -d -o root -g pmmon -m 0750 "$CT_TLS_DIR"
    # находка №6 (installer): ключ создаётся под umask 077 — до явного chmod
    # ключ не существует в открытом режиме (был 0644 по умолчанию)
    ct_run "$id" sh -c "umask 077; exec openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj /CN=proxmox-monitor -addext 'subjectAltName=$san' -keyout '$CT_TLS_DIR/key.pem' -out '$CT_TLS_DIR/cert.pem'"
    ct_run "$id" chown root:pmmon "$CT_TLS_DIR/key.pem" "$CT_TLS_DIR/cert.pem"
    ct_run "$id" chmod 0640 "$CT_TLS_DIR/key.pem"
    ct_run "$id" chmod 0644 "$CT_TLS_DIR/cert.pem"
    record ctdir "$id" "$CT_TLS_DIR"
}

# SHA-256 of the web certificate: printed for "install.sh agent --fp".
ct_tls_fingerprint() {
    local id="$1"
    [[ "$DRY_RUN" == "1" ]] && { printf '<fingerprint>'; return 0; }
    pct exec "$id" -- openssl x509 -in "$CT_TLS_DIR/cert.pem" -outform DER 2>/dev/null \
        | sha256sum | awk '{print $1}'
}

ct_create_user() {
    local id="$1"
    if [[ "$DRY_RUN" == "1" ]] || ! pct exec "$id" -- id -u pmmon >/dev/null 2>&1; then
        ct_run "$id" useradd --system --create-home \
            --home-dir "$CT_WEB_DIR" --shell /usr/sbin/nologin pmmon
    fi
    ct_run "$id" install -d -o pmmon -g pmmon -m 0750 "$CT_VAR_DIR" "$CT_WEB_DATA"
}

# Copy a local directory into the CT using tar + `pct push` (no shell pipeline).
ct_push_dir() {
    local id="$1" src="$2" dst="$3" tmp remote
    # Create destination directory first to avoid "No such file or directory"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- install -d -m 0755 %s\n' "$id" "$dst"
        printf '+ tar -C %s -czf <tmp> .\n' "$src"
        printf '+ pct push %s <tmp> /tmp/pm-push.tar.gz\n' "$id"
        printf '+ pct exec %s -- tar -xzf /tmp/pm-push.tar.gz --no-same-owner --no-same-permissions -C %s\n' "$id" "$dst"
        return 0
    fi
    tmp="$(mktemp "${TMPDIR:-/tmp}/pm-push.XXXXXX")"
    # Права из источника не переносим: архив с Windows или из контейнера может
    # нести 0666/0777. В архиве — root и u=rwX,go=rX, при распаковке — тоже.
    tar -C "$src" --exclude=.venv --exclude=__pycache__ --exclude='*.pyc' \
        --owner=0 --group=0 --numeric-owner --mode='u=rwX,go=rX' \
        -czf "$tmp" . || { rm -f "$tmp"; die "cannot archive $src"; }
    remote="/tmp/pm-push.tar.gz"
    run pct push "$id" "$tmp" "$remote" || { rm -f "$tmp"; die "pct push failed"; }
    ct_run "$id" mkdir -p "$dst"
    ct_run "$id" tar -xzf "$remote" --no-same-owner --no-same-permissions -C "$dst"
    ct_run "$id" rm -f "$remote"
    rm -f "$tmp"
}

ct_write_file() {
    local id="$1" dst="$2" tmp
    # `pct push` does not create parent directories: make them first or it
    # fails with "failed to create file: No such file or directory".
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- install -d -m 0755 %s\n' "$id" "$(dirname "$dst")"
        printf '+ pct push %s <generated> %s\n' "$id" "$dst"
        cat >/dev/null
        return 0
    fi
    tmp="$(mktemp "${TMPDIR:-/tmp}/pm-file.XXXXXX")"
    cat >"$tmp"
    ct_run "$id" install -d -m 0755 "$(dirname "$dst")"
    run pct push "$id" "$tmp" "$dst" || { rm -f "$tmp"; die "pct push failed"; }
    rm -f "$tmp"
}

web_entry_point() {
    if [[ -f "$WEBAPP_SRC/core/app.py" ]]; then
        printf 'core.app:app'
    elif [[ -f "$WEBAPP_SRC/app.py" ]]; then
        printf 'app:app'
    else
        die "cannot find a WSGI entry point in $WEBAPP_SRC"
    fi
}

ct_make_venv() {
    local id="$1"
    ct_run "$id" python3 -m venv "$CT_WEB_DIR/.venv"
    # Only the pinned, hashed set from requirements.txt: no pip upgrade and no
    # unpinned fallback (supply chain).
    [[ -f "$WEBAPP_SRC/requirements.txt" ]] \
        || die "webapp has no requirements.txt; refusing to install unpinned packages"
    ct_run "$id" "$CT_WEB_DIR/.venv/bin/pip" install --no-cache-dir --require-hashes \
        -r "$CT_WEB_DIR/requirements.txt"
}

# The container needs no remote shell (the web is the only service). Debian
# images may ship sshd; stop and mask it on install and on every update.
ct_disable_ssh() {
    local id="$1"
    run_optional pct exec "$id" -- systemctl mask --now ssh.service ssh.socket
}

ct_config_exists() {
    local id="$1"
    [[ "$DRY_RUN" == "1" ]] && return 1
    pct exec "$id" -- test -f "$CT_ETC_DIR/config.json" >/dev/null 2>&1
}

ct_write_config() {
    local id="$1" key
    key="${LOCAL_HOST_KEY:-$(local_host_key)}"
    LOCAL_HOST_KEY="$key"
    if ct_config_exists "$id"; then
        log "config.json exists; preserving it"
        return 0
    fi
    # pct push does not create /etc/proxmox-monitor; the real install failed here.
    # ct_write_file will create the parent directory via its own install -d call.
    # находка №2 (installer): HOST_NAME/HOST_IP — данные хоста, их нельзя
    # интерполировать в JSON сырым текстом. JSON собирает python3 (json.dumps)
    # на хосте: значения передаются аргументами, экранирование делает json.
    local nas_enabled="${NAS_ENABLED:-0}"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- python3 -c <json.dumps> %s\n' "$id" "$CT_ETC_DIR/config.json"
        printf '+ pct push %s <generated> %s\n' "$id" "$CT_ETC_DIR/config.json"
        return 0
    fi
    local cfg
    cfg="$(PM_CFG_STATE="$CT_VAR_DIR" PM_CFG_DATA="$CT_WEB_DATA" PM_CFG_KEY="$key" \
        PM_CFG_IP="${HOST_IP:-}" PM_CFG_TITLE="${HOST_NAME:-}" PM_CFG_NAS="$nas_enabled" \
        PM_CFG_ALERTS="$CT_WEB_DATA/alerts.json" \
        python3 - <<'PY'
import json, os
nas = os.environ["PM_CFG_NAS"] == "1"
data = {
    "app": {
        "state_dir": os.environ["PM_CFG_STATE"],
        "auth_file": os.environ["PM_CFG_STATE"] + "/auth.json",
        "secure_cookie": False,
    },
    "hosts": {
        "data_root": os.environ["PM_CFG_DATA"],
        "stale_seconds": 180,
        "items": [{"key": os.environ["PM_CFG_KEY"],
                   "ip": os.environ["PM_CFG_IP"],
                   "title": os.environ["PM_CFG_TITLE"]}],
    },
    "nas": {
        "status_json": "/var/lib/proxmox-monitor-web/nas/status.json" if nas else "",
        "smart_state": "/srv/local-var/nas/smart_test.json" if nas else "",
        "requests_dir": "/srv/nas-requests" if nas else "",
        "shares_root": "/srv/nas" if nas else "",
        "alerts_file": os.environ["PM_CFG_ALERTS"] if nas else "",
        "stale_seconds": 900,
    },
}
print(json.dumps(data, ensure_ascii=False, indent=2))
PY
    )" || die "cannot build config.json"
    ct_write_file "$id" "$CT_ETC_DIR/config.json" <<EOF
$cfg
EOF
    ct_run "$id" chown root:pmmon "$CT_ETC_DIR/config.json"
    ct_run "$id" chmod 0640 "$CT_ETC_DIR/config.json"
    record ctfile "$id" "$CT_ETC_DIR/config.json"
}

# Point the web at the host's own read-only data (mounted at /srv/local-var).
# No SSH, no key: the CT can only read these files.
ct_link_local_host() {
    local id="$1" key dir
    key="${LOCAL_HOST_KEY:-$(local_host_key)}"
    LOCAL_HOST_KEY="$key"
    dir="$CT_WEB_DATA/$key"
    ct_run "$id" mkdir -p "$dir"
    ct_run "$id" rm -f "$dir/status.json" "$dir/history.json"
    ct_run "$id" ln -sfn /srv/local-var/status.json "$dir/status.json"
    ct_run "$id" ln -sfn /srv/local-var/history.json "$dir/history.json"
    if [[ "${NAS_ENABLED:-0}" == "1" ]]; then
        ct_run "$id" mkdir -p "$CT_WEB_DATA/nas"
        ct_run "$id" rm -f "$CT_WEB_DATA/nas/status.json"
        ct_run "$id" ln -sfn /srv/local-var/nas/status.json "$CT_WEB_DATA/nas/status.json"
    fi
}

ct_write_service() {
    local id="$1"
    local entry rw_extra=""
    entry="$(web_entry_point)"
    # The only writable host mount: SMART and snapshot requests (web -> host).
    # ProtectSystem=strict makes it read-only unless listed here; "-" = skip if absent.
    [[ "${NAS_ENABLED:-0}" == "1" ]] && rw_extra=" -/srv/nas-requests"
    ct_write_file "$id" "/etc/systemd/system/proxmox-monitor-web.service" <<EOF
[Unit]
Description=Proxmox Monitor Web
After=network.target

[Service]
Type=simple
User=pmmon
Group=pmmon
WorkingDirectory=$CT_WEB_DIR
Environment=PROXMOX_MONITOR_CONFIG=$CT_ETC_DIR/config.json
Environment=HOST_MONITOR_DATA=$CT_WEB_DATA
Environment=HOST_MONITOR_STATE_DIR=$CT_VAR_DIR
Environment=HOST_MONITOR_PASSWORD_FILE=$CT_VAR_DIR/auth.json
Environment=PROXMOX_MONITOR_TLS=1
Environment=PROXMOX_MONITOR_TLS_CERT=$CT_TLS_DIR/cert.pem
ExecStart=$CT_WEB_DIR/.venv/bin/gunicorn --workers 2 --timeout 60 --bind 0.0.0.0:$PORT --certfile $CT_TLS_DIR/cert.pem --keyfile $CT_TLS_DIR/key.pem $entry
Restart=on-failure
RestartSec=10
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
ReadWritePaths=$CT_VAR_DIR $CT_WEB_DATA$rw_extra
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
EOF
    record ctunit "$id" proxmox-monitor-web.service
}

# Alerts (NAS and hosts) are checked from inside the CT every 5 minutes; the same
# run stores the 5-minute history for the host/guest charts. Only the web talks
# to ntfy/Telegram; the hosts are untouched.
ct_write_alert_timer() {
    local id="$1"
    ct_write_file "$id" "/etc/systemd/system/proxmox-monitor-alerts.service" <<EOF
[Unit]
Description=Proxmox Monitor NAS alert check
After=proxmox-monitor-web.service

[Service]
Type=oneshot
User=pmmon
Group=pmmon
WorkingDirectory=$CT_WEB_DIR
Environment=PROXMOX_MONITOR_CONFIG=$CT_ETC_DIR/config.json
Environment=PROXMOX_MONITOR_PORT=${PORT:-8090}
Environment=PROXMOX_MONITOR_TLS=1
Environment=PROXMOX_MONITOR_TLS_CERT=$CT_TLS_DIR/cert.pem
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
ReadWritePaths=$CT_VAR_DIR $CT_WEB_DATA
CapabilityBoundingSet=
ExecStart=$CT_WEB_DIR/.venv/bin/python $CT_WEB_DIR/run.py check-alerts
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=120
EOF
    ct_write_file "$id" "/etc/systemd/system/proxmox-monitor-alerts.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor NAS alert check every 5 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
AccuracySec=30s

[Install]
WantedBy=timers.target
EOF
    record ctunit "$id" proxmox-monitor-alerts.service
    record ctunit "$id" proxmox-monitor-alerts.timer
}

# External NAS (Synology, QNAP, any SNMP agent) are polled from inside the CT
# every 5 minutes. The list and the 0600 secrets are written by the web; without
# any NAS the run exits at once. Hosts are untouched.
ct_write_snmp_timer() {
    local id="$1"
    ct_write_file "$id" "/etc/systemd/system/proxmox-monitor-snmp.service" <<EOF
[Unit]
Description=Proxmox Monitor external NAS poll (SNMP)
After=network-online.target

[Service]
Type=oneshot
User=pmmon
Group=pmmon
ExecStart=/usr/bin/python3 $CT_WEB_DIR/collectors/snmp_collect.py --state-dir $CT_VAR_DIR
Nice=10
TimeoutStartSec=240
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
ReadWritePaths=$CT_VAR_DIR
CapabilityBoundingSet=
EOF
    ct_write_file "$id" "/etc/systemd/system/proxmox-monitor-snmp.timer" <<'EOF'
[Unit]
Description=Proxmox Monitor external NAS poll every 5 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
AccuracySec=30s

[Install]
WantedBy=timers.target
EOF
    record ctunit "$id" proxmox-monitor-snmp.service
    record ctunit "$id" proxmox-monitor-snmp.timer
}

ct_fix_permissions() {
    local id="$1"
    # Код веба принадлежит root и только читается pmmon: даже взломанный веб не
    # подменит свой код. Писать pmmon может только в каталоги данных.
    ct_run "$id" chown -R root:root "$CT_WEB_DIR"
    ct_run "$id" chmod -R u=rwX,go=rX "$CT_WEB_DIR"
    ct_run "$id" chown -R pmmon:pmmon "$CT_WEB_DATA" "$CT_VAR_DIR"
    ct_run "$id" chmod 0750 "$CT_VAR_DIR" "$CT_WEB_DATA"
}

ct_enable_service() {
    local id="$1"
    ct_run "$id" systemctl daemon-reload
    ct_run "$id" systemctl enable --now proxmox-monitor-web.service
    ct_run "$id" systemctl restart proxmox-monitor-web.service
    ct_run "$id" systemctl enable --now proxmox-monitor-alerts.timer
    ct_run "$id" systemctl enable --now proxmox-monitor-snmp.timer
}

# alerts.json is the web's own notification config/state; it lives inside the CT
# and must stay unreadable to anyone but pmmon (it can hold bot tokens).
ct_prepare_alerts_file() {
    local id="$1"
    [[ "${NAS_ENABLED:-0}" == "1" ]] || return 0
    ct_run "$id" install -d -o pmmon -g pmmon -m 0750 "$CT_WEB_DATA"
    if [[ "$DRY_RUN" != "1" ]]; then
        ct_write_file "$id" "$CT_WEB_DATA/alerts.json" <<'EOF'
{"channel": "off", "warnings": true, "lang": "ru"}
EOF
    fi
    ct_run "$id" chown pmmon:pmmon "$CT_WEB_DATA/alerts.json"
    ct_run "$id" chmod 0600 "$CT_WEB_DATA/alerts.json"
}

# Update an older config.json: fill only keys that are absent or empty. Owner
# values are never overwritten. Returns without rewriting when nothing is missing.
ct_update_nas_config() {
    local id="$1" config updated rc tmp
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- cat %s (fill missing NAS keys)\n' \
            "$id" "$CT_ETC_DIR/config.json" >&2
        return 0
    fi
    if ! config="$(pct exec "$id" -- cat "$CT_ETC_DIR/config.json" 2>/dev/null)"; then
        warn "cannot read $CT_ETC_DIR/config.json in CT $id; NAS settings not checked"
        return 0
    fi

    updated="$(printf '%s' "$config" | python3 -c '
import json, sys
data = json.load(sys.stdin)
nas = data.get("nas")
if not isinstance(nas, dict):
    nas = {}
    data["nas"] = nas
defaults = {
    "smart_state": "/srv/local-var/nas/smart_test.json",
    "requests_dir": "/srv/nas-requests",
    "alerts_file": "/var/lib/proxmox-monitor-web/alerts.json",
    "status_json": "/var/lib/proxmox-monitor-web/nas/status.json",
    "shares_root": "/srv/nas",
}
changed = False
for key, value in defaults.items():
    if not nas.get(key):
        nas[key] = value
        changed = True
if not changed:
    sys.exit(3)
json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
')"
    rc=$?
    if (( rc == 3 )); then
        log "config.json NAS settings already present, skipping"
        return 0
    fi
    if (( rc != 0 )); then
        die "cannot parse $CT_ETC_DIR/config.json in CT $id"
    fi

    tmp="$(mktemp "${TMPDIR:-/tmp}/pm-config.XXXXXX")"
    printf '%s\n' "$updated" >"$tmp"
    if ! ct_write_file "$id" "$CT_ETC_DIR/config.json" <"$tmp"; then
        rm -f "$tmp"
        die "cannot write $CT_ETC_DIR/config.json in CT $id"
    fi
    rm -f "$tmp"
    # Same ownership and mode as a clean install (see ct_write_config).
    ct_run "$id" chown root:pmmon "$CT_ETC_DIR/config.json"
    ct_run "$id" chmod 0640 "$CT_ETC_DIR/config.json"
    log "config.json updated with NAS settings"
}

# Update config.json and the nas-requests mount independently: a filled config
# must not hide a missing mount, and vice versa. pct set/start failures abort.
ct_update_config() {
    local id="$1"
    [[ "${NAS_ENABLED:-0}" == "1" ]] || return 0
    ct_update_nas_config "$id"
    ensure_nas_requests_mount "$id"
}

# The web app has no default password: the first login needs a one-time setup
# code. Gunicorn does not print it, so the installer generates and prints it.
ct_generate_setup_code() {
    local id="$1" code py
    py="import sys; sys.path.insert(0, '$CT_WEB_DIR'); from core import auth, config; auth.configure(config.auth_file(), config.state_dir()); print('' if auth.has_credentials() else auth.ensure_setup_code())"

    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ pct exec %s -- runuser -u pmmon -- env PROXMOX_MONITOR_CONFIG=%s %s/.venv/bin/python -c <setup-code>\n' \
            "$id" "$CT_ETC_DIR/config.json" "$CT_WEB_DIR"
        return 0
    fi

    if ! code="$(pct exec "$id" -- runuser -u pmmon -- \
        env "PROXMOX_MONITOR_CONFIG=$CT_ETC_DIR/config.json" \
        "$CT_WEB_DIR/.venv/bin/python" -c "$py" 2>/dev/null)"; then
        warn "could not generate the first-login setup code; check the web app logs"
        return 0
    fi
    code="$(printf '%s' "$code" | tail -n 1 | tr -d '[:space:]')"
    if [[ -n "$code" ]]; then
        PM_SETUP_CODE="$code"
        export PM_SETUP_CODE
        printf 'SETUP CODE: %s\n' "$code"
    else
        printf 'SETUP: password already configured, no new code\n'
    fi
}

setup_ct_stack() {
    local id="$1"
    ct_apt_install "$id"
    ct_create_user "$id"
    ct_push_dir "$id" "$WEBAPP_SRC" "$CT_WEB_DIR"
    ct_make_venv "$id"
    ct_disable_ssh "$id"
    ct_prepare_alerts_file "$id"
    ct_write_config "$id"
    ct_link_local_host "$id"
    ct_ensure_tls "$id"
    ct_write_service "$id"
    ct_write_alert_timer "$id"
    ct_write_snmp_timer "$id"
    ct_fix_permissions "$id"
    ct_enable_service "$id"
    ct_generate_setup_code "$id"

    record ctdir "$id" "$CT_WEB_DIR"
    record ctdir "$id" "$CT_ETC_DIR"
    record ctdir "$id" "$CT_VAR_DIR"
    record ctdir "$id" "$CT_WEB_DATA"
}
