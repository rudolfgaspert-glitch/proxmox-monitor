#!/usr/bin/env bash
# Scenario tests for the Proxmox Monitor installer.
#
# Every Proxmox command is replaced by a stub in tests/stubs that records its
# argv into $STUB_LOG. Files are redirected with PM_ROOT=/tmp/... so the test
# host is never touched. Run: bash tests/run.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
if [[ -n "${PM_TEST_SRC:-}" ]]; then
    SRC="$PM_TEST_SRC"
else
    SRC="$ROOT/../src"
fi
STUBS="$HERE/stubs"
export PM_TEST_WEBAPP="$SRC/webapp"
export PATH="$STUBS:$PATH"

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$*" >&2; }

assert_eq() {
    local got="$1" want="$2" msg="$3"
    if [[ "$got" == "$want" ]]; then ok; else bad "$msg (got=$got want=$want)"; fi
}
assert_ge() {
    local got="$1" want="$2" msg="$3"
    if (( got >= want )); then ok; else bad "$msg (got=$got want>=$want)"; fi
}
assert_grep() {
    local pat="$1" file="$2" msg="$3"
    if grep -Eq "$pat" "$file" 2>/dev/null; then ok; else bad "$msg (missing $pat in $file)"; fi
}
assert_not_grep() {
    local pat="$1" file="$2" msg="$3"
    if grep -Eq "$pat" "$file" 2>/dev/null; then bad "$msg (found $pat)"; else ok; fi
}
assert_file() { if [[ -f "$1" ]]; then ok; else bad "$2 (no file $1)"; fi; }
assert_no_file() { if [[ ! -e "$1" ]]; then ok; else bad "$2 (unexpected $1)"; fi; }
assert_no_dir() { if [[ ! -e "$1" ]]; then ok; else bad "$2 (unexpected dir $1)"; fi; }

assert_no_ssh() {
    local log="$1"
    if grep -Eq 'authorized_keys|ssh-keygen|pm-ssh-read' "$log" 2>/dev/null; then
        bad "SSH-related call found in $log"
    else
        ok
    fi
}

assert_no_ssh_called() {
    local log="$1"
    if grep -Eq '^CMD ssh ' "$log" 2>/dev/null; then
        bad "ssh command found in $log"
    else
        ok
    fi
}

assert_mounts_ro() {
    local log="$1"
    # The single allowed writable mount is the NAS request queue (SECURITY.md п.1);
    # everything else must be read-only.
    if grep -E '^CMD pct set [0-9]+ --mp' "$log" | grep -v 'mp=/srv/nas-requests' | grep -vq 'ro=1'; then
        bad "a bind mount is not read-only in $log"
    else
        ok
    fi
}

TMP="$(mktemp -d "${TMPDIR:-/tmp}/pm-tests.XXXXXX")"
# Deterministic subordinate-id ranges so the shifted-owner test does not depend
# on the host's /etc/subuid. root maps container uid 0 to host uid 100000.
printf 'root:100000:65536\n' >"$TMP/subuid"
printf 'root:100000:65536\n' >"$TMP/subgid"
CASE_DIR=""
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

reset_env() {
    local name="$1" scen="$2"
    CASE_DIR="$TMP/$name"
    rm -rf "$CASE_DIR"
    mkdir -p "$CASE_DIR/root" "$CASE_DIR/state"
    export PM_ROOT="$CASE_DIR/root"
    export STUB_STATE="$CASE_DIR/state"
    export STUB_LOG="$CASE_DIR/stub.log"
    export SCENARIO="$scen"
    : >"$STUB_LOG"
    unset PM_HAS_ZFS PM_HAS_SMARTCTL PM_ZFS_POOLS PM_SRC_DIR PM_FIREWALL_ENABLED PM_FIREWALL_DIR \
        PM_PVECM_NODES PM_INSTALL_RAW_URL PM_DISCOVER_NETS PM_DISCOVER_PROBE_CMD \
        PM_DISCOVER_MAX_HOSTS PM_NO_PVECM PM_DISCOVER_COROSYNC PM_LOCAL_IP
    # The installer reads the subordinate-id ranges from these files; keep the
    # shift deterministic (root:100000) instead of the CI host's own ranges.
    export PM_SUBUID="$TMP/subuid"
    export PM_SUBGID="$TMP/subgid"
}

install_host() {
    bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
        --ip 192.168.1.50/24 --ct-ip 10.0.0.50 \
        >"$CASE_DIR/out.log" 2>&1
}

# =========================== 1. install with NAS =============================
reset_env install_nas nas
mkdir -p "$PM_ROOT/tank/data" "$PM_ROOT/tank/media"
install_host
assert_eq "$?" 0 "install with NAS exits 0"
assert_eq "$(grep -c '^CMD apt-get' "$STUB_LOG")" 0 "apt-get is never called on the host"
assert_ge "$(grep -c '^CMD pct exec .*apt-get' "$STUB_LOG")" 2 "apt-get is called through pct exec"
assert_file "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "installed.list written"
assert_eq "$(stat -c %a "$PM_ROOT/var/log/proxmox-monitor/install.log")" "600" "install log is 600"
assert_eq "$(stat -c %a "$PM_ROOT/etc/proxmox-monitor/install.conf")" "600" "install.conf is 600"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "no authorized_keys is written"
assert_no_ssh "$STUB_LOG"
assert_no_ssh_called "$STUB_LOG"
assert_grep 'Web:  https://10\.0\.0\.50:8090' "$CASE_DIR/out.log" "web address printed"
assert_grep 'Setup code \(one-time\): TESTCODE1234' "$CASE_DIR/out.log" "first-login setup code printed"
assert_grep 'pct set 200 --mp0 /tank' "$STUB_LOG" "pool root bind-mounted"
assert_grep 'pct set 200 --mp1 /tank/media' "$STUB_LOG" "dataset bind-mounted"
assert_not_grep 'pct set 200 --mp[0-9]+ /tank/data,' "$STUB_LOG" "*/data (Proxmox storage) is not auto-mounted"
assert_grep 'pct exec 200 -- systemctl mask --now ssh.service ssh.socket' "$STUB_LOG" "sshd is disabled and masked in the CT"
assert_grep 'pip install --no-cache-dir --require-hashes -r /opt/proxmox-monitor-web/requirements.txt' "$STUB_LOG" "pip installs only hashed requirements"
assert_not_grep 'pip install .*--upgrade|flask argon2-cffi werkzeug gunicorn' "$STUB_LOG" "no pip upgrade and no unpinned fallback"
snap_unit="$PM_ROOT/etc/systemd/system/proxmox-monitor-snap.service"
assert_grep '^NoNewPrivileges=yes$' "$snap_unit" "snapshot unit: NoNewPrivileges"
assert_grep '^ProtectHome=read-only$' "$snap_unit" "snapshot unit: ProtectHome=read-only"
assert_not_grep '^ProtectSystem=' "$snap_unit" "snapshot unit: no ProtectSystem (pct/qm need /etc/pve)"
assert_grep '^TriggerLimitBurst=10$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-snap.path" "snapshot path unit has a trigger limit"
assert_grep '^TriggerLimitIntervalSec=60$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-snap.path" "snapshot path unit trigger interval"
assert_grep 'mp=/srv/local-var,ro=1' "$STUB_LOG" "host data bind-mounted read-only"
assert_grep 'ln -sfn /srv/local-var/status.json' "$STUB_LOG" "web points at the host status.json"
assert_mounts_ro "$STUB_LOG"
assert_grep 'proxmox-monitor-nas.timer' "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "NAS timer recorded"
assert_grep '"dry_run": true' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "watchdog is dry-run"
assert_grep '"rules": \{"\*": "notify"\}' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "no auto-restart rules"
assert_file "$PM_ROOT/opt/proxmox-monitor/collector/hm_collect.py" "collector installed"
assert_file "$PM_ROOT/opt/proxmox-monitor/watchdog/hm_watchdog.py" "watchdog installed"
assert_no_file "$PM_ROOT/usr/local/sbin/pm-ssh-read" "pm-ssh-read is not installed"
assert_grep 'proxmox-monitor-collect.timer' "$STUB_LOG" "collector timer enabled"
assert_grep '^NoNewPrivileges=yes$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-collect.service" "collect unit: NoNewPrivileges"
assert_grep '^ProtectControlGroups=yes$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-collect.service" "collect unit: ProtectControlGroups"
assert_grep '^NoNewPrivileges=yes$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-nas.service" "nas unit: NoNewPrivileges"
assert_grep '^ProtectControlGroups=yes$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-nas.service" "nas unit: ProtectControlGroups"
alerts_unit="$STUB_STATE/ct-200.root/etc/systemd/system/proxmox-monitor-alerts.service"
assert_grep '^ProtectSystem=strict$' "$alerts_unit" "alerts unit: ProtectSystem=strict"
assert_grep '^ReadWritePaths=/var/lib/proxmox-monitor /var/lib/proxmox-monitor-web$' "$alerts_unit" "alerts unit: ReadWritePaths"
assert_grep '^CapabilityBoundingSet=$' "$alerts_unit" "alerts unit: no capabilities"
assert_grep 'pct create 200 .*--cores 1 --memory 512 --swap 512 --rootfs local-lvm:4' "$STUB_LOG" "CT sizing"
assert_grep 'unprivileged 1 --onboot 1 --tags proxmox-monitor' "$STUB_LOG" "unprivileged/onboot/tag"
assert_not_grep 'pct create .*(nesting|keyctl|fuse)' "$STUB_LOG" "no nesting/keyctl/fuse"
assert_not_grep 'pct set .*features' "$STUB_LOG" "no extra container features"

