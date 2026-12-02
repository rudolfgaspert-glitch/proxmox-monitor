#!/usr/bin/env bash
# Agent binding: exchange a one-time code for this host's token.
#
# Web contract (src/webapp/core/api.py):
#   POST <base>/api/bind  {"code": "..."}
#   -> {"ok": true, "host_key": "...", "token": "..."}
# The token is stored on the host in /etc/proxmox-monitor/agent.token, 600 root.
# The web keeps only a SHA-256 hash and never talks back to the host.

# HTTPS once the web certificate is pinned (install/update with --fp); a host
# bound to an older web without HTTPS keeps http until it is updated with --fp.
agent_scheme() {
    if [[ -s "$WEB_CERT" || -n "$WEB_FP" ]]; then printf 'https'; else printf 'http'; fi
}

# The agent sends its token and status to the web: https with a pinned
# certificate (--fp) is required; http only with an explicit --insecure-http.
agent_require_secure() {
    if [[ "$(agent_scheme)" == "https" ]]; then
        INSECURE_HTTP=0
        return 0
    fi
    if [[ "${INSECURE_HTTP:-0}" == "1" ]]; then
        warn "INSECURE: using plain http to $WEB_IP (--insecure-http); token and status can be read on the network"
        return 0
    fi
    die "refusing plain http to the web: pass --fp <sha256 shown under Hosts -> Add> (or --insecure-http to accept the risk)"
}

agent_base_url() {
    printf '%s://%s:%s' "$(agent_scheme)" "$WEB_IP" "${PORT:-8090}"
}

# Fetch the web certificate and keep it only if its SHA-256 matches --fp.
# The fetch itself trusts nothing; the fingerprint from the web page does.
agent_pin_cert() {
    [[ -n "$WEB_FP" ]] || return 0
    local pem got tmp
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ fetch certificate of %s:%s, check sha256 = %s\n' "$WEB_IP" "${PORT:-8090}" "$WEB_FP"
        printf '+ write %s (644 root)\n' "$WEB_CERT"
        record file "$REAL_WEB_CERT"
        return 0
    fi
    if [[ -n "${PM_TEST_WEB_CERT:-}" ]]; then
        pem="$(cat "$PM_TEST_WEB_CERT")" || die "cannot read PM_TEST_WEB_CERT"
    else
        pem="$(python3 "$INSTALLER_LIB/fetch_cert.py" "$WEB_IP" "${PORT:-8090}")" \
            || die "cannot fetch the web certificate from $WEB_IP:${PORT:-8090} (is the web on HTTPS?)"
    fi
    got="$(printf '%s\n' "$pem" | python3 -c 'import hashlib,ssl,sys; print(hashlib.sha256(ssl.PEM_cert_to_DER_cert(sys.stdin.read())).hexdigest())')" \
        || die "the web returned an unreadable certificate"
    [[ "$got" == "$WEB_FP" ]] || die "web certificate fingerprint mismatch: expected $WEB_FP, got $got. Not sending the token."
    mkdir -p "$ETC_DIR"
    tmp="$WEB_CERT.tmp"
    printf '%s\n' "$pem" >"$tmp" && chmod 0644 "$tmp" && mv -f "$tmp" "$WEB_CERT"
    record file "$REAL_WEB_CERT"
    log "web certificate pinned (sha256 ${WEB_FP:0:16}…)"
}

agent_ingest_url() {
    printf '%s/api/ingest' "$(agent_base_url)"
}

agent_bind_url() {
    printf '%s/api/bind' "$(agent_base_url)"
}

agent_have_token() {
    [[ -s "$AGENT_TOKEN" ]]
}

# Calls /api/bind and sets AGENT_KEY / AGENT_SECRET on success.
agent_bind_code() {
    local code="$1" url resp parsed
    [[ -n "$code" ]] || { warn "no bind code supplied"; return 1; }
    have curl || { warn "curl is required to bind this host"; return 1; }
    url="$(agent_bind_url)"
    local tls=()
    [[ "$(agent_scheme)" == "https" ]] && tls=(--cacert "$WEB_CERT")
    # No -f and stderr merged: the web's error message (or curl's) is shown.
    resp="$(curl -sS --max-time 15 ${tls[@]+"${tls[@]}"} \
        -H 'Content-Type: application/json' \
        --data "{\"code\":\"$code\"}" "$url" 2>&1)" \
        || { warn "bind request failed: $(printf '%s' "$resp" | tr -cd '[:print:]' | cut -c1-200)"; return 1; }
    [[ -n "$resp" ]] || { warn "bind: empty answer from the web"; return 1; }
    parsed="$(printf '%s' "$resp" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    data = {}
if not isinstance(data, dict):
    data = {}
print(str(data.get("host_key") or "") + "\t" + str(data.get("token") or ""))
' 2>/dev/null)" || return 1
    AGENT_KEY="${parsed%%$'\t'*}"
    AGENT_SECRET="${parsed#*$'\t'}"
    if [[ -z "$AGENT_KEY" || -z "$AGENT_SECRET" ]]; then
        warn "bind refused by the web: $(printf '%s' "$resp" | tr -cd '[:print:]' | cut -c1-200)"
        return 1
    fi
    [[ "$AGENT_KEY" =~ ^[a-z0-9][a-z0-9_-]{0,31}$ ]] \
        || { warn "bind response has an invalid host key"; return 1; }
    [[ "$AGENT_SECRET" =~ ^[A-Za-z0-9_-]{32,128}$ ]] \
        || { warn "bind response has an invalid token"; return 1; }
    printf '%s\n' "$AGENT_KEY"
}

write_agent_token() {
    [[ -n "$AGENT_SECRET" ]] || die "internal error: empty agent token"
    if [[ "$DRY_RUN" == "1" ]]; then
        printf '+ install -d -m 0750 %s\n' "$ETC_DIR"
        printf '+ write %s (600 root, token redacted)\n' "$AGENT_TOKEN"
        record file "$REAL_AGENT_TOKEN"
        return 0
    fi
    mkdir -p "$ETC_DIR"
    chmod 0750 "$ETC_DIR" 2>/dev/null || true
    ( umask 077; printf '%s\n' "$AGENT_SECRET" >"$AGENT_TOKEN" )
    chmod 0600 "$AGENT_TOKEN"
    record file "$REAL_AGENT_TOKEN"
}
