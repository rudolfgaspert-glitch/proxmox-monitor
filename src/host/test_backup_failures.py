#!/usr/bin/env python3
"""Проверки _vzdump_failures: неудачные задания vzdump из /var/log/pve/tasks/index. Запуск: python -X utf8 test_backup_failures.py"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "webapp"))
import hm_collect as hc  # noqa: E402

INDEX_PATH = "/var/log/pve/tasks/index"
NOW = 0x6B0CDFAD + 7200.0
FAILS = 0


def check(name: str, cond: bool) -> None:
    global FAILS
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS += 1


def line(start: float, vmid: str, status: str) -> str:
    """Строка индекса: UPID с вмид (пусто = всё задание), конец задачи и статус."""
    start_hex = f"{int(start):08X}"
    end_hex = f"{int(start) + 1:08X}"
    return (f"UPID:pve:0010BBAA:00A70C5F:{start_hex}:vzdump:{vmid}:root@pam: "
            f"{end_hex} {status}")


def failures(lines: list[str]) -> list[dict]:
    """Прогон _vzdump_failures через FakeEnv с манифестом во временной папке."""
    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"files": {INDEX_PATH: "\n".join(lines) + "\n"}}
        (Path(tmp) / "manifest.json").write_text(json.dumps(manifest))
        env = hc.FakeEnv(tmp)
        return hc.Collector(env)._vzdump_failures(NOW)


FAIL_T = NOW - 3600
OK_T = NOW - 1800
FAIL_MSG = "could not activate storage 'nas-backup': storage 'nas-backup' is not online"


def main() -> int:
    check("(a) job failure, later job OK -> []",
          failures([line(FAIL_T, "", FAIL_MSG), line(OK_T, "", "OK")]) == [])
    check("(b) job failure, no later OK -> 1 entry",
          len(failures([line(FAIL_T, "", FAIL_MSG)])) == 1)
    check("(c) guest 110 failure, guest 110 OK -> []",
          failures([line(FAIL_T, "110", FAIL_MSG), line(OK_T, "110", "OK")]) == [])
    check("(d) guest 110 failure, only guest 111 OK -> 1 entry",
          len(failures([line(FAIL_T, "110", FAIL_MSG), line(OK_T, "111", "OK")])) == 1)
    check("(e) failure older than 48 h -> []",
          failures([line(NOW - 49 * 3600, "", FAIL_MSG)]) == [])
    check("(f) WARNINGS: 1 is success -> []",
          failures([line(FAIL_T, "110", "WARNINGS: 1")]) == [])
    check("(g) ERROR status still failure",
          len(failures([line(FAIL_T, "110", "ERROR: job errors")])) == 1)
    test_cpu()
    test_backup_cache()
    print(f"FAILS: {FAILS}")
    return 1 if FAILS else 0


def _stat(busy: int, idle: int) -> str:
    return f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 0 0 1 0 0 0 0 0 0\n"


def _env(files: dict, commands: dict):
    tmp = tempfile.TemporaryDirectory()
    (Path(tmp.name) / "manifest.json").write_text(json.dumps({"files": files, "commands": commands}))
    return tmp, hc.FakeEnv(tmp.name)


def test_cpu() -> None:
    tmp, env = _env({"/proc/stat": _stat(100, 900)}, {})
    with tmp:
        raw: dict = {}
        v1 = hc.Collector(env).cpu_pct({}, raw)
        check("cpu first sample -> since-boot 10.0", v1 == 10.0 and raw.get("host_cpu") == [1000.0, 900.0])
        env.files["/proc/stat"] = _stat(150, 950)  # +50 busy of +100
        v2 = hc.Collector(env).cpu_pct(raw, {})
        check("cpu delta -> 50.0", v2 == 50.0)
        env.files["/proc/stat"] = _stat(10, 90)  # counter reset
        v3 = hc.Collector(env).cpu_pct(raw, {})
        check("cpu reset -> since-boot 10.0", v3 == 10.0)


def test_backup_cache() -> None:
    cmd = {"pvesm status --content backup": "Name Type Status\nlocal dir active\nnas dir active\n",
           "pvesm list local --content backup":
           "Volid\nlocal:backup/vzdump-lxc-101-2026_11_20-03_00_01.tar.zst\n"}
    tmp, env = _env({}, cmd)  # "pvesm list nas" missing -> fails
    with tmp:
        old = {"ts": 1000.0, "last": {"102": {"ts": "2026-11-01T00:00:00+00:00", "storage": "nas"}}}
        out_raw: dict = {}
        res = hc.Collector(env).backups({"backups_cache": old}, out_raw)
        c = out_raw["backups_cache"]
        check("backup cache: failed store keeps old entry", "102" in res["last"] and "101" in res["last"])
        check("backup cache: ts not advanced on failure", c["ts"] == 1000.0)
        env.commands["pvesm list nas --content backup"] = "Volid\n"
        out_raw = {}
        hc.Collector(env).backups({"backups_cache": old}, out_raw)
        check("backup cache: full success advances ts", out_raw["backups_cache"]["ts"] > 1000.0)


if __name__ == "__main__":
    sys.exit(main())