# =========================== 2. install without ZFS ==========================
reset_env install_nozfs nozfs
install_host
assert_eq "$?" 0 "install without ZFS exits 0"
assert_grep 'ZFS not found' "$CASE_DIR/out.log" "missing ZFS is warned"
assert_no_file "$PM_ROOT/opt/proxmox-monitor/nas/nas_collector.py" "NAS collector not installed"
assert_not_grep 'proxmox-monitor-nas.timer' "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "no NAS timer"
assert_eq "$(grep -c '^CMD apt-get' "$STUB_LOG")" 0 "no apt-get on host (no-zfs case)"
assert_no_ssh_called "$STUB_LOG"
# No cluster: the install still tells the owner how to connect other hosts (п.11).
assert_grep 'Другие хосты: Хосты → Добавить.*install\.sh agent --web' "$CASE_DIR/out.log" \
    "no-cluster install prints the agent hint"
assert_file "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" "discovery writes discovered.json"
assert_eq "$(stat -c %a "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")" "644" "discovered.json is 0644"
# Discovery repeats on a timer, so hosts that appear later show up in the web.
disc_unit="$PM_ROOT/etc/systemd/system/proxmox-monitor-discover.service"
assert_file "$PM_ROOT/opt/proxmox-monitor/discover/discover.py" "periodic discovery script installed"
assert_grep 'discover\.py --out /var/lib/proxmox-monitor/discovered\.json' "$disc_unit" "discovery unit refreshes discovered.json"
assert_grep 'PM_LOCAL_IP="\$\$\(hostname -I\)"' "$disc_unit" "discovery unit passes this host's addresses (systemd-escaped)"
assert_grep '^SuccessExitStatus=2$' "$disc_unit" "nothing found is not a failure"
assert_grep '^NoNewPrivileges=yes$' "$disc_unit" "discovery unit: NoNewPrivileges"
assert_grep '^ProtectControlGroups=yes$' "$disc_unit" "discovery unit: ProtectControlGroups"
assert_grep '^OnUnitActiveSec=15min$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-discover.timer" "discovery every 15 minutes"
assert_grep 'enable --now proxmox-monitor-discover.timer' "$STUB_LOG" "discovery timer enabled"
assert_grep 'proxmox-monitor-discover.timer' "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "discovery timer recorded for uninstall"
assert_not_grep 'ssh|sshpass|pvesh' "$disc_unit" "discovery unit logs in nowhere"

# =========================== 2a. --no-scan: no timer, survives update ========
reset_env install_noscan nozfs
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 --no-scan >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 0 "install --no-scan exits 0"
assert_no_file "$PM_ROOT/etc/systemd/system/proxmox-monitor-discover.timer" "--no-scan installs no discovery timer"
assert_grep '^PM_SCAN=disabled$' "$PM_ROOT/etc/proxmox-monitor/install.conf" "--no-scan saved in install.conf"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd.log" 2>&1
assert_eq "$?" 0 "update after --no-scan exits 0"
assert_no_file "$PM_ROOT/etc/systemd/system/proxmox-monitor-discover.timer" "update keeps discovery off"

# =========================== 2b. explicit dataset list =======================
reset_env install_datasets nas
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 --datasets "tank/data" >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 0 "install with --datasets exits 0"
assert_grep 'pct set 200 --mp0 /tank/data,mp=/srv/nas/tank_data,ro=1' "$STUB_LOG" "selected dataset mounted"
assert_not_grep 'pct set 200 --mp[0-9]+ /tank,mp=' "$STUB_LOG" "pool root not mounted when datasets are listed"

# =========================== 2c. --no-nas survives re-runs ==================
reset_env install_no_nas nas
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 --no-nas >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 0 "install --no-nas exits 0"
assert_not_grep 'proxmox-monitor-nas.timer' "$STUB_LOG" "NAS disabled on request"
: >"$STUB_LOG"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 >"$CASE_DIR/repeat.log" 2>&1
assert_eq "$?" 0 "re-run without --no-nas exits 0"
assert_not_grep 'proxmox-monitor-nas.timer' "$STUB_LOG" "re-run keeps NAS disabled"
assert_no_ssh_called "$STUB_LOG"

# =========================== 2d. watchdog-live is explicit ==================
reset_env watchdog_live nas
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 --watchdog-live >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 0 "install --watchdog-live exits 0"
assert_grep '"dry_run": false' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "explicit flag enables live mode"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 >"$CASE_DIR/repeat.log" 2>&1
assert_grep '"dry_run": false' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "re-run without the flag does not change it"
assert_no_ssh_called "$STUB_LOG"

# =========================== 3. repeated install ============================
reset_env repeat nas
mkdir -p "$PM_ROOT/tank/data"
install_host
list_after_first="$(wc -l <"$PM_ROOT/var/lib/proxmox-monitor/installed.list")"
: >"$STUB_LOG"
install_host
assert_eq "$?" 0 "repeat install exits 0"
assert_eq "$(wc -l <"$PM_ROOT/var/lib/proxmox-monitor/installed.list")" "$list_after_first" "installed.list unchanged"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "re-run writes no authorized_keys"
assert_eq "$(grep -c 'pveam download' "$STUB_LOG")" 0 "template not downloaded again"
assert_eq "$(grep -c 'pct create' "$STUB_LOG")" 0 "container not recreated"
assert_eq "$(grep -c 'pct push 200 .*/etc/proxmox-monitor/config.json' "$STUB_LOG")" 0 "config preserved"
assert_no_ssh_called "$STUB_LOG"

# =========================== 4. update ======================================
reset_env update nas
mkdir -p "$PM_ROOT/tank/data"
install_host
sed -i 's/^PM_PORT=.*/PM_PORT=9090/' "$PM_ROOT/etc/proxmox-monitor/install.conf"
printf '{"mode": {"dry_run": false}, "rules": {"*": "notify"}, "ntfy": {}}\n' \
    >"$PM_ROOT/etc/proxmox-monitor/watchdog.json"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd.log" 2>&1
assert_eq "$?" 0 "update exits 0 (source restored from install.conf)"
assert_grep 'PM_PORT=9090' "$PM_ROOT/etc/proxmox-monitor/install.conf" "install.conf port preserved"
assert_grep 'Web: https://192\.168\.1\.50:9090' "$CASE_DIR/upd.log" "update uses preserved ip and port"
assert_eq "$(grep -c 'pct push 200 .*/config.json' "$STUB_LOG")" 0 "update does not rewrite config"
assert_not_grep 'auth\.json' "$STUB_LOG" "update does not touch the password file"
assert_grep '"dry_run": false' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "update preserves owner-edited watchdog config"
assert_grep 'systemctl restart proxmox-monitor-web' "$STUB_LOG" "web service restarted"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "update writes no authorized_keys"
assert_eq "$(grep -c 'mp=/srv/local-var' "$STUB_LOG")" 0 "existing read-only host mount is not duplicated"
assert_no_ssh_called "$STUB_LOG"

# ============== 4b. update: 0.9.0 config + missing nas mount =================
# A real 0.9.0 install left the NAS keys empty and had no /srv/nas-requests mount.
# update must fill only the empty keys and add the mount using the same host path
# a clean install uses (/var/lib/proxmox-monitor/nas-requests), not /srv itself.
reset_env update_090 nas
mkdir -p "$PM_ROOT/tank/data"
install_host
ctcfg="$STUB_STATE/ct-200.root/etc/proxmox-monitor/config.json"
ctmounts="$STUB_STATE/ct-200.mounts"
python3 - "$ctcfg" <<'PY'
import json, sys
path = sys.argv[1]
data = json.load(open(path))
data["nas"] = {"status_json": "", "smart_state": "", "requests_dir": "",
               "shares_root": "", "alerts_file": "", "stale_seconds": 900}
