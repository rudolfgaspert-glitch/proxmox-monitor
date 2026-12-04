#!/usr/bin/env bash
# Command line parsing for install.sh.

export SUBCMD="host"
export SCAN_CIDR=""
export CTID=""
export STORAGE=""
export BRIDGE=""
export CT_IP_ARG=""
export CT_GW=""
export CT_IP_OVERRIDE=""
export PORT=""
export ASSUME_YES=0
export SOURCE_DIR="${PM_SRC_DIR:-}"
export TEMPLATE=""
export NAS_MODE="auto"            # auto | yes | no
export NAS_MODE_SET=0
export NAS_POOLS=""
export NAS_DATASETS=""
export WATCHDOG_LIVE=0
export WATCHDOG_LIVE_SET=0
export ALLOW_SNAPSHOTS=0
export ALLOW_SNAPSHOTS_SET=0
export WEB_IP=""
export PAIR_CODE=""
export WEB_FP=""
export INSECURE_HTTP=0
export AGENT_KEY=""
export AGENT_SECRET=""
export LOCAL_HOST_KEY=""
export DESTROY_CT=0
export KEEP_DATA=0
export SHOW_HELP=0

usage() {
    cat <<EOF
$PM_NAME installer $PM_VERSION

Usage:
  install.sh [host] [options]      install web container + host collector
  install.sh agent --web <CT-IP>   install collector + status sender on another host
  install.sh update [options]      update code in CT and on the host
  install.sh scan [options]        scan network for Proxmox hosts (dry-run)
  install.sh reset-setup-code      print a new first-login code (host)
  uninstall.sh [options]           remove everything recorded in installed.list

Options:
  --ctid N            container id (default: auto, 200)
  --storage NAME      storage for the CT disk (default: local-lvm)
  --bridge NAME       network bridge (default: vmbr0)
  --ip dhcp|CIDR      container address (default: dhcp)
  --gw IP             gateway for a static address (default: .1 of the subnet)
  --port N            web port (default: 8090)
  --source DIR        unpacked source tree (or PM_SRC_DIR)
  --template FILE     Debian 13 template name (default: newest debian-13)
  --nas | --no-nas    enable/disable NAS collection when ZFS is present
  --pool NAME         ZFS pool to expose read-only (repeatable, space separated)
  --datasets "A B"    datasets to bind-mount into the CT (default: pool root)
  --watchdog-live     switch the watchdog out of dry-run (owner decision)
  --allow-snapshots   let the web create/delete snapshots on this host
                      (creates pm-<time>; deletes only pm-YYYYMMDD-HHMMSS, on every
                      guest of the host; owner decision)
  --no-snapshots      turn that off again (default: off)
  --yes               non-interactive, accept defaults
  --dry-run           print every command, execute nothing
  -h, --help          this help

Agent options:
  --web IP            web container address (required for 'agent')
  --insecure-http     agent only: allow plain http to the web (token and status are
                      readable on the network; default: refused without --fp)
  --fp SHA256         web certificate fingerprint shown under Hosts -> Add (HTTPS pinning)
  --code CODE         one-time bind code from "Hosts -> Add" (required on install)
  --port N            web port (default: 8090, or the value from install.conf)

Discovery options:
  --scan-net CIDR     network CIDR to scan (default: auto; max /22, must be private)
  --no-scan           disable network scanning

Uninstall options (uninstall.sh):
  --destroy-ct        also destroy the container (separate explicit consent)
  --keep-data         keep /var/lib/proxmox-monitor and /var/log/proxmox-monitor
  --yes               non-interactive
  --dry-run           print every command, execute nothing
EOF
}

