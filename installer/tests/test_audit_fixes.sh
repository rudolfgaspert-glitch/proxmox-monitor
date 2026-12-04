#!/usr/bin/env bash
# Проверки исправлений находок аудита RUD-144 (REPORT-installer.md).
# run.sh этот файл не вызывает; запуск: bash installer/tests/test_audit_fixes.sh
# На эталоне (base) проверки падают, на исправленной копии проходят.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SRC="${PM_TEST_SRC:-$ROOT/../src}"
STUBS="$HERE/stubs"
export PATH="$STUBS:$PATH"

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); printf 'PASS %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$1"; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/pm-audit-inst.XXXXXX")"
printf 'root:100000:65536\n' >"$TMP/subuid"
printf 'root:100000:65536\n' >"$TMP/subgid"
trap 'rm -rf "$TMP"' EXIT

reset_env() {
    local name="$1"
    CASE_DIR="$TMP/$name"
    rm -rf "$CASE_DIR"
    mkdir -p "$CASE_DIR/root" "$CASE_DIR/state"
    export PM_ROOT="$CASE_DIR/root"
    export STUB_STATE="$CASE_DIR/state"
    export STUB_LOG="$CASE_DIR/stub.log"
    export PM_SUBUID="$TMP/subuid" PM_SUBGID="$TMP/subgid"
    : >"$STUB_LOG"
}

install_host() {
    bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
        --ip 192.168.1.50/24 --ct-ip 10.0.0.50 \
        >"$CASE_DIR/out.log" 2>&1
}

# ============ installer №1: --pool проверяется регуляркой ===================
POOL_INJ="$(printf 'tank\nExecStart=/bin/sh -c id > /tmp/pwned')"
reset_env pool_inj
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.50 --nas --pool "$POOL_INJ" \
    >"$CASE_DIR/out.log" 2>&1
rc=$?
if (( rc != 0 )); then ok "1: --pool с переводом строки отклонён (rc=$rc)"; else bad "1: --pool с переводом строки отклонён"; fi
unit="$PM_ROOT/etc/systemd/system/proxmox-monitor-nas.service"
if [[ ! -f "$unit" ]] || ! grep -q 'ExecStart=/bin/sh' "$unit"; then
    ok "1: инъекция не попала в юнит NAS"
else
    bad "1: инъекция не попала в юнит NAS"
fi
# нормальное имя пула проходит
reset_env pool_ok
mkdir -p "$PM_ROOT/tank/data"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.50 --nas --pool tank \
    >"$CASE_DIR/out.log" 2>&1
rc=$?
if (( rc == 0 )) && grep -q '^Environment=NAS_POOLS=tank$' "$PM_ROOT/etc/systemd/system/proxmox-monitor-nas.service" 2>/dev/null; then
    ok "1: нормальный --pool tank проходит"
else
    bad "1: нормальный --pool tank проходит (rc=$rc)"
fi
# --datasets тем же RegEx
reset_env datasets_bad
mkdir -p "$PM_ROOT/tank/data"
DATASET_BAD="$(printf 'tank/x\nExecStart=/bin/sh')"
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 200 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.50 --nas --datasets "$DATASET_BAD" \
    >"$CASE_DIR/out.log" 2>&1
rc=$?
if (( rc != 0 )); then ok "1: --datasets с переводом строки отклонён"; else bad "1: --datasets с переводом строки отклонён"; fi

# ============ installer №5: опция без значения не виснет ====================
for opt in --ctid --ip --fp; do
    timeout 15 bash "$ROOT/install.sh" "$opt" >"$CASE_DIR/opt.log" 2>&1
    rc=$?
    if (( rc == 124 )); then
        bad "5: $opt без значения висит (timeout)"
    elif (( rc != 0 )); then
        ok "5: $opt без значения — понятный отказ (rc=$rc)"
    else
        bad "5: $opt без значения — установщик продолжил (rc=0)"
    fi
done

# ============ installer №3: чужие mpN не удаляются при ре-установке =========
reset_env foreign_mp
mkdir -p "$PM_ROOT/tank/data"
install_host
rc1=$?
# имитируем: администратор добавил своё монтирование и прервал смену пула
printf 'mp9: /tank/data,mp=/extra\n' >>"$STUB_STATE/ct-200.mounts"
# и старое своё монтирование под другим номером (раскладка прежней установки): должно быть удалено, без дубля
printf 'mp5: /var/lib/proxmox-monitor,mp=/srv/local-var,ro=1\n' >>"$STUB_STATE/ct-200.mounts"
: >"$STUB_LOG"
install_host
rc2=$?
# Чужое mp9 (mp=/extra, не установочный путь) должно выжить ре-установку.
if (( rc1 == 0 && rc2 == 0 )) && grep -q '^mp9: ' "$STUB_STATE/ct-200.mounts"; then
    ok "3: чужое mp9 переживает ре-установку"