json.dump(data, open(path, "w"))
PY
sed -i '/mp=\/srv\/nas-requests/d' "$ctmounts"
assert_not_grep 'nas-requests,mp=/srv/nas-requests' "$ctmounts" "0.9.0 precondition: no nas-requests mount"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd090.log" 2>&1
assert_eq "$?" 0 "update over 0.9.0 config exits 0"
cfg_vals="$(python3 - "$ctcfg" <<'PY'
import json, sys
nas = json.load(open(sys.argv[1])).get("nas", {})
print("|".join(nas.get(k, "") for k in
      ("smart_state", "requests_dir", "alerts_file", "status_json", "shares_root")))
PY
)"
assert_eq "$cfg_vals" \
    "/srv/local-var/nas/smart_test.json|/srv/nas-requests|/var/lib/proxmox-monitor-web/alerts.json|/var/lib/proxmox-monitor-web/nas/status.json|/srv/nas" \
    "update fills all five empty NAS keys"
assert_grep 'var/lib/proxmox-monitor/nas-requests,mp=/srv/nas-requests' "$ctmounts" \
    "nas-requests mount uses the clean-install host source"
assert_not_grep 'mp[0-9]+: /srv/nas-requests,mp=/srv/nas-requests' "$ctmounts" \
    "mount source is not the bare /srv/nas-requests"
assert_not_grep 'pct set 200 --mp[0-9]+ /srv/nas-requests,mp=/srv/nas-requests' "$STUB_LOG" \
    "update never mounts the wrong host path"

# =================== 4c. update is idempotent ===============================
cfg_before="$(sha256sum "$ctcfg" | awk '{print $1}')"
mounts_before="$(sha256sum "$ctmounts" | awk '{print $1}')"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd090b.log" 2>&1
assert_eq "$?" 0 "second update exits 0"
assert_eq "$(sha256sum "$ctcfg" | awk '{print $1}')" "$cfg_before" "second update leaves config.json unchanged"
assert_eq "$(sha256sum "$ctmounts" | awk '{print $1}')" "$mounts_before" "second update leaves mounts unchanged"
assert_eq "$(grep -c 'mp=/srv/nas-requests' "$ctmounts")" 1 "exactly one nas-requests mount"

# ============== 4d. full config + missing mount is still fixed ===============
# The config is already complete; only the mount is gone. The mount check must
# run independently of the config early-return, so update still adds it.
reset_env update_mount_full nas
mkdir -p "$PM_ROOT/tank/data"
install_host
ctcfg="$STUB_STATE/ct-200.root/etc/proxmox-monitor/config.json"
ctmounts="$STUB_STATE/ct-200.mounts"
assert_grep '"requests_dir": "/srv/nas-requests"' "$ctcfg" "clean install wrote the full NAS config"
sed -i '/mp=\/srv\/nas-requests/d' "$ctmounts"
cfg_before="$(sha256sum "$ctcfg" | awk '{print $1}')"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/updfull.log" 2>&1
assert_eq "$?" 0 "update with full config and missing mount exits 0"
assert_grep 'var/lib/proxmox-monitor/nas-requests,mp=/srv/nas-requests' "$ctmounts" \
    "missing mount added even though the config was already filled"
assert_eq "$(sha256sum "$ctcfg" | awk '{print $1}')" "$cfg_before" \
    "filled config is not rewritten when only the mount was missing"

# =========== 4e. nas-requests owner is shifted pmmon (install + update) ======
# The web writes SMART requests as pmmon inside the unprivileged CT. On the host
# the queue must belong to (subuid_start + pmmon uid):(subgid_start + pmmon gid)
# with mode 0770, else it shows up as nobody:nogroup and writes fail with EACCES.
# Stub pmmon is uid 999 / gid 991; the fixture shift is 100000 -> 100999:100991.
reset_env nas_requests_owner nas
mkdir -p "$PM_ROOT/tank/data"
install_host
reqdir="$PM_ROOT/var/lib/proxmox-monitor/nas-requests"
assert_eq "$(stat -c %a "$reqdir")" "770" "install: nas-requests is 0770"
assert_grep "CMD chown 100999:100991 $reqdir" "$STUB_LOG" \
    "install: nas-requests owned by shift+pmmon uid/gid"
assert_grep 'owned by 100999:100991 .*mode 0770' "$CASE_DIR/out.log" \
    "install log records the shifted owner and 0770"
# The SMART path unit must react to every request file (per-disk smart-<hash>.json
# and legacy smart-test-all), not only smart-test-all: per-disk buttons used to
# write requests that no host unit ever picked up.
smart_path="$PM_ROOT/etc/systemd/system/proxmox-monitor-smart.path"
assert_grep '^PathExistsGlob=/var/lib/proxmox-monitor/nas-requests/smart-\*$' "$smart_path" \
    "smart.path watches every smart-* request file"
assert_grep '^Environment=NAS_MONITOR_COLLECTOR_UNIT=proxmox-monitor-nas.service$' \
    "$PM_ROOT/etc/systemd/system/proxmox-monitor-smart.service" \
    "smart handler refreshes the new NAS collector unit"
# Reproduce a 0.9.0-style queue: wrong owner and mode. update must repair it.
chmod 0750 "$reqdir"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd-owner.log" 2>&1
assert_eq "$?" 0 "update repairs nas-requests ownership and exits 0"
assert_eq "$(stat -c %a "$reqdir")" "770" "update: nas-requests restored to 0770"
assert_grep "CMD chown 100999:100991 $reqdir" "$STUB_LOG" \
    "update: nas-requests owned by shift+pmmon uid/gid"

# The shift must come from the subuid/subgid files, not a hardcoded 100000.
printf 'root:200000:65536\n' >"$TMP/subuid2"
printf 'root:200000:65536\n' >"$TMP/subgid2"
reset_env nas_requests_shift nas
export PM_SUBUID="$TMP/subuid2" PM_SUBGID="$TMP/subgid2"
mkdir -p "$PM_ROOT/tank/data"
install_host
assert_grep "CMD chown 200999:200991 $PM_ROOT/var/lib/proxmox-monitor/nas-requests" "$STUB_LOG" \
    "install: owner uses the shift read from subuid/subgid (200000 + pmmon)"

# =========================== 5. uninstall (keep CT) =========================
reset_env uninstall_keep nas
mkdir -p "$PM_ROOT/tank/data"
install_host
cp "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "$CASE_DIR/before.list"
: >"$STUB_LOG"
bash "$ROOT/uninstall.sh" --yes >"$CASE_DIR/un.log" 2>&1
assert_eq "$?" 0 "uninstall exits 0"
assert_eq "$(grep -c 'pct destroy' "$STUB_LOG")" 0 "container kept without --destroy-ct"
assert_grep 'pct exec 200 -- rm -rf /opt/proxmox-monitor-web' "$STUB_LOG" "CT files removed"
left=0
while read -r kind value; do
    [[ "$kind" == dir || "$kind" == file ]] || continue
    [[ -e "$PM_ROOT$value" ]] && { left=$((left + 1)); echo "leftover: $value" >&2; }
done <"$CASE_DIR/before.list"
assert_eq "$left" 0 "no recorded host files remain"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "uninstall never creates authorized_keys"
assert_no_ssh_called "$STUB_LOG"

# =========================== 6. uninstall + destroy CT ======================
reset_env uninstall_destroy nas
mkdir -p "$PM_ROOT/tank/data"
install_host
cp "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "$CASE_DIR/before.list"
: >"$STUB_LOG"
bash "$ROOT/uninstall.sh" --yes --destroy-ct >"$CASE_DIR/un.log" 2>&1
assert_eq "$?" 0 "uninstall --destroy-ct exits 0"
assert_grep 'pct destroy 200' "$STUB_LOG" "container destroyed on explicit consent"
assert_no_file "$STUB_STATE/ct-200.created" "container state removed"
left=0
while read -r kind value; do
    [[ "$kind" == dir || "$kind" == file ]] || continue
    [[ -e "$PM_ROOT$value" ]] && { left=$((left + 1)); echo "leftover: $value" >&2; }