# находка №5 (installer): опция с обязательным значением — если значения нет,
# die вместо пустой строки и бесконечного цикла shift 2
_need_value() {
    [[ $# -ge 2 && -n "${2:-}" ]] || die "option $1 requires a value"
}

parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            host|agent|update|uninstall|scan|reset-setup-code) SUBCMD="$1"; shift ;;
            --ctid)        _need_value "$@"; CTID="$2"; shift 2 ;;
            --storage)     _need_value "$@"; STORAGE="$2"; shift 2 ;;
            --bridge)      _need_value "$@"; BRIDGE="$2"; shift 2 ;;
            --ip)          _need_value "$@"; CT_IP_ARG="$2"; shift 2 ;;
            --gw)          _need_value "$@"; CT_GW="$2"; shift 2 ;;
            --port)        _need_value "$@"; PORT="$2"; shift 2 ;;
            --source)      _need_value "$@"; SOURCE_DIR="$2"; shift 2 ;;
            --template)    _need_value "$@"; TEMPLATE="$2"; shift 2 ;;
            --nas)         NAS_MODE="yes"; NAS_MODE_SET=1; shift ;;
            --no-nas)      NAS_MODE="no"; NAS_MODE_SET=1; shift ;;
            --pool)        _need_value "$@"; NAS_POOLS="${NAS_POOLS} ${2:-}"; shift 2 ;;
            --datasets)    _need_value "$@"; NAS_DATASETS="${2:-}"; shift 2 ;;
            --watchdog-live) WATCHDOG_LIVE=1; WATCHDOG_LIVE_SET=1; shift ;;
            --allow-snapshots) ALLOW_SNAPSHOTS=1; ALLOW_SNAPSHOTS_SET=1; shift ;;
            --no-snapshots)    ALLOW_SNAPSHOTS=0; ALLOW_SNAPSHOTS_SET=1; shift ;;
            --web)         _need_value "$@"; WEB_IP="$2"; shift 2 ;;
            --code)        _need_value "$@"; PAIR_CODE="$2"; shift 2 ;;
            --fp)          _need_value "$@"; WEB_FP="$2"; shift 2 ;;
            --insecure-http) INSECURE_HTTP=1; shift ;;
            --ct-ip)       _need_value "$@"; CT_IP_OVERRIDE="$2"; shift 2 ;;
            --scan-net)    _need_value "$@"; SCAN_CIDR="$2"; shift 2 ;;
            --no-scan)     SCAN_CIDR="disabled"; shift ;;
            --destroy-ct)  DESTROY_CT=1; shift ;;
            --keep-data)   KEEP_DATA=1; shift ;;
            --yes|-y)      ASSUME_YES=1; shift ;;
            --dry-run)     export DRY_RUN=1; shift ;;
            -h|--help)     SHOW_HELP=1; shift ;;
            *) die "unknown argument: $1 (try --help)" ;;
        esac
    done
    NAS_POOLS="${NAS_POOLS# }"
    validate_args
}

validate_args() {
    if [[ -n "$PORT" ]]; then
        [[ "$PORT" =~ ^[0-9]+$ ]] || die "--port must be a number"
        (( PORT >= 1 && PORT <= 65535 )) || die "--port out of range"
    fi
    if [[ -n "$CTID" ]] && ! [[ "$CTID" =~ ^[0-9]+$ ]]; then
        die "--ctid must be a number"
    fi
    # находка №1 (installer): имя пула уходит в Environment= юнита NAS и в
    # argv pct set --mpN — проверяем тот же набор символов, что PORT/CTID
    if [[ -n "$NAS_POOLS" ]]; then
        local p
        for p in $NAS_POOLS; do
            [[ "$p" =~ ^[A-Za-z0-9._/-]+$ ]] \
                || die "--pool must match ^[A-Za-z0-9._/-]+\$ (got: $p)"
        done
    fi
    if [[ -n "$NAS_DATASETS" ]]; then
        local d
        for d in $NAS_DATASETS; do
            [[ "$d" =~ ^[A-Za-z0-9._/-]+$ ]] \
                || die "--datasets entries must match ^[A-Za-z0-9._/-]+\$ (got: $d)"
        done
    fi
    if [[ -n "$CT_IP_ARG" && "$CT_IP_ARG" != "dhcp" ]]; then
        [[ "$CT_IP_ARG" =~ ^[0-9.]+/[0-9]+$ ]] \
            || die "--ip must be 'dhcp' or a CIDR like 192.168.1.50/24"
    fi
    if [[ -n "$WEB_FP" ]]; then
        WEB_FP="$(printf '%s' "$WEB_FP" | tr -d ':' | tr 'A-F' 'a-f')"
        [[ "$WEB_FP" =~ ^[0-9a-f]{64}$ ]] || die "--fp must be a SHA-256 fingerprint (64 hex digits)"
    fi
    if [[ "$SUBCMD" == "agent" ]]; then
        [[ -n "$WEB_IP" ]] || die "agent requires --web <web-container-ip>"
        [[ "$WEB_IP" =~ ^[0-9.]+$ ]] || die "--web must be an IPv4 address"
        if [[ -n "$PAIR_CODE" ]]; then
            [[ "$PAIR_CODE" =~ ^[A-Za-z0-9_-]{4,128}$ ]] \
                || die "--code looks invalid (expected the one-time code from Hosts -> Add)"
        fi
    fi
}
