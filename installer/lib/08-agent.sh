#!/usr/bin/env bash
# Agent installation on an additional Proxmox host: collector + HTTP sender.
# No web app, no apt changes on the host, no SSH keys.
# The watchdog is installed in dry-run mode by default (--watchdog-live to act).

agent_install_or_update() {
    local mode="${1:-install}"
    require_root
    detect_host_identity
    load_install_conf
    resolve_agent_sources

    export PM_ROLE=agent
    PORT="${PORT:-${PM_PORT:-8090}}"

    agent_require_secure
    agent_pin_cert
    if [[ -n "$PAIR_CODE" ]]; then
        log "binding this host to $(agent_base_url) ..."
        agent_bind_code "$PAIR_CODE" || die "cannot exchange the bind code; check --web/--port and the code, and that this host IP is the one entered on the web page Хосты → Добавить хост (IP хоста на странице Добавить хост)"
        write_agent_token
        LOCAL_HOST_KEY="$AGENT_KEY"
        log "host bound as $LOCAL_HOST_KEY"
    elif agent_have_token; then
        log "agent token already present; keeping it (no new code needed)"
        LOCAL_HOST_KEY="${LOCAL_HOST_KEY:-${PM_HOST_KEY:-$HOST_NAME}}"
    else
        die "agent install needs --code <one-time-code from Hosts -> Add>"
    fi
    export LOCAL_HOST_KEY

    make_dirs
    install_collector
    install_watchdog
    install_agent_sender
    enable_agent_units
    enable_watchdog_unit
    write_install_conf

    log "agent $mode complete on $HOST_NAME"
    log "collector writes $REAL_VAR/status.json every 2 minutes"
    log "sender posts it to $(agent_ingest_url) as host $LOCAL_HOST_KEY"
}