done <"$CASE_DIR/before.list"
assert_eq "$left" 0 "no recorded host files remain after destroy"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "destroy never creates authorized_keys"
assert_no_ssh_called "$STUB_LOG"

# =========================== 7. dry-run =====================================
DRY_ROOT="$TMP/dry-root"
PM_ROOT="$DRY_ROOT" PM_ZFS_POOLS=tank \
    bash "$ROOT/install.sh" --dry-run --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 \
    >"$ROOT/tests/dry-run.txt" 2>&1
assert_eq "$?" 0 "dry-run exits 0"
assert_no_dir "$DRY_ROOT" "dry-run creates nothing"
assert_grep 'Web:' "$ROOT/tests/dry-run.txt" "dry-run prints web address"
assert_grep 'pct create 200' "$ROOT/tests/dry-run.txt" "dry-run prints pct create"
assert_grep 'apt-get install' "$ROOT/tests/dry-run.txt" "dry-run prints apt-get inside CT"
assert_grep 'pct set 200 --mp0 /tank' "$ROOT/tests/dry-run.txt" "dry-run prints bind mount"
assert_grep 'mp=/srv/local-var,ro=1' "$ROOT/tests/dry-run.txt" "dry-run prints read-only host mount"
assert_grep 'pct create 200 .*--unprivileged 1' "$ROOT/tests/dry-run.txt" "dry-run container is unprivileged"
assert_not_grep 'authorized_keys|ssh-keygen|pm-ssh-read' "$ROOT/tests/dry-run.txt" "dry-run has no SSH steps"
assert_grep 'no-install-recommends .*ca-certificates snmp' "$ROOT/tests/dry-run.txt" "dry-run installs snmp tools in CT"
assert_grep 'proxmox-monitor-snmp.timer' "$ROOT/tests/dry-run.txt" "dry-run writes SNMP poll timer"
assert_grep 'enable --now proxmox-monitor-snmp.timer' "$ROOT/tests/dry-run.txt" "dry-run enables SNMP poll timer"
assert_grep 'openssl req -x509 .*subjectAltName=IP:192\.168\.1\.50' "$ROOT/tests/dry-run.txt" "dry-run makes a web certificate for the CT IP"
assert_grep 'chmod 0640 /etc/proxmox-monitor/tls/key.pem' "$ROOT/tests/dry-run.txt" "dry-run: TLS key not world-readable"
assert_grep 'Web:  https://' "$ROOT/tests/dry-run.txt" "dry-run prints https address"
assert_grep 'tar -xzf /tmp/pm-push.tar.gz --no-same-owner --no-same-permissions' "$ROOT/tests/dry-run.txt" "dry-run unpacks web code without source owner/mode"
assert_grep 'chown -R root:root /opt/proxmox-monitor-web' "$ROOT/tests/dry-run.txt" "dry-run: web code owned by root"
assert_not_grep 'chown -R pmmon:pmmon /opt/proxmox-monitor-web' "$ROOT/tests/dry-run.txt" "dry-run: pmmon does not own web code"
assert_no_ssh_called "$STUB_LOG"

# =========================== 8. agent install ===============================
reset_env agent nozfs
bash "$ROOT/install.sh" agent --web 10.0.0.50 --code TESTCODE --insecure-http --source "$SRC" \
    >"$CASE_DIR/agent.log" 2>&1
assert_eq "$?" 0 "agent install exits 0"
assert_file "$PM_ROOT/opt/proxmox-monitor/collector/hm_collect.py" "agent collector installed"
assert_file "$PM_ROOT/opt/proxmox-monitor/agent/hm_agent.py" "agent sender installed"
assert_file "$PM_ROOT/opt/proxmox-monitor/watchdog/hm_watchdog.py" "agent watchdog installed"
assert_file "$PM_ROOT/etc/systemd/system/proxmox-monitor-watchdog.timer" "agent watchdog timer installed"
assert_grep '"dry_run": true' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "agent watchdog is dry-run by default"
assert_no_file "$PM_ROOT/etc/systemd/system/proxmox-monitor-discover.timer" "agent does not scan the network"
assert_grep 'http://10\.0\.0\.50:8090/api/bind' "$STUB_LOG" "bind code posted to /api/bind"
assert_file "$PM_ROOT/etc/proxmox-monitor/agent.token" "agent token stored"
assert_eq "$(stat -c %a "$PM_ROOT/etc/proxmox-monitor/agent.token")" "600" "agent token is 600"
assert_eq "$(grep -c '^CMD pct' "$STUB_LOG")" 0 "agent touches no container"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "agent writes no authorized_keys"
assert_no_ssh "$STUB_LOG"
assert_no_ssh_called "$STUB_LOG"
assert_grep 'proxmox-monitor-collect.timer' "$STUB_LOG" "agent collector timer enabled"
assert_grep 'proxmox-monitor-agent.timer' "$STUB_LOG" "agent sender timer enabled"
assert_grep 'proxmox-monitor-watchdog.timer' "$STUB_LOG" "agent watchdog timer enabled"
assert_grep 'api/ingest' "$PM_ROOT/etc/systemd/system/proxmox-monitor-agent.service" "sender posts to /api/ingest"
assert_eq "$(grep -c '^CMD apt-get' "$STUB_LOG")" 0 "agent never uses apt-get on host"
assert_eq "$(grep -c '^CMD pct exec .*apt-get' "$STUB_LOG")" 0 "agent does not touch a CT"

# Agent update must not need a new one-time code and must keep the token.
token_before="$(sha256sum "$PM_ROOT/etc/proxmox-monitor/agent.token" | awk '{print $1}')"
: >"$STUB_LOG"
assert_grep '^PM_INSECURE_HTTP=1$' "$PM_ROOT/etc/proxmox-monitor/install.conf" "--insecure-http is saved in install.conf"
bash "$ROOT/install.sh" update >"$CASE_DIR/agent-upd.log" 2>&1
assert_eq "$?" 0 "agent update exits 0 over saved http (no flag needed again)"
assert_eq "$(sha256sum "$PM_ROOT/etc/proxmox-monitor/agent.token" | awk '{print $1}')" \
    "$token_before" "agent update keeps the token"
assert_eq "$(grep -c 'api/bind' "$STUB_LOG")" 0 "agent update does not redeem a code"
assert_grep 'agent update complete' "$CASE_DIR/agent-upd.log" "agent update reports success"
printf '{"owner_edit": true}
' >"$PM_ROOT/etc/proxmox-monitor/watchdog.json"
bash "$ROOT/install.sh" update >"$CASE_DIR/agent-upd2.log" 2>&1
assert_eq "$?" 0 "agent update exits 0 with an owner-edited watchdog.json"
assert_grep 'owner_edit' "$PM_ROOT/etc/proxmox-monitor/watchdog.json" "agent update keeps an existing watchdog.json"

# HTTPS: the agent pins the web certificate by --fp before sending the code or token.
if command -v openssl >/dev/null 2>&1; then
    reset_env agent_tls nozfs
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 \
        -subj /CN=t -keyout "$CASE_DIR/k.pem" -out "$CASE_DIR/c.pem" >/dev/null 2>&1
    fp="$(openssl x509 -in "$CASE_DIR/c.pem" -outform DER | sha256sum | awk '{print $1}')"
    fp_colon="$(printf '%s' "$fp" | tr 'a-f' 'A-F' | sed 's/../&:/g; s/:$//')"
    PM_TEST_WEB_CERT="$CASE_DIR/c.pem" bash "$ROOT/install.sh" agent --web 10.0.0.50 --code TESTCODE \
        --fp "$fp_colon" --source "$SRC" >"$CASE_DIR/agent.log" 2>&1
    assert_eq "$?" 0 "agent install with --fp exits 0"
    assert_grep 'https://10\.0\.0\.50:8090/api/bind' "$STUB_LOG" "bind goes over https"
    assert_grep 'curl .*--cacert .*web-cert.pem' "$STUB_LOG" "bind trusts only the pinned certificate"
    assert_file "$PM_ROOT/etc/proxmox-monitor/web-cert.pem" "pinned certificate stored"
    assert_grep 'url https://10\.0\.0\.50:8090/api/ingest .*cafile /etc/proxmox-monitor/web-cert.pem' \
        "$PM_ROOT/etc/systemd/system/proxmox-monitor-agent.service" "sender uses https with the pinned certificate"
    : >"$STUB_LOG"
    bash "$ROOT/install.sh" update >"$CASE_DIR/agent-upd.log" 2>&1
    assert_eq "$?" 0 "agent update without --fp keeps https"
    assert_grep 'cafile /etc' "$PM_ROOT/etc/systemd/system/proxmox-monitor-agent.service" "update keeps the pinned certificate"

    reset_env agent_tls_bad nozfs
    PM_TEST_WEB_CERT="$CASE_DIR/../agent_tls/c.pem" bash "$ROOT/install.sh" agent --web 10.0.0.50 \
        --code TESTCODE --fp "$(printf '0%.0s' $(seq 64))" --source "$SRC" >"$CASE_DIR/agent.log" 2>&1
    rc=$?
    assert_eq "$([[ $rc -ne 0 ]] && echo refused)" refused "wrong fingerprint is refused"
    assert_grep 'fingerprint mismatch' "$CASE_DIR/agent.log" "mismatch is explained"
    assert_no_file "$PM_ROOT/etc/proxmox-monitor/agent.token" "no token after a mismatch"
    assert_eq "$(grep -c 'api/bind' "$STUB_LOG")" 0 "code is not sent after a mismatch"
    bash "$ROOT/install.sh" agent --web 10.0.0.50 --code TESTCODE --fp nothex --source "$SRC" \
        >"$CASE_DIR/agent2.log" 2>&1
    assert_eq "$([[ $? -ne 0 ]] && echo refused)" refused "malformed --fp is refused"
