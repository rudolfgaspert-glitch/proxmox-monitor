#!/usr/bin/env bash
# Shared logging for test stubs. All invocations land in $STUB_LOG.
log_cmd() {
    local line
    line="CMD $(basename "$0") $*"
    printf '%s\n' "$line" >>"${STUB_LOG:-/dev/null}"
}
stub_state() {
    local dir="${STUB_STATE:-/tmp/pm-stub-state}"
    mkdir -p "$dir"
    printf '%s' "$dir"
}
