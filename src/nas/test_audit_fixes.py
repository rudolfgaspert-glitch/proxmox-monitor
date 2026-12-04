#!/usr/bin/env python3
"""Проверки исправлений находок аудита RUD-143 (REPORT-host.md) для src/nas.

Запуск: python3 test_audit_fixes.py   (выход 0 — всё прошло)
Каждая проверка соответствует находке отчёта; на эталоне (base) тесты падают,
на исправленной копии проходят. zpool/smartctl/systemctl подменяются.

Находки:
  №2  minutes из "Please wait N minutes" ограничено, state пишется до расчёта
      expected_done_at (OverflowError не обнуляет кулдаун);
  №4  битый root-файл состояния (семантически невалидная структура) не роняет
      apply_growth/apply_known/build_status;
  №6  читатель запроса отбраковывает hardlink (st_nlink != 1);
  №8  каталог с именем smart-*.json переименовывается в .rejected-*, а не
      остаётся под PathExistsGlob;
  №9  ct_path_to_host нормализует «..» и не оставляет путь вне пула.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="pm-audit-nas-"))
os.environ["NAS_MONITOR_DATA"] = str(TMP / "data")
os.environ["NAS_MONITOR_REQUESTS"] = str(TMP / "req")
(TMP / "data").mkdir()
REQ = TMP / "req"
REQ.mkdir()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nas_collector as col  # noqa: E402
import nas_discover as disc  # noqa: E402
import nas_smart_test as h  # noqa: E402

FAILED = 0


def check(name: str, cond: bool) -> None:
    global FAILED
    print(("PASS " if cond else "FAIL ") + name)
    FAILED += 0 if cond else 1


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- №2
# minutes из stdout smartctl ограничено; OverflowError не пишется в state
CALLS: list[list[str]] = []


def fake_run(cmd, timeout=30):
    CALLS.append(cmd)
    if cmd[:3] == ["smartctl", "-j", "-i"]:
        return 0, json.dumps({"serial_number": "SERA"}), ""
    if cmd[:2] == ["smartctl", "-t"]:
        return 0, "Testing has begun.\nPlease wait 1000000000000000000 minutes for test to complete.\n", ""
    return 1, "", "unexpected"


col.run = fake_run
col.all_pool_disks = lambda pools: [
    {"name": "sda", "device": "/dev/sda", "by_id": "/dev/disk/by-id/ata-A", "pool": "tank"}]
col.collect_pool = lambda name: {"pool": name, "scan": {"state": "finished"}}
disc.discover_pools = lambda: ["tank"]
h.subprocess.run = lambda *a, **k: None


def reset_state() -> None:
    p = TMP / "data" / "smart_test.json"
    if p.exists():
        p.unlink()
    CALLS.clear()


# --- №2: parse без переполнения и state записан ---
(REQ / f"smart-{digest('SERA')}.json").write_text(json.dumps({"disk": "SERA", "test": "long"}))
reset_state()
exc = None
try:
    rc = h.main([])
except Exception as e:  # noqa: BLE001
    exc = e
check("2: main() не падает на 'Please wait 1000000000000000000 minutes'", exc is None)
if exc is not None:
    print(f"    EXCEPTION: {type(exc).__name__}: {exc}")
started = [c for c in CALLS if c[:2] == ["smartctl", "-t"]]
check("2: smartctl -t запущен", len(started) == 1)
state_p = TMP / "data" / "smart_test.json"
state_ok = state_p.exists()
check("2: smart_test.json записан (кулдаун сохранён)", state_ok)
if state_ok:
    st = json.loads(state_p.read_text())
    check("2: per_disk содержит отметку диска", digest("SERA") in (st.get("per_disk") or {}))
    exp = st.get("expected_done_at") or ""
    check("2: expected_done_at в разумных пределах (не OverflowError)", bool(exp) and "9999" not in exp[:4])
else:
    check("2: per_disk содержит отметку диска", False)
    check("2: expected_done_at в разумных пределах (не OverflowError)", False)
(REQ / f"smart-{digest('SERA')}.json").unlink(missing_ok=True)

# --- №4: битые структуры в корневых файлах состояния ---
hist = col.HISTORY_PATH if hasattr(col, "HISTORY_PATH") else col.DATA_DIR / "smart_history.json"
for name, body in [('samples=[1,2,"x"]', '{"samples": [1, 2, "x"]}'),
                   ('t="abc"', '{"samples": [{"t": "abc"}]}')]:
    hist.write_text(body)
    exc = None
    try:
        col.apply_growth([{"serial": "S1"}])
    except Exception as e:  # noqa: BLE001
        exc = e
    check(f"4: apply_growth не падает при {name}", exc is None)
    if exc is not None:
        print(f"    EXCEPTION: {type(exc).__name__}: {exc}")
hist.write_text('{"samples": [{"t": 1, "disks": {"S1": {"errors": 3}}}, {"t": 9e18, "disks": {}}]}')
exc = None
try:
    col.apply_growth([{"serial": "S1", "errors": 5}])
    growth_ok = True
except Exception as e:  # noqa: BLE001
    growth_ok = False
    exc = e
check("4: apply_growth на валидной структуре считает прирост", growth_ok)
if not growth_ok and exc is not None:
    print(f"    EXCEPTION: {type(exc).__name__}: {exc}")

known = getattr(col, "KNOWN_PATH", None) or col.DATA_DIR / "samba_known.json"
for name, body in [('devices=str', '{"devices": {"1.2.3.4": "str"}}'), ('since="x"', '{"since": "x"}')]:
    known.write_text(body)
    exc = None
    try:
        col.apply_known({"accounts": None}, time.time())
    except Exception as e:  # noqa: BLE001
        exc = e
    check(f"4: apply_known не падает при {name}", exc is None)
    if exc is not None:
        print(f"    EXCEPTION: {type(exc).__name__}: {exc}")
if hist.exists():
    hist.unlink()
if known.exists():
    known.unlink()

# --- №6: hardlink отбраковывается читателем запросов ---
# Имя smart-* должно содержать digest(серийник), поэтому оба имени жёсткой
# пары не могут быть валидными одновременно; проверка st_nlink должна стоять
# ДО разбора имени (как в отчёте: «S_ISREG true, обрабатывается дважды»).
a = REQ / f"smart-{digest('WWWW')}.json"
a.write_text(json.dumps({"disk": "WWWW", "test": "short"}))
b = REQ / "smart-hardlinked-twin.json"
os.link(a, b)
check("6: hardlink (st_nlink>1) отбракован read_request()", h.read_request(a) is None)
check("6: twin-имя тоже отбраковано", h.read_request(b) is None)
b.unlink()
a.unlink()
c = REQ / f"smart-{digest('VVVV')}.json"
c.write_text(json.dumps({"disk": "VVVV", "test": "short"}))
check("6: обычный файл (nlink==1) принимается", h.read_request(c) is not None)
c.unlink()

# --- №8: непустой каталог smart-*.json уходит в .rejected-* ---
bad_dir = REQ / f"smart-{digest('YYYY')}.json"
bad_dir.mkdir()
(bad_dir / "inside").write_text("x")
h.remove(bad_dir)
leftover = [p.name for p in REQ.iterdir() if p.name == f"smart-{digest('YYYY')}.json"]
check("8: каталог smart-*.json удалён из-под глоба", not leftover)
rejected = [p.name for p in REQ.iterdir() if p.name.startswith(".rejected-") and digest("YYYY") in p.name]
check("8: каталог переименован в .rejected-*", bool(rejected))
# и take_requests в этой ситуации не оставляет имя под PathExistsGlob
bad2 = REQ / f"smart-{digest('XXXX')}.json"
bad2.mkdir()
(bad2 / "inside").write_text("x")
h.take_requests()
leftover2 = [p.name for p in REQ.iterdir() if p.name == f"smart-{digest('XXXX')}.json"]
check("8: take_requests не оставляет каталог smart-*", not leftover2)

# --- №9: ct_path_to_host не выпускает путь за пределы смонтированного каталога ---
tank = TMP / "tank" / "data"
tank.mkdir(parents=True)
mounts = [(str(TMP / "tank" / "data"), "/data")]
check("9: обычный путь преобразуется",
      disc.ct_path_to_host("/data/x", mounts) == str(TMP / "tank" / "data" / "x"))
check("9: «/data/../etc» не выходит за пул",
      disc.ct_path_to_host("/data/../etc", mounts) is None)
check("9: «/data/../../etc/shadow» отбракован",
      disc.ct_path_to_host("/data/../../etc/shadow", mounts) is None)
check("9: «/data» (root монтирования) допустим",
      disc.ct_path_to_host("/data", mounts) == str(TMP / "tank" / "data"))
check("9: чужой префикс «/datax» по-прежнему None",
      disc.ct_path_to_host("/datax", mounts) is None)

print(f"\nFAILED={FAILED}")
sys.exit(1 if FAILED else 0)