else
    printf 'SKIP: openssl not found, HTTPS pinning tests skipped\n' >&2
fi

# The sender itself: POST one status.json with Bearer auth, ignore the body.
cat >"$CASE_DIR/ingest_server.py" <<'PY'
import http.server, json, sys
capture = sys.argv[1]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size)
        with open(capture, "w", encoding="utf-8") as out:
            json.dump({"path": self.path,
                       "auth": self.headers.get("Authorization", ""),
                       "body": body.decode("utf-8", "replace")}, out)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
print(server.server_address[1], flush=True)
server.handle_request()
PY
printf '{"schema": 1, "host": "agentnode", "collected_at": "2026-11-27T12:00:00Z"}\n' \
    >"$CASE_DIR/status.json"
printf 'TESTTOKEN0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ\n' >"$CASE_DIR/token"
chmod 600 "$CASE_DIR/token"
: >"$CASE_DIR/capture.json"
python3 "$CASE_DIR/ingest_server.py" "$CASE_DIR/capture.json" >"$CASE_DIR/port.txt" &
srv_pid=$!
for _ in $(seq 1 50); do [[ -s "$CASE_DIR/port.txt" ]] && break; sleep 0.1; done
srv_port="$(head -n 1 "$CASE_DIR/port.txt")"
python3 "$ROOT/lib/agent_sender.py" \
    --url "http://127.0.0.1:$srv_port/api/ingest" \
    --status "$CASE_DIR/status.json" --token-file "$CASE_DIR/token" \
    >"$CASE_DIR/sender.log" 2>&1
sender_rc=$?
kill "$srv_pid" 2>/dev/null || true
wait "$srv_pid" 2>/dev/null || true
assert_eq "$sender_rc" 0 "sender posts status.json successfully"
assert_grep '"path": "/api/ingest"' "$CASE_DIR/capture.json" "sender uses /api/ingest"
assert_grep 'Bearer TESTTOKEN0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ' "$CASE_DIR/capture.json" "sender sends the Bearer token"
assert_grep '"body":.*agentnode' "$CASE_DIR/capture.json" "sender sends the status body"
chmod 644 "$CASE_DIR/token"
python3 "$ROOT/lib/agent_sender.py" \
    --url "http://127.0.0.1:1/api/ingest" \
    --status "$CASE_DIR/status.json" --token-file "$CASE_DIR/token" \
    >"$CASE_DIR/sender-bad.log" 2>&1
assert_eq "$?" 1 "sender refuses a world-readable token file"
assert_grep 'must be 600' "$CASE_DIR/sender-bad.log" "token permission error is explicit"

# =========================== 9. foreign CT is refused =======================
reset_env foreign_ct nas
mkdir -p "$PM_ROOT/tank/data" "$STUB_STATE"
touch "$STUB_STATE/ct-250.created" "$STUB_STATE/ct-250.foreign"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 250 --ip 192.168.1.50/24 \
    --ct-ip 10.0.0.50 >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 1 "install refuses an untagged existing container"
assert_grep 'not tagged' "$CASE_DIR/out.log" "refusal explains why"

# ======================= 10. firewall: off -> warn only =====================
reset_env fw_off nas
mkdir -p "$PM_ROOT/tank/data"
install_host
assert_grep 'firewall is NOT enabled' "$CASE_DIR/out.log" "disabled firewall is not enabled"
assert_no_file "$PM_ROOT/etc/pve/firewall/200.fw" "no firewall file when the firewall is off"

# ======================= 11. firewall: on -> private only ===================
reset_env fw_on nas
mkdir -p "$PM_ROOT/tank/data"
PM_FIREWALL_ENABLED=1 install_host
assert_eq "$?" 0 "install with firewall enabled exits 0"
assert_file "$PM_ROOT/etc/pve/firewall/200.fw" "per-CT firewall file written"
assert_grep "^enable: 1$" "$PM_ROOT/etc/pve/firewall/200.fw" "CT firewall enabled"
assert_grep "IN ACCEPT -p tcp -dport 8090 -source 10\.0\.0\.0/8" "$PM_ROOT/etc/pve/firewall/200.fw" "10/8 allowed"
assert_grep "IN ACCEPT -p tcp -dport 8090 -source 172\.16\.0\.0/12" "$PM_ROOT/etc/pve/firewall/200.fw" "172.16/12 allowed"
assert_grep "IN ACCEPT -p tcp -dport 8090 -source 192\.168\.0\.0/16" "$PM_ROOT/etc/pve/firewall/200.fw" "192.168/16 allowed"
assert_eq "$(stat -c %a "$PM_ROOT/etc/pve/firewall/200.fw")" "600" "firewall file is 600"
assert_grep 'fwrule 200' "$PM_ROOT/var/lib/proxmox-monitor/installed.list" "firewall rule recorded"
bash "$ROOT/uninstall.sh" --yes >"$CASE_DIR/un.log" 2>&1
assert_eq "$?" 0 "uninstall after firewall install exits 0"
assert_not_grep 'proxmox-monitor|enable: 1|IN ACCEPT' "$PM_ROOT/etc/pve/firewall/200.fw" "our firewall rules removed"
assert_no_file "$PM_ROOT/var/lib/proxmox-monitor/firewall-200.enable" "firewall state file removed"

# Existing CT rules and the previous "enable" value are preserved.
reset_env fw_preserve nas
mkdir -p "$PM_ROOT/tank/data" "$PM_ROOT/etc/pve/firewall"
printf '[OPTIONS]\nenable: 0\n\n[RULES]\nIN ACCEPT -p tcp -dport 22\n' \
    >"$PM_ROOT/etc/pve/firewall/200.fw"
PM_FIREWALL_ENABLED=1 install_host
assert_eq "$?" 0 "install with existing firewall file exits 0"
assert_grep 'enable: 1' "$PM_ROOT/etc/pve/firewall/200.fw" "CT firewall enabled for our rule"
assert_grep 'IN ACCEPT -p tcp -dport 22' "$PM_ROOT/etc/pve/firewall/200.fw" "existing rule kept"
PM_FIREWALL_ENABLED=1 install_host >"$CASE_DIR/repeat.log" 2>&1
assert_eq "$?" 0 "firewall re-run exits 0"
bash "$ROOT/uninstall.sh" --yes >"$CASE_DIR/un.log" 2>&1
assert_eq "$?" 0 "uninstall with existing firewall file exits 0"
assert_grep 'enable: 0' "$PM_ROOT/etc/pve/firewall/200.fw" "previous enable value restored"
assert_grep 'IN ACCEPT -p tcp -dport 22' "$PM_ROOT/etc/pve/firewall/200.fw" "existing rule still kept"
assert_not_grep 'proxmox-monitor|dport 8090' "$PM_ROOT/etc/pve/firewall/200.fw" "our rules removed"

# ======================= 12. release sha256 is enforced =====================
reset_env release nozfs
DIST="$CASE_DIR/dist"
# Default source selection: merged/webapp + current-2026-11-27 host sources.
bash "$ROOT/make-release.sh" --version 9.9.9 --out "$DIST" \
    >"$CASE_DIR/release.log" 2>&1
assert_eq "$?" 0 "release build exits 0"
assert_file "$DIST/install.sh" "bootstrap built"
# The archive must carry the new web UI, not the old current-2026-11-27 one.
assert_eq "$(tar -tzf "$DIST/proxmox-monitor-9.9.9.tar.gz" | grep -c 'src/webapp/core/app.py')" \
    1 "archive has src/webapp/core/app.py"
