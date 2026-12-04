"""
Проверка присланного status.json по SCHEMA.md (schema=1).

Проверяются только типы, размеры и диапазоны. Ничего не исполняется; данные
потом читаются шаблонами с автоэкранированием.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

from .timeutil import parse_dt

NUM = (int, float)

# Верхнеуровневые ключи status.json, которые сохраняются (остальные отбрасываются).
KNOWN_KEYS = frozenset({"schema", "host", "cluster", "ip", "collected_at", "uptime_s", "cpu_pct", "load",
                        "cores", "mem", "temps_c", "ecc", "failed_units", "kernel_events_10m", "guests",
                        "flags", "cpu_model", "inventory", "storages", "allocation", "snapshots", "backups",
                        "network", "cert", "caps", "snap_results"})
FUTURE_SKEW_SECONDS = 300


def _num(value, lo: float, hi: float) -> bool:
    return (isinstance(value, NUM) and not isinstance(value, bool)
            and math.isfinite(float(value)) and lo <= float(value) <= hi)


def _str(value, maxlen: int, allow_empty: bool = True) -> bool:
    if isinstance(value, str) and any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return False  # управляющие символы (ANSI, \n, \r): log/echo-инъекция
    return (isinstance(value, str) and len(value) <= maxlen
            and (allow_empty or bool(value.strip())))


def _path_ok(value) -> bool:
    """Путь (cert.file и т.п.): относительный, без «..», управляющих символов и '\\'.

    Значение нигде не открывается — только показывается в UI; проверяем,
    что оно не вводит в заблуждение («../../etc/shadow», абсолютный путь).
    """
    if not isinstance(value, str) or not value or len(value) > 64:
        return False
    if any(ord(c) < 0x20 or ord(c) in (0x7F, ord("\\")) for c in value):
        return False
    if ".." in value.replace("\\", "/").split("/"):
        return False
    return not value.startswith(("/", "~"))


def _flags(value) -> bool:
    return (isinstance(value, list) and len(value) <= 20
            and all(_str(f, 40, allow_empty=False) for f in value))


def _container(c: dict) -> bool:
    if not isinstance(c, dict) or not _str(c.get("name"), 128, allow_empty=False):
        return False
    if not _str(c.get("state", ""), 32) or not _str(c.get("health", ""), 32):
        return False
    if not _num(c.get("restart_count", 0), 0, 1_000_000):
        return False
    for key in ("cpu_pct_core", "mem_mb", "disk_io_kbs"):
        if key in c and not _num(c[key], 0, 1_000_000):
            return False
    return _flags(c.get("flags", []))


def _guest(g: dict) -> bool:
    if not isinstance(g, dict) or g.get("type") not in ("lxc", "qemu"):
        return False
    if not isinstance(g.get("id"), int) or isinstance(g.get("id"), bool) or not 1 <= g["id"] <= 1_000_000_000:
        return False
    if not _str(g.get("name", ""), 128, allow_empty=False):
        return False
    if not _str(g.get("status", ""), 32):
        return False
    for key in ("cpu_pct_core", "mem_mb", "mem_alloc_mb", "disk_io_kbs", "net_kbs", "vcpus"):
        if key in g and not _num(g[key], 0, 1_000_000):
            return False
    if "responsive" in g and not isinstance(g["responsive"], bool):
        return False
    if "agent_ok" in g and g["agent_ok"] is not None and not isinstance(g["agent_ok"], bool):
        return False
    if not _flags(g.get("flags", [])):
        return False
    containers = g.get("containers", [])
    if not isinstance(containers, list) or len(containers) > 64:
        return False
    return all(_container(c) for c in containers)


def _ecc(rows) -> bool:
    if not isinstance(rows, list) or len(rows) > 64:
        return False
    for e in rows:
        if not isinstance(e, dict):
            return False
        if not _str(e.get("slot", ""), 64) or not _str(e.get("serial", ""), 64):
            return False
        if not _num(e.get("ce", 0), 0, 1_000_000_000):
            return False
        if not _num(e.get("ue", 0), 0, 1_000_000_000):
            return False
    return True


def strip_unknown(data: dict) -> dict:
    return {k: v for k, v in data.items() if k in KNOWN_KEYS}


def freshness_problem(new_iso: str, stored_iso: str | None,
                      now: datetime | None = None) -> tuple[int, str] | None:
    """None — можно сохранять; иначе (код HTTP, текст). Сохранённое «из будущего» не учитывается."""
    now = now or datetime.now(timezone.utc)
    limit = now + timedelta(seconds=FUTURE_SKEW_SECONDS)
    new = parse_dt(new_iso)
    if new is None:
        return None
    if new > limit:
        return 400, "collected_at в будущем (часы хоста спешат?)."
    stored = parse_dt(stored_iso)
    if stored is not None and stored > limit:
        stored = None
    if stored is not None and new < stored:
        return 409, "collected_at старше сохранённых данных."
    return None


def validate_status(data) -> str | None:
    """None — данные годны; иначе текст ошибки."""
    if not isinstance(data, dict):
        return "JSON должен быть объектом."
    if data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        return "Поддерживается только schema=1."
    if not _str(data.get("host"), 128, allow_empty=False):
        return "Поле host обязательно."
    if not isinstance(data.get("collected_at"), str) or parse_dt(data["collected_at"]) is None:
        return "Поле collected_at должно быть датой ISO 8601."
    if "ip" in data and data["ip"] is not None and not _str(data["ip"], 64):
        return "Поле ip слишком длинное."
    if "cpu_model" in data and not _str(data["cpu_model"], 128):
        return "Поле cpu_model слишком длинное."
    if "cluster" in data and not _cluster_ok(data["cluster"]):
        return "Поле cluster имеет неверный формат."
    for key, hi in (("uptime_s", 1e10), ("cpu_pct", 10000), ("cores", 100000)):
        if key in data and not _num(data[key], 0, hi):
            return f"Поле {key} вне диапазона."
    if "load" in data:
        load = data["load"]
        if (not isinstance(load, list) or len(load) > 3
                or not all(_num(v, 0, 1_000_000) for v in load)):
            return "Поле load должно быть списком до 3 чисел."
    if "mem" in data:
        mem = data["mem"]
        if (not isinstance(mem, dict) or not _num(mem.get("total_mb", 0), 0, 1e9)
                or not _num(mem.get("used_mb", 0), 0, 1e9)):
            return "Поле mem должно содержать total_mb и used_mb."
    for key in ("temps_c", "kernel_events_10m"):
        if key in data:
            block = data[key]
            if (not isinstance(block, dict) or len(block) > 32
                    or not all(v is None or _num(v, -1000, 1_000_000) for v in block.values())):
                return f"Поле {key} должно быть объектом чисел."
    if "ecc" in data and not _ecc(data["ecc"]):
        return "Поле ecc имеет неверный формат."
    if "failed_units" in data:
        units = data["failed_units"]
        if (not isinstance(units, list) or len(units) > 200
                or not all(_str(u, 200) for u in units)):
            return "Поле failed_units имеет неверный формат."
    if "flags" in data and not _flags(data["flags"]):
        return "Поле flags имеет неверный формат."
    guests = data.get("guests", [])
    if not isinstance(guests, list) or len(guests) > 512:
        return "Поле guests должно быть списком до 512 гостей."
    if not all(_guest(g) for g in guests):
        return "Один из гостей имеет неверный формат."
    return _validate_extras(data)


# --- Блоки 1.1: хранилища, снимки, копии, сеть, сертификат, задания снимков ---

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SNAP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
_GTYPES = ("lxc", "qemu")


def _iso_or_none(v) -> bool:
    return v is None or (isinstance(v, str) and len(v) <= 40 and parse_dt(v) is not None)


def _list_of(v, n: int, item) -> bool:
    return isinstance(v, list) and len(v) <= n and all(isinstance(x, dict) and item(x) for x in v)


def _gid(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 999_999_999


def _validate_extras(data: dict) -> str | None:
    checks = {
        "inventory": lambda v: _list_of(v, 512, lambda x: x.get("type") in _GTYPES and _gid(x.get("id"))
                                        and _str(x.get("name", ""), 128) and _str(x.get("status", ""), 16)
                                        and isinstance(x.get("snap", True), bool)
                                        and x.get("snap_why", "") in ("", "bind", "storage")
                                        and (x.get("started") is None or _num(x.get("started"), 0, 4e9))),
        "storages": lambda v: _list_of(v, 64, lambda x: isinstance(x.get("name"), str) and bool(_NAME_RE.match(x["name"]))
                                       and _str(x.get("type", ""), 32) and isinstance(x.get("active", False), bool)
                                       and _num(x.get("total_gb", 0), 0, 1e9) and _num(x.get("used_gb", 0), 0, 1e9)
                                       and _num(x.get("pct", 0), 0, 1000)),
        "allocation": lambda v: isinstance(v, dict) and len(v) <= 16 and all(
            isinstance(k, str) and _num(x, 0, 1e9) for k, x in v.items()),
        "snapshots": lambda v: _list_of(v, 512, lambda x: x.get("type") in _GTYPES and _gid(x.get("id"))
                                        and _str(x.get("guest", ""), 128) and isinstance(x.get("name"), str)
                                        and bool(_SNAP_RE.match(x["name"])) and _iso_or_none(x.get("ts"))
                                        and isinstance(x.get("by_monitor", False), bool)),
        "backups": _backups_ok,
        "network": lambda v: _list_of(v, 32, _net_ok),
        "cert": lambda v: v is None or (isinstance(v, dict) and _path_ok(v.get("file", ""))
                                        and _iso_or_none(v.get("not_after"))
                                        and _num(v.get("days_left", 0), -100_000, 100_000)),
        "caps": lambda v: isinstance(v, list) and len(v) <= 8 and all(x in ("snapshots",) for x in v),
        "snap_results": lambda v: _list_of(v, 20, lambda x: _str(x.get("task", ""), 16) and _iso_or_none(x.get("ts"))
                                           and x.get("action") in ("create", "delete", "?")
                                           and x.get("type") in ("lxc", "qemu", "?") and _gid(x.get("vmid", 0))
                                           and _str(x.get("name", ""), 40) and isinstance(x.get("ok"), bool)
                                           and _str(x.get("msg", ""), 200)),
    }
    for key, ok in checks.items():
        if key in data and not ok(data[key]):
            return f"Поле {key} имеет неверный формат."
    return None


def _cluster_ok(v) -> bool:
    return isinstance(v, dict) and isinstance(v.get("name"), str) and bool(_NAME_RE.match(v["name"]))


def _net_ok(x: dict) -> bool:
    if not isinstance(x, dict):
        return False
    if not isinstance(x.get("name"), str) or not bool(_NAME_RE.match(x["name"])):
        return False
    if x.get("kind") not in ("nic", "bond", "bridge"):
        return False
    if not isinstance(x.get("up", False), bool):
        return False
    if x.get("speed_mbps") is not None and not _num(x["speed_mbps"], 0, 10_000_000):
        return False
    # new optional counters: int 0..10**15, not bool
    for key in ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped", "carrier_changes"):
        if key in x and not (isinstance(x[key], int) and not isinstance(x[key], bool) and 0 <= x[key] <= 10**15):
            return False
    # mtu: int 68..65535
    if "mtu" in x and not (isinstance(x["mtu"], int) and not isinstance(x["mtu"], bool) and 68 <= x["mtu"] <= 65535):
        return False
    # ipv4: str <= 18 chars, format a.b.c.d or a.b.c.d/nn
    if "ipv4" in x:
        ipv4 = x["ipv4"]
        if not isinstance(ipv4, str) or len(ipv4) > 18:
            return False
        # basic format check: a.b.c.d or a.b.c.d/nn
        if not re.match(r"^(\d{1,3}\.){3}\d{1,3}(/\d{1,2})?$", ipv4):
            return False
        # validate octets
        parts = ipv4.split("/")[0].split(".")
        if not all(0 <= int(p) <= 255 for p in parts):
            return False
        if "/" in ipv4:
            cidr = int(ipv4.split("/")[1])
            if not 0 <= cidr <= 32:
                return False
    # slaves: only for bond, list of {name, up}
    slaves = x.get("slaves", [])
    if not isinstance(slaves, list) or len(slaves) > 16:
        return False
    for s in slaves:
        if not isinstance(s, dict):
            return False
        if not _str(s.get("name", ""), 64) or not isinstance(s.get("up", False), bool):
            return False
    return True


def _backups_ok(v) -> bool:
    if not isinstance(v, dict):
        return False
    last = v.get("last", {})
    if not isinstance(last, dict) or len(last) > 512:
        return False
    for k, x in last.items():
        if not (isinstance(k, str) and k.isdigit() and len(k) <= 9 and isinstance(x, dict)
                and _iso_or_none(x.get("ts")) and _str(x.get("storage", ""), 64)):
            return False
    exc = v.get("excluded", [])
    if not isinstance(exc, list) or len(exc) > 512 or not all(_gid(i) for i in exc):
        return False
    return _list_of(v.get("failed", []), 20, lambda x: _iso_or_none(x.get("ts"))
                    and _str(x.get("id", ""), 9) and _str(x.get("status", ""), 120))
