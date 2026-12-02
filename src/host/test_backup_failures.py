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
    print(f"FAILS: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
