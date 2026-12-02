#!/usr/bin/env python3
"""Проверки кодов возврата (_vm_agent, _lxc_responsive) и порогов замеров. Запуск: python3 -X utf8 src/host/test_collect_flags.py"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hm_collect as hc  # noqa: E402

FAILS = 0


def check(name: str, cond: bool) -> None:
    global FAILS
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS += 1


def make_fake_env(commands: dict[str, str], rcs: dict[str, int]) -> hc.FakeEnv:
    """Создаёт FakeEnv с манифестом во временной папке и кодами возврата."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "manifest.json").write_text(json.dumps({"commands": commands}))
        env = hc.FakeEnv(tmp)
    env.rcs = rcs
    return env


def main() -> int:
    ping = "qm agent 101 ping"
    # (1) _vm_agent: разбор текста и кода возврата
    env = make_fake_env({ping: "QEMU guest agent is not running"}, {ping: 255})
    check("(1) agent not running rc 255 -> None", hc.Collector(env)._vm_agent("101") is None)

    env = make_fake_env({ping: "got timeout"}, {ping: 255})
    check("(1) agent got timeout rc 255 -> False", hc.Collector(env)._vm_agent("101") is False)

    env = make_fake_env({ping: '{"return":true}'}, {ping: 0})
    check("(1) agent return true -> True", hc.Collector(env)._vm_agent("101") is True)

    env = make_fake_env({ping: "No QEMU guest agent configured"}, {ping: 255})
    check("(1) agent not configured -> None", hc.Collector(env)._vm_agent("101") is None)

    # (2) _lxc_responsive: код возврата pct exec
    cmd = "pct exec 105 -- true"
    env = make_fake_env({cmd: ""}, {cmd: 255})
    check("(2) lxc rc 255 -> False", hc.Collector(env)._lxc_responsive("105") is False)

    env = make_fake_env({cmd: ""}, {cmd: 0})
    check("(2) lxc rc 0 -> True", hc.Collector(env)._lxc_responsive("105") is True)

    # (3) пороги при замере раз в 2 мин
    check("(3) LOOP_MIN_SAMPLES == 16", hc.LOOP_MIN_SAMPLES == 16)
    check("(3) VM_HUNG_SAMPLES == 6", hc.VM_HUNG_SAMPLES == 6)
    check("(3) UNHEALTHY_SAMPLES == 4", hc.UNHEALTHY_SAMPLES == 4)

    print(f"\nИТОГО: провалов {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