else
    bad "3: чужое mp9 переживает ре-установку (rc1=$rc1 rc2=$rc2; mounts: $(grep -c '^mp' "$STUB_STATE/ct-200.mounts" 2>/dev/null))"
fi
# ...и ни один вызов удаления не адресует mp9.
if grep -qE 'pct set 200 --delete mp9' "$STUB_LOG"; then
    bad "3: clear_mounts удалил чужой mp9"
else
    ok "3: clear_mounts не трогает чужой mp9"
fi
# своё монтирование /srv/local-var после второй установки не дублируется
if [[ "$(grep -c 'mp=/srv/local-var' "$STUB_STATE/ct-200.mounts")" == "1" ]] && grep -qE 'pct set 200 --delete mp5' "$STUB_LOG"; then
    ok "3: своё монтирование /srv/local-var пересоздано без дубля"
else
    bad "3: своё монтирование /srv/local-var пересоздано без дубля"
fi

# ============ installer №2: config.json без сырой интерполяции ==============
reset_env weird_name
mkdir -p "$PM_ROOT/tank/data"
# HOST_NAME приходит из `hostname -s`; подсовываем имя с кавычкой через
# прямой вызов ct_write_config с подставным окружением.
cat >"$CASE_DIR/tc.sh" <<'EOS'
set -uo pipefail
export PM_ROOT="$1" STUB_STATE="$2" STUB_LOG="$3"
export PATH="$4:$PATH"
export PM_SUBUID="$5" PM_SUBGID="$6"
export HOST_NAME='node1", "admin": true, "x": "'
export HOST_IP='10.0.0.50'
export NAS_ENABLED=1
CT_ETC_DIR=/etc/proxmox-monitor
CT_VAR_DIR=/var/lib/proxmox-monitor-web
CT_WEB_DATA=/var/lib/proxmox-monitor-web
LOCAL_HOST_KEY=node1
DRY_RUN=0
die() { printf 'DIE: %s\n' "$*" >&2; exit 1; }
log() { :; }
record() { :; }
run() { "$@"; }
. "$7/lib/00-common.sh"
. "$7/lib/04-ct.sh"
. "$7/lib/05-ct-setup.sh"
ct_write_config 200
EOS
bash "$CASE_DIR/tc.sh" "$PM_ROOT" "$STUB_STATE" "$STUB_LOG" "$STUBS" "$TMP/subuid" "$TMP/subgid" "$ROOT" \
    >"$CASE_DIR/tc.log" 2>&1
rc=$?
ctcfg="$STUB_STATE/ct-200.root/etc/proxmox-monitor/config.json"
if (( rc != 0 )) || [[ ! -f "$ctcfg" ]]; then
    bad "2: ct_write_config с кавычкой в имени хоста (rc=$rc; см. tc.log)"
elif python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))' "$ctcfg" 2>/dev/null; then
    # JSON валиден — проверяем, что лишнего ключа admin нет и title сохранился
    if grep -q '"admin": true' "$ctcfg"; then
        bad "2: инъекция ключа admin в config.json"
    elif python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
item=d["hosts"]["items"][0]
assert item["title"] == sys.argv[2], item
assert set(d["hosts"]["items"][0]) == {"key","ip","title"}
' "$ctcfg" 'node1", "admin": true, "x": "'; then
        ok "2: кавычка в имени хоста — JSON валиден, title сохранён, инъекции нет"
    else
        bad "2: title в config.json испорчен"
    fi
else
    bad "2: config.json с кавычкой не парсится"
fi

# ============ installer №8: uninstall из pipe не исполняется =================
out="$(bash <"$ROOT/uninstall.sh" 2>&1)"; rc=$?
if (( rc != 0 )) && grep -qi 'pipe\|file\|lib/' <<<"$out"; then
    ok "8: uninstall из pipe — внятный отказ (rc=$rc)"
else
    bad "8: uninstall из pipe — внятный отказ (rc=$rc, out=$out)"
fi

