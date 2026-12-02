#!/usr/bin/env python3
"""Проверки обработчика SMART-запросов nas_smart_test.py без настоящих дисков.

Запуск: python3 test_smart_test.py   (выход 0 — всё прошло)
zpool/smartctl подменяются: никакая команда на хосте не выполняется.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="pm-smart-"))
os.environ["NAS_MONITOR_DATA"] = str(TMP / "data")
os.environ["NAS_MONITOR_REQUESTS"] = str(TMP / "req")
(TMP / "data").mkdir()
REQ = TMP / "req"
REQ.mkdir()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nas_collector as col  # noqa: E402
import nas_discover as disc  # noqa: E402
import nas_smart_test as h  # noqa: E402

DISKS = [{"name": "sda", "device": "/dev/sda", "by_id": "/dev/disk/by-id/ata-A", "pool": "tank"},
         {"name": "sdb", "device": "/dev/sdb", "by_id": "/dev/disk/by-id/ata-B", "pool": "tank"}]
SERIAL = {"/dev/disk/by-id/ata-A": "SERA", "/dev/disk/by-id/ata-B": "SERB"}
CALLS: list[list[str]] = []
SCAN = {"state": "finished"}


def fake_run(cmd, timeout=30):
    CALLS.append(cmd)
    if cmd[:3] == ["smartctl", "-j", "-i"]:
        return 0, json.dumps({"serial_number": SERIAL.get(cmd[3], "")}), ""
    if cmd[:2] == ["smartctl", "-t"]:
        mins = 2 if cmd[2] == "short" else 300
        return 0, f"Testing has begun.\nPlease wait {mins} minutes for test to complete.\n", ""
    return 1, "", "unexpected"


col.run = fake_run
col.all_pool_disks = lambda pools: DISKS
col.collect_pool = lambda name: {"pool": name, "scan": dict(SCAN)}
disc.discover_pools = lambda: ["tank"]
h.subprocess.run = lambda *a, **k: None  # systemctl/systemd-run не вызываем

FAILED = 0


def check(name: str, cond: bool) -> None:
    global FAILED
    print(("PASS " if cond else "FAIL ") + name)
    FAILED += 0 if cond else 1


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def put(serial: str, test: str, body: object | None = None, name: str | None = None) -> Path:
    p = REQ / (name or f"smart-{digest(serial)}.json")
    p.write_text(json.dumps(body if body is not None else {"disk": serial, "test": test}))
    return p


def state() -> dict:
    return json.loads((TMP / "data" / "smart_test.json").read_text())


def tests_started() -> list[list[str]]:
    return [c for c in CALLS if c[:2] == ["smartctl", "-t"]]


def reset(clear_state: bool = True) -> None:
    CALLS.clear()
    for p in REQ.iterdir():
        p.unlink()
    if clear_state and (TMP / "data" / "smart_test.json").exists():
        (TMP / "data" / "smart_test.json").unlink()


# 1. один диск, short
reset(); put("SERA", "short"); h.main([])
check("запрос по диску: smartctl -t short по by-id из пула",
      tests_started() == [["smartctl", "-t", "short", "/dev/disk/by-id/ata-A"]])
check("файл запроса удалён", not list(REQ.iterdir()))
check("результат started", state()["last_request_result"] == "started")

# 2. повтор раньше 6 часов — отклонён
CALLS.clear(); put("SERA", "long"); h.main([])
check("тот же диск раньше 6 ч — тест не запускается", tests_started() == [])
check("результат cooldown", state()["last_request_result"] == "cooldown")

# 3. long, второй диск
reset(); put("SERB", "long"); h.main([])
check("long по второму диску", tests_started() == [["smartctl", "-t", "long", "/dev/disk/by-id/ata-B"]])

# 4. все диски через запросы по дискам
reset(); put("SERA", "short"); put("SERB", "short"); h.main([])
check("все диски: оба диска", len(tests_started()) == 2)

# 5. старый smart-test-all
reset(); (REQ / "smart-test-all").write_text("anything"); h.main([])
check("smart-test-all: short на всех дисках пулов",
      sorted(c[3] for c in tests_started()) == sorted(d["by_id"] for d in DISKS)
      and all(c[2] == "short" for c in tests_started()))

# 6. плохие запросы
reset()
put("SERA", "short", body={"disk": "SERA", "test": "short", "cmd": "rm -rf /"})
put("SERB", "rm", body={"disk": "SERB", "test": "rm"})
put("/dev/sda", "short", body={"disk": "/dev/sda", "test": "short"})
put("SERA", "short", name="smart-0000000000000000.json")
(REQ / "smart-garbage").write_text("x" * 2000)
os.symlink("/etc/passwd", REQ / f"smart-{digest('SERX')}.json")
h.main([])
check("лишний ключ, чужой тест, путь, неверное имя, мусор, симлинк — ничего не запущено",
      tests_started() == [])
check("все плохие файлы удалены (юнит не зациклится)", not list(REQ.iterdir()))
check("результат invalid", state()["last_request_result"] == "invalid")

# 7. неизвестный серийник
reset(); put("NOPE", "short"); h.main([])
check("серийник не из пула — не запускается", tests_started() == [] and state()["last_request_result"] == "unknown_disk")

# 8. scrub идёт — отклонено
reset(); SCAN["state"] = "in_progress"; SCAN["kind"] = "scrub"; put("SERA", "short"); h.main([])
check("во время scrub тест не запускается", tests_started() == [] and state()["last_request_result"] == "scrub_in_progress")
SCAN.clear(); SCAN["state"] = "finished"

# 9. временные и чужие файлы не трогаются
reset(); (REQ / ".smart-abc.tmp").write_text("{}"); (REQ / "other").write_text("x"); h.main([])
check("временный .smart-*.tmp и чужие файлы не трогаются",
      (REQ / ".smart-abc.tmp").exists() and (REQ / "other").exists() and tests_started() == [])

print(f"\nFAILED={FAILED}")
sys.exit(1 if FAILED else 0)
