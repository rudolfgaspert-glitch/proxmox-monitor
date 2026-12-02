#!/usr/bin/env python3
"""Проверки network(): счётчики портов, мосты. Запуск: python3 -X utf8 src/host/test_network_collect.py"""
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


def make_fake_env(files: dict[str, str], commands: dict[str, str] | None = None) -> hc.FakeEnv:
    """Создаёт FakeEnv с манифестом во временной папке."""
    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"files": files, "commands": commands or {}}
        (Path(tmp) / "manifest.json").write_text(json.dumps(manifest))
        return hc.FakeEnv(tmp)


def main() -> int:
    # (а) у порта eno1 читаются все 4 счётчика, carrier_changes и mtu
    files = {
        "/sys/class/net/bonding_masters": "",
        "/sys/class/net/eno1/device": "",
        "/sys/class/net/eno1/operstate": "up\n",
        "/sys/class/net/eno1/speed": "10000\n",
        "/sys/class/net/eno1/statistics/rx_errors": "123\n",
        "/sys/class/net/eno1/statistics/tx_errors": "456\n",
        "/sys/class/net/eno1/statistics/rx_dropped": "789\n",
        "/sys/class/net/eno1/statistics/tx_dropped": "101\n",
        "/sys/class/net/eno1/carrier_changes": "42\n",
        "/sys/class/net/eno1/mtu": "1500\n",
    }
    env = make_fake_env(files)
    result = hc.Collector(env).network()
    check("(а) eno1 has rx_errors", any(p["name"] == "eno1" and p.get("rx_errors") == 123 for p in result))
    check("(а) eno1 has tx_errors", any(p["name"] == "eno1" and p.get("tx_errors") == 456 for p in result))
    check("(а) eno1 has rx_dropped", any(p["name"] == "eno1" and p.get("rx_dropped") == 789 for p in result))
    check("(а) eno1 has tx_dropped", any(p["name"] == "eno1" and p.get("tx_dropped") == 101 for p in result))
    check("(а) eno1 has carrier_changes", any(p["name"] == "eno1" and p.get("carrier_changes") == 42 for p in result))
    check("(а) eno1 has mtu", any(p["name"] == "eno1" and p.get("mtu") == 1500 for p in result))

    # (б) мост vmbr0 с IPv4 попадает в список с kind bridge
    files = {
        "/sys/class/net/bonding_masters": "",
        "/sys/class/net/vmbr0/device": "",  # мосты не имеют device, но glob ищет по device — не найдётся
        # используем glob vmbr* напрямую в коде
    }
    # Но FakeEnv.glob работает по files — добавим файлы для vmbr0
    files = {
        "/sys/class/net/bonding_masters": "",
        "/sys/class/net/eno1/device": "",
        "/sys/class/net/eno1/operstate": "up\n",
        "/sys/class/net/eno1/speed": "10000\n",
        "/sys/class/net/vmbr0/operstate": "up\n",
        "/sys/class/net/vmbr0/mtu": "1500\n",
    }
    commands = {
        "ip -4 -o addr show dev vmbr0": "2: vmbr0 inet 192.0.2.24/24 scope global vmbr0\n",
    }
    env = make_fake_env(files, commands)
    result = hc.Collector(env).network()
    bridge = next((p for p in result if p["name"] == "vmbr0"), None)
    check("(б) vmbr0 exists", bridge is not None)
    check("(б) vmbr0 kind is bridge", bridge and bridge.get("kind") == "bridge")
    check("(б) vmbr0 up is True", bridge and bridge.get("up") is True)
    check("(б) vmbr0 mtu is 1500", bridge and bridge.get("mtu") == 1500)
    check("(б) vmbr0 ipv4 is set", bridge and bridge.get("ipv4") == "192.0.2.24/24")

    # (в) порт без файлов statistics — полей нет, сбора не ломает
    files = {
        "/sys/class/net/bonding_masters": "",
        "/sys/class/net/eno2/device": "",
        "/sys/class/net/eno2/operstate": "up\n",
        "/sys/class/net/eno2/speed": "1000\n",
        # нет statistics/, нет carrier_changes, нет mtu
    }
    env = make_fake_env(files)
    result = hc.Collector(env).network()
    port = next((p for p in result if p["name"] == "eno2"), None)
    check("(в) eno2 exists", port is not None)
    check("(в) eno2 has no rx_errors", port and "rx_errors" not in port)
    check("(в) eno2 has no tx_errors", port and "tx_errors" not in port)
    check("(в) eno2 has no rx_dropped", port and "rx_dropped" not in port)
    check("(в) eno2 has no tx_dropped", port and "tx_dropped" not in port)
    check("(в) eno2 has no carrier_changes", port and "carrier_changes" not in port)
    check("(в) eno2 has no mtu", port and "mtu" not in port)

    # (г) мусор в файле счётчика → поля нет
    files = {
        "/sys/class/net/bonding_masters": "",
        "/sys/class/net/eno3/device": "",
        "/sys/class/net/eno3/operstate": "up\n",
        "/sys/class/net/eno3/speed": "1000\n",
        "/sys/class/net/eno3/statistics/rx_errors": "not_a_number\n",
        "/sys/class/net/eno3/statistics/tx_errors": "456\n",
        "/sys/class/net/eno3/statistics/rx_dropped": "789\n",
        "/sys/class/net/eno3/statistics/tx_dropped": "101\n",
        "/sys/class/net/eno3/carrier_changes": "bad\n",
        "/sys/class/net/eno3/mtu": "not_mtu\n",
    }
    env = make_fake_env(files)
    result = hc.Collector(env).network()
    port = next((p for p in result if p["name"] == "eno3"), None)
    check("(г) eno3 exists", port is not None)
    check("(г) eno3 has no rx_errors (bad value)", port and "rx_errors" not in port)
    check("(г) eno3 has tx_errors (good value)", port and port.get("tx_errors") == 456)
    check("(г) eno3 has rx_dropped (good value)", port and port.get("rx_dropped") == 789)
    check("(г) eno3 has tx_dropped (good value)", port and port.get("tx_dropped") == 101)
    check("(г) eno3 has no carrier_changes (bad value)", port and "carrier_changes" not in port)
    check("(г) eno3 has no mtu (bad value)", port and "mtu" not in port)

    # Дополнительная проверка: bond с slaves
    files = {
        "/sys/class/net/bonding_masters": "bond0\n",
        "/sys/class/net/bond0/device": "",
        "/sys/class/net/bond0/operstate": "up\n",
        "/sys/class/net/bond0/speed": "20000\n",
        "/sys/class/net/bond0/statistics/rx_errors": "10\n",
        "/sys/class/net/bond0/statistics/tx_errors": "20\n",
        "/sys/class/net/bond0/statistics/rx_dropped": "30\n",
        "/sys/class/net/bond0/statistics/tx_dropped": "40\n",
        "/sys/class/net/bond0/carrier_changes": "5\n",
        "/sys/class/net/bond0/mtu": "9000\n",
        "/proc/net/bonding/bond0": "Slave Interface: eno1\nSlave Interface: eno2\n",
        "/sys/class/net/eno1/device": "",
        "/sys/class/net/eno1/operstate": "up\n",
        "/sys/class/net/eno1/speed": "10000\n",
        "/sys/class/net/eno2/device": "",
        "/sys/class/net/eno2/operstate": "up\n",
        "/sys/class/net/eno2/speed": "10000\n",
    }
    env = make_fake_env(files)
    result = hc.Collector(env).network()
    bond = next((p for p in result if p["name"] == "bond0"), None)
    check("bond0 has kind bond", bond and bond.get("kind") == "bond")
    check("bond0 has slaves", bond and len(bond.get("slaves", [])) == 2)
    check("bond0 has rx_errors", bond and bond.get("rx_errors") == 10)
    check("bond0 has tx_errors", bond and bond.get("tx_errors") == 20)

    # Проверка лимита 32
    files = {"/sys/class/net/bonding_masters": ""}
    for i in range(40):
        files[f"/sys/class/net/eth{i}/device"] = ""
        files[f"/sys/class/net/eth{i}/operstate"] = "up\n"
        files[f"/sys/class/net/eth{i}/speed"] = "1000\n"
    env = make_fake_env(files)
    result = hc.Collector(env).network()
    check("limit 32 items", len(result) == 32)

    print(f"\nИТОГО: провалов {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())