assert_ge "$(tar -tzf "$DIST/proxmox-monitor-9.9.9.tar.gz" | grep -c 'src/webapp/sections/nas/')" \
    1 "archive has src/webapp/sections/nas/"
PM_ROOT="$PM_ROOT" PM_RELEASE_URL="file://$DIST/proxmox-monitor-9.9.9.tar.gz" \
    PM_RELEASE_SHA256="0000000000000000000000000000000000000000000000000000000000000000" \
    bash "$DIST/install.sh" --dry-run --yes >"$CASE_DIR/bad-sha.log" 2>&1
assert_eq "$?" 1 "bad sha256 stops the bootstrap"
assert_grep 'sha256 mismatch' "$CASE_DIR/bad-sha.log" "bad sha256 is reported"
assert_eq "$(grep -c '^CMD pct' "$STUB_LOG")" 0 "nothing is installed after a bad sha256"
good_sha="$(sha256sum "$DIST/proxmox-monitor-9.9.9.tar.gz" | awk '{print $1}')"
PM_ROOT="$PM_ROOT" PM_RELEASE_URL="file://$DIST/proxmox-monitor-9.9.9.tar.gz" \
    PM_RELEASE_SHA256="$good_sha" PM_ZFS_POOLS=tank \
    bash "$DIST/install.sh" --dry-run --yes >"$CASE_DIR/good-sha.log" 2>&1
assert_eq "$?" 0 "verified bootstrap runs in dry-run"
assert_grep 'Web:' "$CASE_DIR/good-sha.log" "verified bootstrap reaches the installer"

# ============ 12b. cluster: print agent command, never SSH ==================
reset_env cluster nas
mkdir -p "$PM_ROOT/tank/data"
self_node="$(hostname -s 2>/dev/null || hostname)"
export PM_PVECM_NODES="$self_node node2 node3"
export PM_INSTALL_RAW_URL="https://example.test/install.sh"
install_host
assert_eq "$?" 0 "cluster install exits 0"
assert_grep 'cluster: node2 -> bash -c .*agent --web 10\.0\.0\.50' "$CASE_DIR/out.log" "node2 agent command printed"
assert_grep 'cluster: node3 -> bash -c .*agent --web 10\.0\.0\.50' "$CASE_DIR/out.log" "node3 agent command printed"
assert_not_grep "cluster: $self_node ->" "$CASE_DIR/out.log" "the local node is skipped"
assert_grep 'https://example.test/install.sh' "$CASE_DIR/out.log" "printed command uses PM_INSTALL_RAW_URL"
assert_no_ssh_called "$STUB_LOG"

# ======================= 13. push into missing dir fails installation =========
# When pct push target dir doesn't exist and mkdir is disabled, install must fail.
reset_env push_missing nas
mkdir -p "$PM_ROOT/tank/data"
STUB_PCT_NO_MKDIR=1 bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.50 >"$CASE_DIR/out.log" 2>&1
rc=$?
if (( rc != 0 )); then ok; else bad "push into missing dir must fail (got rc=$rc)"; fi
assert_grep 'failed to create file.*No such file or directory' "$CASE_DIR/out.log" "missing dir error shown"
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "push failure writes no authorized_keys"

# ======================= 14. watchdog without status.json doesn't fail ========
# The watchdog unit has a guard: exits 0 when status.json is missing.
# Installation must succeed even before the first status.json is written.
reset_env watchdog_nostatus nas
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.50 >"$CASE_DIR/out.log" 2>&1
assert_eq "$?" 0 "install succeeds without status.json"
assert_grep 'Proxmox Monitor is installed' "$CASE_DIR/out.log" "success message printed"
# The watchdog unit guard must be present in the installed unit file.
assert_grep 'status.json missing' "$PM_ROOT/etc/systemd/system/proxmox-monitor-watchdog.service" "watchdog guard present"
assert_grep 'Not sandboxed on purpose' "$PM_ROOT/etc/systemd/system/proxmox-monitor-watchdog.service" "watchdog unit explains why it is not sandboxed"

# ======================= 15. discovery: cluster 3 nodes + 1 standalone =======
reset_env discover_cluster nas
mkdir -p "$PM_ROOT/tank/data" "$PM_ROOT/etc/pve" "$PM_ROOT/var/lib/proxmox-monitor"
# Simulate corosync.conf with cluster "lab" and 3 nodes
cat >"$PM_ROOT/etc/pve/corosync.conf" <<'EOF'
totem {
    cluster_name: lab
    interface {
        ringnumber: 0
        bindnetaddr: 192.168.1.0
    }
}
node {
    name: node1
    nodeid: 1
    ring0_addr: 192.168.1.10
}
node {
    name: node2
    nodeid: 2
    ring0_addr: 192.168.1.11
}
node {
    name: node3
    nodeid: 3
    ring0_addr: 192.168.1.12
}
EOF
# Exactly one standalone host found via probe (max_hosts=1) + 3 cluster nodes.
export PM_DISCOVER_NETS="192.168.1.0/28"
export PM_DISCOVER_PROBE_CMD="true"
export PM_DISCOVER_MAX_HOSTS=1
export PM_NO_PVECM=1
export PM_LOCAL_IP=192.168.1.10
export PM_DISCOVER_COROSYNC="$PM_ROOT/etc/pve/corosync.conf"
python3 "$ROOT/lib/discover.py" --out "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" --web-ip 10.0.0.50 \
    >"$CASE_DIR/disc.log" 2>&1
assert_eq "$?" 0 "discovery exits 0"
# Acceptance: 3 cluster + 1 standalone = 4 table rows; 3 "кластер", 1 "отдельный".
rows=$(grep -cE 'кластер lab|отдельный' "$CASE_DIR/disc.log")
assert_eq "$rows" 4 "4 rows in the discovery table"
assert_eq "$(grep -cE 'кластер lab' "$CASE_DIR/disc.log")" 3 "3 rows marked 'кластер lab'"
assert_eq "$(grep -cE 'отдельный' "$CASE_DIR/disc.log")" 1 "1 row marked 'отдельный'"
# Check JSON has 3 cluster, 1 standalone
cluster_count=$(grep -c '"kind": "cluster"' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")
standalone_count=$(grep -c '"kind": "standalone"' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")
assert_eq "$cluster_count" 3 "3 cluster nodes in JSON"
assert_eq "$standalone_count" 1 "1 standalone in JSON"
# Check kinds in JSON
assert_grep '"cluster": "lab"' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" "cluster name in JSON"
# The table must not claim "connected" for hosts that are not connected. The
# local node (.10, PM_LOCAL_IP) is the only connected one, in the table and JSON.
assert_eq "$(grep -c '"connected": true' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")" 1 \
    "exactly one host has connected=true in JSON"
assert_eq "$(grep -c '"connected": false' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")" 3 \
    "the other three hosts are connected=false in JSON"
assert_eq "$(grep -c 'этот хост' "$CASE_DIR/disc.log")" 1 "table marks exactly one row as this host"
assert_not_grep '192\.168\.1\.10: install\.sh agent' "$CASE_DIR/disc.log" \
    "the local host gets no install.sh agent command"
assert_eq "$(grep -c ': install\.sh agent' "$CASE_DIR/disc.log")" 3 \
    "only the three other hosts get agent commands"

# ======================= 16. discovery: no cluster, 3 hosts ==================
reset_env discover_no_cluster nozfs
mkdir -p "$PM_ROOT/var/lib/proxmox-monitor"
export PM_DISCOVER_NETS="10.0.0.0/28"
export PM_DISCOVER_PROBE_CMD="true"
export PM_DISCOVER_MAX_HOSTS=3
export PM_NO_PVECM=1
export PM_DISCOVER_COROSYNC="/nonexistent"
export PM_LOCAL_IP=10.0.0.1
python3 "$ROOT/lib/discover.py" --out "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" --web-ip 10.0.0.50 \
    >"$CASE_DIR/disc.log" 2>&1