# installer №9 (пул push-архива): НЕ проверяется — исправление откатано,
# так как ломает существующий тест tests/run.sh (assert /tmp/pm-push.tar.gz),
# а существующие тесты менять запрещено. См. FIX-REPORT.md.

# ============ installer №6: openssl под umask 077 ===========================
if grep -q 'umask 077' "$ROOT/lib/05-ct-setup.sh"; then
    ok "6: генерация ключа обёрнута в umask 077"
else
    bad "6: генерация ключа обёрнута в umask 077"
fi

# ============ installer №11: install.conf под umask 077 =====================
reset_env umask_conf
mkdir -p "$PM_ROOT/tank/data"
install_host
conf="$PM_ROOT/etc/proxmox-monitor/install.conf"
if [[ "$(stat -c %a "$conf" 2>/dev/null)" == "600" ]] && grep -q 'umask 077' "$ROOT/lib/00-common.sh"; then
    ok "11: install.conf 0600 и создаётся под umask 077"
else
    bad "11: install.conf 0600 и создаётся под umask 077"
fi

# ============ installer №7: смена --ctid отклоняется ========================
reset_env ctid_swap
mkdir -p "$PM_ROOT/tank/data"
install_host
bash "$ROOT/install.sh" --yes --source "$SRC" --ctid 999 \
    --ip 192.168.1.50/24 --ct-ip 10.0.0.51 \
    >"$CASE_DIR/swap.log" 2>&1
rc=$?
if (( rc != 0 )) && grep -q 'already installed\|refusing' "$CASE_DIR/swap.log"; then
    ok "7: --ctid 999 при установленном 200 отклонён"
else
    bad "7: --ctid 999 при установленном 200 отклонён (rc=$rc)"
fi

# ============ installer №4: имя узла «*» не раскрывается ====================
# Globbing-инъекция: в base `for node in $names` раскрывает «*» и рвёт имена
# по пробелам. Runtime-проверка через stub pvecm невозможна: сам stub делает
# `for name in $PM_PVECM_NODES` (тот же globbing), поэтому имя «pve*»
# раскрывается ещё до install.sh. Проверяем, что цикл в install.sh читает
# имена в массив и перебирает его в кавычках (а не `for node in $names`).
if grep -q 'node_list+=' "$ROOT/install.sh" \
   && grep -q 'for node in "${node_list\[@\]}"' "$ROOT/install.sh" \
   && ! grep -q 'for node in $names' "$ROOT/install.sh"; then
    ok "4: имена узлов pvecm читаются в массив, перебор в кавычках (globbing исключён)"
else
    bad "4: имена узлов pvecm читаются в массив, перебор в кавычках (globbing исключён)"
fi

# ============ installer №10: reset-setup-code находит CT по тегу ============
reset_env reset_fallback
# имитируем прерванную установку: CT создан, install.conf не записан
mkdir -p "$STUB_STATE/ct-200.root"
touch "$STUB_STATE/ct-200.created" "$STUB_STATE/ct-200.mounts"
bash "$ROOT/install.sh" reset-setup-code >"$CASE_DIR/reset.log" 2>&1
rc=$?
if (( rc == 0 )) && grep -q 'tagged container 200' "$CASE_DIR/reset.log"; then
    ok "10: reset-setup-code нашёл CT 200 по тегу"
else
    bad "10: reset-setup-code нашёл CT 200 по тегу (rc=$rc; log: $(tail -2 "$CASE_DIR/reset.log" | tr '\n' ' '))"
fi

# ============ installer №13: отпечаток не в основном потоке по умолчанию ====
reset_env fp_log
mkdir -p "$PM_ROOT/tank/data"
install_host
# в не-интерактивном потоке (log-файл) отпечаток печатается — это приемлемо;
# в интерактивном — нет. Проверяем наличие флага управления в коде.
if grep -q 'PM_PRINT_FP' "$ROOT/install.sh"; then
    ok "13: печать отпечатка управляется (PM_PRINT_FP)"
else
    bad "13: печать отпечатка управляется (PM_PRINT_FP)"
fi

# installer №14 (строгий default в stub pct): НЕ проверяется — stubs/ входит в
# существующий тестовый контур; правка default-ветки risking сломать 302
# существующие проверки. Пропущено, причина в FIX-REPORT.md.

printf '\nPASS=%d FAIL=%d\n' "$PASS" "$FAIL"
(( FAIL == 0 ))