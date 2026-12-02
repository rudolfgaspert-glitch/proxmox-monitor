#!/usr/bin/env bash
# The web port must only be reachable from private networks. When the Proxmox
# firewall is already enabled, add a per-CT rule. Never enable the host firewall
# ourselves: if it is off, only warn (SECURITY.md section 2).

firewall_enabled() {
    local out
    out="$(probe pve-firewall status 2>/dev/null)" || return 1
    printf '%s' "$out" | awk -F': *' 'tolower($1) == "status" {print tolower($2)}' \
        | grep -Eq '^(enabled|running)(/|$)'
}

fw_file() {
    printf '%s/%s.fw' "$FIREWALL_DIR" "$1"
}

fw_prev_file() {
    printf '%s/firewall-%s.enable' "$VAR_DIR" "$1"
}

configure_firewall() {
    local id="$1" file prev prev_file
    file="$(fw_file "$id")"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '[dry-run probe] pve-firewall status\n'
        printf '+ python3 firewall_rule.py %s %s (only if the firewall is enabled)\n' "$file" "$PORT"
        return 0
    fi
    if ! have pve-firewall; then
        warn "pve-firewall not found; no firewall rule was added"
        return 0
    fi
    if ! firewall_enabled; then
        warn "Proxmox firewall is NOT enabled; not enabling it. Keep port $PORT on the LAN or use a VPN."
        return 0
    fi
    prev_file="$(fw_prev_file "$id")"
    if [[ ! -f "$prev_file" ]]; then
        prev="absent"
        if [[ -f "$file" ]]; then
            prev="$(sed -n 's/^[[:space:]]*enable:[[:space:]]*//p' "$file" | head -n 1)"
            prev="${prev:-absent}"
        fi
        printf '%s\n' "$prev" >"$prev_file"
        chmod 0600 "$prev_file"
        record file "$REAL_VAR/firewall-$id.enable"
    fi
    mkdir -p "$FIREWALL_DIR" 2>/dev/null || true
    python3 "$INSTALLER_LIB/firewall_rule.py" "$file" "$PORT" \
        || { warn "could not write $file; add the firewall rule manually"; return 0; }
    record fwrule "$id"
    log "firewall: CT $id port $PORT allowed from 10/8, 172.16/12, 192.168/16"
}

remove_firewall_rules() {
    local id="$1" file prev prev_file
    file="$(fw_file "$id")"
    [[ -f "$file" ]] || return 0
    prev_file="$(fw_prev_file "$id")"
    prev="absent"
    [[ -f "$prev_file" ]] && prev="$(head -n 1 "$prev_file")"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ python3 firewall_rule.py %s <port> --remove --restore-enable %s\n' "$file" "$prev"
        return 0
    fi
    python3 "$INSTALLER_LIB/firewall_rule.py" "$file" "${PORT:-8090}" --remove \
        --restore-enable "$prev" \
        || warn "could not remove the proxmox-monitor rules from $file"
    rm -f "$prev_file"
}