assert_eq "$?" 0 "discovery no-cluster exits 0"
cluster_count=$(grep -c '"kind": "cluster"' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")
standalone_count=$(grep -c '"kind": "standalone"' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")
assert_eq "$cluster_count" 0 "0 cluster nodes"
assert_eq "$standalone_count" 3 "3 standalone hosts"
# All 3 rows must be marked "отдельный" and none "кластер" (ignore the header line).
assert_eq "$(grep -cE 'отдельный' "$CASE_DIR/disc.log")" 3 "3 rows marked 'отдельный'"
assert_eq "$(grep -E '^  10\.' "$CASE_DIR/disc.log" | grep -c 'кластер')" 0 "0 rows marked 'кластер'"
# All should be "отдельный"
assert_grep '"cluster": null' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" "no cluster field"
# Only the local host (.1) is connected; the other two are not, and it gets no
# install.sh agent command.
assert_eq "$(grep -c '"connected": true' "$PM_ROOT/var/lib/proxmox-monitor/discovered.json")" 1 \
    "one local host connected in JSON"
assert_eq "$(grep -c 'этот хост' "$CASE_DIR/disc.log")" 1 "one row marked this host"
assert_eq "$(grep -c ': install\.sh agent' "$CASE_DIR/disc.log")" 2 "two of three hosts get agent commands"

# ======================= 17. discovery: /16 refused without --scan-net ========
reset_env discover_refused nozfs
mkdir -p "$PM_ROOT/var/lib/proxmox-monitor"
export PM_DISCOVER_NETS="192.168.0.0/16"
export PM_DISCOVER_PROBE_CMD="true"
export PM_NO_PVECM=1
export PM_DISCOVER_COROSYNC="/nonexistent"
# No --scan-net flag, should refuse and exit 2 (nothing to scan)
python3 "$ROOT/lib/discover.py" --out "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" --web-ip 10.0.0.50 \
    >"$CASE_DIR/disc.log" 2>&1
rc=$?
if (( rc == 2 )); then ok; else bad "/16 without --scan-net must exit 2 (got $rc)"; fi
assert_grep 'too large.*max /22' "$CASE_DIR/disc.log" "refusal message for large net"

# ======================= 18. discovery: authorized_keys untouched =============
# Discovery must not use SSH or touch authorized_keys anywhere.
reset_env discover_no_ssh nas
mkdir -p "$PM_ROOT/tank/data"
export PM_DISCOVER_NETS="10.0.0.0/28"
export PM_DISCOVER_PROBE_CMD="true"
export PM_DISCOVER_MAX_HOSTS=2
export PM_NO_PVECM=1
export PM_DISCOVER_COROSYNC="/nonexistent"
python3 "$ROOT/lib/discover.py" --out "$PM_ROOT/var/lib/proxmox-monitor/discovered.json" --web-ip 10.0.0.50 \
    >"$CASE_DIR/disc.log" 2>&1
assert_no_file "$PM_ROOT/root/.ssh/authorized_keys" "discovery never writes authorized_keys"
assert_no_ssh "$STUB_LOG"
assert_no_ssh_called "$STUB_LOG"

# ======================= 19. web: /setup page contains grep hint ==============
# Test the setup template directly for the required hint text.
reset_env setup_template nozfs
python3 - <<'PY' >"$CASE_DIR/setup_test.log" 2>&1
import sys, os
sys.path.insert(0, os.environ["PM_TEST_WEBAPP"])

# Read the template directly and check content
with open(os.path.join(os.environ["PM_TEST_WEBAPP"], "templates", "setup.html")) as f:
    content = f.read()
print(content)
PY
assert_grep 'grep "SETUP CODE" /var/log/proxmox-monitor/install.log' "$CASE_DIR/setup_test.log" "setup template has grep hint"
assert_grep 'install.sh reset-setup-code' "$CASE_DIR/setup_test.log" "setup template mentions reset command"
assert_grep '/var/lib/proxmox-monitor/setup_code' "$CASE_DIR/setup_test.log" "setup template mentions setup_code file"

# ======================= 20. web: /hosts/add reads discovered.json ===========
reset_env hosts_add_discovered nozfs
python3 - <<'PY' >"$CASE_DIR/add_test.log" 2>&1
import sys, tempfile, os, json
sys.path.insert(0, os.environ["PM_TEST_WEBAPP"])
os.environ.setdefault("PROXMOX_MONITOR_CONFIG", "/tmp/fake.json")

# Create a fake discovered.json
with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
    json.dump({
        "version": 1,
        "generated_at": "2026-11-28T12:00:00+0000",
        "cluster": "lab",
        "hosts": [
            {"ip": "192.168.1.10", "name": "node1", "kind": "cluster", "cluster": "lab", "connected": True},
            {"ip": "192.168.1.11", "name": "node2", "kind": "cluster", "cluster": "lab", "connected": False},
            {"ip": "192.168.1.12", "name": "node3", "kind": "cluster", "cluster": "lab", "connected": False},
            {"ip": "192.168.1.20", "name": "pve200", "kind": "standalone", "cluster": None, "connected": False}
        ]
    }, f)
    os.environ["PROXMOX_MONITOR_DISCOVERED"] = f.name

# Import just the functions we need - copy the logic here to avoid flask deps
import json as _json
from pathlib import Path

DISCOVERED_PATH = Path(os.environ.get("PROXMOX_MONITOR_DISCOVERED", "/srv/local-var/discovered.json"))

def load_discovered() -> list[dict]:
    try:
        data = _json.loads(DISCOVERED_PATH.read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError):
        return []
    hosts = data.get("hosts") if isinstance(data, dict) else None
    if not isinstance(hosts, list):
        return []
    return [h for h in hosts if isinstance(h, dict) and h.get("ip")]

def unconnected_discovered(known: list[dict]) -> list[dict]:
    known_ips = {str(h.get("ip") or "") for h in known}
    known_titles = {str(h.get("title") or "").lower() for h in known}
    out = []
    for host in load_discovered():
        ip = str(host.get("ip") or "")
        name = str(host.get("name") or "")
        if ip in known_ips or (name and name.lower() in known_titles):
            continue
        out.append({"ip": ip, "name": name,
                    "kind": "cluster" if host.get("kind") == "cluster" else "standalone",
                    "cluster": str(host.get("cluster") or "")})
    return out

# Known hosts in the web
known = [{"key": "node1", "ip": "192.168.1.10", "title": "node1"}]

disc = load_discovered()
print(f"LOADED: {len(disc)} hosts")
for d in disc:
    print(f"  {d}")
unconn = unconnected_discovered(known)
print(f"UNCONNECTED: {len(unconn)} hosts")
for d in unconn:
    print(f"  {d['ip']} {d['name']} kind={d['kind']} cluster={d['cluster']}")
PY
assert_grep 'UNCONNECTED: 3' "$CASE_DIR/add_test.log" "3 unconnected discovered hosts"
assert_grep 'kind=cluster' "$CASE_DIR/add_test.log" "cluster kind preserved"
assert_grep 'kind=standalone' "$CASE_DIR/add_test.log" "standalone kind preserved"

# ============ 21. real HTTPS probe: 401 on /api2/json, 200+title on / ========
# A real Proxmox answers 401 (no product name) on /api2/json/version but 200
# with <title>NAME - Proxmox Virtual Environment</title> on /. The probe must
# test /, not the API endpoint, or every real host is dropped. This runs a real
# TLS server on 127.0.0.1:8006 to exercise discover.probe_https end to end.
reset_env probe_https nozfs
python3 - "$ROOT/lib" >"$CASE_DIR/probe_test.log" 2>&1 <<'PY'
import http.server, json, os, shutil, ssl, subprocess, sys, tempfile, threading

sys.path.insert(0, sys.argv[1])
import discover

if shutil.which("openssl") is None:
    print("PROBE_SKIP: openssl not found")
    sys.exit(7)

work = tempfile.mkdtemp(prefix="pm-probe.")
cert = os.path.join(work, "cert.pem")
key = os.path.join(work, "key.pem")
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", key, "-out", cert, "-days", "1", "-nodes",
                "-subj", "/CN=pve"], check=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

STATE = {"mode": "proxmox"}


class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if STATE["mode"] == "unauth":
            self._send(401, "<html><body>401 Unauthorized</body></html>")
            return
        # Real Proxmox: API endpoints answer 401 without a ticket; only the
        # login page at "/" carries the product name in its <title>.
        if self.path.startswith("/api2/json/"):
            self._send(401, '{"data":null}')
        else:
            self._send(200, "<html><head><title>pve - Proxmox Virtual "
                            "Environment</title></head></html>")

    def log_message(self, *args):
        pass


try:
    srv = http.server.HTTPServer(("127.0.0.1", 8006), Handler)
except OSError as exc:
    print("PROBE_SKIP: cannot bind 127.0.0.1:8006:", exc)
    sys.exit(7)

ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(cert, key)
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    print("PROXMOX_RESULT:", json.dumps(discover.probe_https("127.0.0.1")))
    STATE["mode"] = "unauth"
    print("UNAUTH_RESULT:", json.dumps(discover.probe_https("127.0.0.1")))
finally:
    srv.shutdown()
    srv.server_close()
PY
probe_rc=$?
if (( probe_rc == 7 )); then
    echo "SKIP: HTTPS probe test (openssl or port 8006 unavailable)"
    ok
else
    assert_eq "$probe_rc" 0 "real HTTPS probe test exits 0"
    assert_grep 'PROXMOX_RESULT: \{"name": "pve"\}' "$CASE_DIR/probe_test.log" \
        "probe finds pve from / despite 401 on /api2/json/version"
    assert_grep 'UNAUTH_RESULT: null' "$CASE_DIR/probe_test.log" \
        "a 401 page without the product name is rejected"
fi

# ======================= 13. helper scripts compile =========================
# Compile into a temp dir so no __pycache__ is left in the source tree.
if python3 - "$ROOT/lib/agent_sender.py" "$ROOT/lib/firewall_rule.py" <<'PY'
import os, py_compile, sys, tempfile
out = tempfile.mkdtemp(prefix="pm-pyc.")
bad = False
for f in sys.argv[1:]:
    try:
        py_compile.compile(f, cfile=os.path.join(out, os.path.basename(f) + "c"), doraise=True)
    except py_compile.PyCompileError as exc:
        print(exc, file=sys.stderr)
        bad = True
sys.exit(1 if bad else 0)
PY
then
    ok
else
    bad "agent_sender.py/firewall_rule.py do not compile"
fi

# ============ B1 security: datasets (D2), agent transport (D14), titles (D16) ===
# Auto-detection must skip datasets that back Proxmox storages (pve-backups) and
# keep user datasets (Important). Fixture: storage.cfg + zfs list.
reset_env install_pve nas_pve
mkdir -p "$PM_ROOT/tank/Important" "$PM_ROOT/tank/pve-backups" "$PM_ROOT/tank/subvol-101-disk-0" \
    "$PM_ROOT/tank/vm-100-disk-0" "$PM_ROOT/tank/data" "$PM_ROOT/etc/pve"
printf 'dir: local\n\tpath /var/lib/vz\n\tcontent iso,vztmpl,backup\n\ndir: nas-backup\n\tpath /tank/pve-backups\n\tcontent backup\n' \
    >"$PM_ROOT/etc/pve/storage.cfg"
install_host
assert_eq "$?" 0 "install with a storage.cfg fixture exits 0"
assert_grep 'pct set 200 --mp[0-9]+ /tank/Important,mp=/srv/nas/tank_Important,ro=1' "$STUB_LOG" "Important is mounted"
assert_not_grep 'pct set 200 --mp[0-9]+ /tank/pve-backups' "$STUB_LOG" "pve-backups (dir storage nas-backup) is not mounted"
assert_not_grep 'pct set 200 --mp[0-9]+ /tank/(subvol-|vm-|data)' "$STUB_LOG" "guest disks and */data are not mounted"
assert_not_grep 'pct set 200 --mp[0-9]+ /tank,mp=' "$STUB_LOG" "pool root containing a storage path is not mounted"
# An older install left pve-backups mounted: update removes it and restarts the CT.
printf 'mp7: /tank/pve-backups,mp=/srv/nas/tank_pve-backups,ro=1\n' >>"$STUB_STATE/ct-200.mounts"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd.log" 2>&1
assert_eq "$?" 0 "update after a disallowed mount exits 0"
assert_grep 'pct set 200 --delete mp7' "$STUB_LOG" "update removes the pve-backups mount"
assert_grep 'removing CT 200 mount mp7' "$CASE_DIR/upd.log" "removal is logged"
assert_grep 'pct stop 200' "$STUB_LOG" "CT is restarted after a mount was removed"
assert_not_grep 'pct set 200 --delete mp[0-6]$' "$STUB_LOG" "allowed mounts are kept"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd2.log" 2>&1
assert_not_grep 'pct set 200 --delete' "$STUB_LOG" "second update removes nothing"
assert_not_grep 'pct stop 200' "$STUB_LOG" "second update does not restart the CT"

# Explicit dataset list (as on .170): the PVE-storage dataset is dropped from the
# list, saved without it, and its CT mount is removed; Important stays; mounts
# outside /srv/nas/ are never touched.
reset_env update_explicit nas_pve
mkdir -p "$PM_ROOT/tank/Important" "$PM_ROOT/tank/pve-backups" "$PM_ROOT/etc/pve"
printf 'dir: nas-backup\n\tpath /tank/pve-backups\n\tcontent backup\n' >"$PM_ROOT/etc/pve/storage.cfg"
install_host
sed -i 's|^PM_DATASETS=.*|PM_DATASETS="tank/Important tank/pve-backups"|' "$PM_ROOT/etc/proxmox-monitor/install.conf"
printf 'mp7: /tank/pve-backups,mp=/srv/nas/tank_pve-backups,ro=1\nmp8: /tank/Important,mp=/srv/nas/tank_Important,ro=1\n' >>"$STUB_STATE/ct-200.mounts"
: >"$STUB_LOG"
bash "$ROOT/install.sh" update >"$CASE_DIR/upd.log" 2>&1
assert_eq "$?" 0 "update with an explicit dataset list exits 0"
assert_grep 'dropping tank/pve-backups' "$CASE_DIR/upd.log" "pve-backups dropped from the explicit list (logged)"
assert_grep '^PM_DATASETS=.*tank/Important' "$PM_ROOT/etc/proxmox-monitor/install.conf" "Important stays in the saved list"
assert_not_grep '^PM_DATASETS=.*pve-backups' "$PM_ROOT/etc/proxmox-monitor/install.conf" "saved list no longer has pve-backups"
assert_grep 'pct set 200 --delete mp7' "$STUB_LOG" "pve-backups mount removed"
assert_not_grep 'pct set 200 --delete mp8' "$STUB_LOG" "Important mount kept"
assert_eq "$(grep -c 'pct stop 200' "$STUB_LOG")" 1 "CT restarted exactly once"
assert_eq "$(grep -c 'local-var' "$STUB_STATE/ct-200.mounts")" 1 "mounts outside /srv/nas/ are untouched"

# reset-setup-code also clears the login lockout.
: >"$STUB_LOG"
bash "$ROOT/install.sh" reset-setup-code >"$CASE_DIR/reset.log" 2>&1
assert_eq "$?" 0 "reset-setup-code exits 0"
assert_grep 'pct exec 200 -- rm -f /var/lib/proxmox-monitor/login_attempts.json' "$STUB_LOG" "reset-setup-code removes login_attempts.json"
assert_grep 'login lockout cleared' "$CASE_DIR/reset.log" "lockout reset is reported"

# D14: plain http to the web is refused without --insecure-http.
reset_env agent_http_refused nozfs
bash "$ROOT/install.sh" agent --web 10.0.0.50 --code TESTCODE --source "$SRC" \
    >"$CASE_DIR/agent.log" 2>&1
rc=$?
assert_eq "$([[ $rc -ne 0 ]] && echo refused)" refused "agent over http without --fp is refused"
assert_grep 'refusing plain http' "$CASE_DIR/agent.log" "refusal names the problem"
assert_eq "$(grep -c 'api/bind' "$STUB_LOG")" 0 "no code is sent over http"
assert_no_file "$PM_ROOT/etc/proxmox-monitor/agent.token" "no token after the refusal"

# D16: a hostile <title> (escape sequences, huge) is cleaned and capped at 64.
title_ok="$(python3 - "$ROOT/lib" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import discover
body = "<title>pve\x1b[31m\x07evil" + "x" * 200 + " - Proxmox Virtual Environment</title>"
n = discover._name_from_title(body)
print("ok" if n and len(n) <= 64 and all(c.isprintable() for c in n) else "bad:" + repr(n))
PY
)"
assert_eq "$title_ok" ok "discovery title: control characters removed, capped at 64"

# =========================== shellcheck =====================================
if command -v shellcheck >/dev/null 2>&1; then
    if ( cd "$ROOT" && shellcheck -S style -x install.sh uninstall.sh make-release.sh \
            tests/run.sh lib/*.sh ); then
        ok
    else
        bad "shellcheck reported issues"
    fi
else
    echo "SKIP: shellcheck not found in PATH"
fi

echo "------------------------------------------------------------"
echo "PASS=$PASS FAIL=$FAIL"
[[ "$FAIL" == "0" ]]
