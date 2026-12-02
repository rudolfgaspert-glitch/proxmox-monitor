#!/usr/bin/env python3
"""Проверки поля cluster: сборщик (corosync.conf) и validate_status. Запуск: python3 test_cluster.py"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "webapp"))
import hm_collect as hc  # noqa: E402
from core.ingest import validate_status  # noqa: E402

COROSYNC = """totem {
  cluster_name: lab
  config_version: 3
  version: 2
}
"""
FAILS = 0


class StubEnv:
    """Только чтение файлов: в files — путь -> текст."""

    def __init__(self, files: dict[str, str]):
        self.files = files

    def read(self, path: str) -> tuple[bool, str]:
        if path in self.files:
            return True, self.files[path]
        return False, ""


def check(name: str, cond: bool) -> None:
    global FAILS
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS += 1


def status(**extra) -> dict:
    data = {"schema": 1, "host": "pve1", "collected_at": "2026-12-01T10:00:00+00:00"}
    data.update(extra)
    return data


def main() -> int:
    check("corosync cluster_name -> cluster name",
          hc.Collector(StubEnv({hc.COROSYNC_PATH: COROSYNC})).cluster_name() == "lab")
    check("missing corosync.conf -> no name",
          hc.Collector(StubEnv({})).cluster_name() is None)
    check("corosync without cluster_name -> no name",
          hc.Collector(StubEnv({hc.COROSYNC_PATH: "totem {\n  version: 2\n}\n"})).cluster_name() is None)
    nested = "totem {\n  interface {\n    linknumber: 0\n  }\n  cluster_name: lab\n}\n"
    check("corosync nested interface block before cluster_name",
          hc.Collector(StubEnv({hc.COROSYNC_PATH: nested})).cluster_name() == "lab")
    check("validate_status accepts cluster {name: lab}",
          validate_status(status(cluster={"name": "lab"})) is None)
    check("validate_status accepts status without cluster",
          validate_status(status()) is None)
    check("validate_status rejects cluster not a dict",
          validate_status(status(cluster="lab")) is not None)
    check("validate_status rejects name a:b",
          validate_status(status(cluster={"name": "a:b"})) is not None)
    check("validate_status rejects name of 65 chars",
          validate_status(status(cluster={"name": "a" * 65})) is not None)
    return 1 if FAILS else 0


if __name__ == "__main__":
    code = main()
    print("OK" if code == 0 else f"FAILED: {FAILS}")
    sys.exit(code)
