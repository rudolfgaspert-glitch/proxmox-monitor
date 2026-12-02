#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NAS SNMP Collector — состояние внешних NAS (Synology, QNAP, любой с HOST-RESOURCES-MIB).

Работает в CT веба по таймеру proxmox-monitor-snmp.timer от пользователя pmmon:
    python3 /opt/proxmox-monitor-web/collectors/snmp_collect.py --state-dir /var/lib/proxmox-monitor
читает snmp-nas.json (адреса) и snmp-secrets.json (0600, ключи), пишет
snmp/<key>.json (0640) атомарно. Опрос — утилиты net-snmp (snmpget,
snmpbulkwalk) списком argv без shell. Секреты никогда не попадают в argv:
только во временный snmp.conf (0600, каталог 0700) через SNMPCONFPATH,
который удаляется сразу после опроса.

OID (по MIB-гайдам производителей):
  Synology SYNOLOGY-SYSTEM/DISK/RAID-MIB  .1.3.6.1.4.1.6574.{1,2,3}
  QNAP NAS-MIB                            .1.3.6.1.4.1.24681.1.2
  generic: SNMPv2-MIB, IF-MIB, HOST-RESOURCES-MIB (hrStorage)
Проверено на записанных ответах (tests/test_snmp_collect.py), на живом NAS — нет.

Только стандартная библиотека Python 3.11.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

CMD_TIMEOUT = 10         # секунд на внешнюю команду (внутри -t 2 -r 1)
CMD_RETRIES = 1          # повторов при ошибке
KEY_RE = re.compile(r"^[a-z0-9-]{1,32}$")
SECRET_RE = re.compile(r"^[\x21-\x7e]{1,128}$")   # печатные ASCII без пробелов
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PROFILES = ("synology", "qnap", "generic")
AUTH_PROTOS = ("SHA", "SHA-256")
PRIV_PROTOS = ("AES",)
TEMP_HIGH_C = 55

PRIVATE_NETWORKS = [ipaddress.IPv4Network(n) for n in
                    ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")]

# Общие опции: числовые OID (-On), без типов (-OQ / -Oqv), числовые enum (-Oe),
# сырые тики (-Ot), без единиц (-OU); короткий таймаут — повторы делаем сами.
BASE_OPTS = ["-t", "2", "-r", "1"]
GET_OPTS = ["-Oqvet"]
WALK_OPTS = ["-OnQetU"]

SYS_DESCR = ".1.3.6.1.2.1.1.1.0"
SYS_UPTIME = ".1.3.6.1.2.1.1.3.0"
IF_ENTRY = ".1.3.6.1.2.1.2.2.1"
HR_STORAGE_ENTRY = ".1.3.6.1.2.1.25.2.3.1"
HR_FIXED_DISK = ".1.3.6.1.2.1.25.2.1.4"

SYNO = ".1.3.6.1.4.1.6574"
QNAP = ".1.3.6.1.4.1.24681.1.2"


# --- Проверка конфига ----------------------------------------------------------


def validate_host(host: str) -> tuple[bool, str]:
    try:
        ip = ipaddress.IPv4Address(host)
    except (ipaddress.AddressValueError, ValueError):
        return False, "not an IPv4 address"
    if any(ip in net for net in PRIVATE_NETWORKS):
        return True, ""
    return False, "public address not allowed"


def validate_nas(nas: Any, prefix: str = "nas") -> list[str]:
    if not isinstance(nas, dict):
        return [f"{prefix}: not an object"]
    errors: list[str] = []
    key = nas.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        errors.append(f"{prefix}.key: invalid (must match [a-z0-9-]{{1,32}})")
    host = nas.get("host")
    ok, err = validate_host(host) if isinstance(host, str) else (False, "missing")
    if not ok:
        errors.append(f"{prefix}.host: {err}")
    if nas.get("profile") not in PROFILES:
        errors.append(f"{prefix}.profile: must be one of {PROFILES}")
    v3, v2c = nas.get("v3"), nas.get("v2c")
    if v3 is not None and v2c is not None:
        errors.append(f"{prefix}: cannot have both v3 and v2c")
    elif isinstance(v3, dict):
        if not USER_RE.match(str(v3.get("user") or "")):
            errors.append(f"{prefix}.v3.user: required, [A-Za-z0-9._-]{{1,64}}")
        if v3.get("auth_proto") not in AUTH_PROTOS:
            errors.append(f"{prefix}.v3.auth_proto: must be SHA or SHA-256")
        if v3.get("priv_proto") not in PRIV_PROTOS:
            errors.append(f"{prefix}.v3.priv_proto: must be AES")
        for f in ("auth_key", "priv_key"):
            val = v3.get(f)
            if not isinstance(val, str) or not SECRET_RE.match(val) or len(val) < 8:
                errors.append(f"{prefix}.v3.{f}: 8-128 printable chars, no spaces")
    elif isinstance(v2c, dict):
        if not isinstance(v2c.get("community"), str) or not SECRET_RE.match(v2c["community"]):
            errors.append(f"{prefix}.v2c.community: 1-128 printable chars, no spaces")
    else:
        errors.append(f"{prefix}: must have either v3 or v2c")
    return errors


def validate_config(config: Any) -> tuple[bool, list[str]]:
    if not isinstance(config, dict) or not isinstance(config.get("nas"), list):
        return False, ["missing or invalid 'nas' list"]
    errors: list[str] = []
    seen: set[str] = set()
    for i, nas in enumerate(config["nas"]):
        errors += validate_nas(nas, f"nas[{i}]")
        key = nas.get("key") if isinstance(nas, dict) else None
        if key in seen:
            errors.append(f"nas[{i}].key: duplicate '{key}'")
        seen.add(key)
    return not errors, errors


def config_from_state_dir(state_dir: Path) -> dict[str, Any]:
    """snmp-nas.json (без секретов) + snmp-secrets.json (0600) → конфиг сборщика."""
    def load(name: str) -> Any:
        try:
            return json.loads((state_dir / name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
    raw = load("snmp-nas.json")
    secrets = load("snmp-secrets.json")
    secrets = secrets if isinstance(secrets, dict) else {}
    items = raw.get("nas") if isinstance(raw, dict) else None
    out = []
    for n in items if isinstance(items, list) else []:
        if not isinstance(n, dict) or not n.get("key"):
            continue
        item = {"key": n["key"], "host": n.get("host"), "profile": n.get("profile")}
        sec = secrets.get(n["key"])
        if isinstance(sec, dict):
            for part in ("v3", "v2c"):
                if isinstance(sec.get(part), dict):
                    item[part] = sec[part]
        out.append(item)
    return {"nas": out}


# --- Запуск net-snmp ------------------------------------------------------------


def run_snmp_cmd(argv: list[str], env: dict[str, str] | None = None) -> tuple[bool, str, str]:
    """Выполнить команду net-snmp. Возвращает (ok, stdout, stderr)."""
    last_err = ""
    for attempt in range(CMD_RETRIES + 1):
        try:
            res = subprocess.run(argv, capture_output=True, text=True,
                                 timeout=CMD_TIMEOUT, env=env, check=False)
            if res.returncode == 0:
                return True, res.stdout, res.stderr
            last_err = res.stderr.strip()[:200] or f"exit code {res.returncode}"
        except subprocess.TimeoutExpired:
            last_err = f"timeout after {CMD_TIMEOUT}s"
        except FileNotFoundError:
            return False, "", f"not found: {argv[0]}"
        except OSError as exc:
            last_err = str(exc)
        if attempt < CMD_RETRIES:
            time.sleep(0.5)
    return False, "", last_err


class Snmp:
    """Опрос одного NAS: версия в argv, секреты — только в snmp.conf."""

    def __init__(self, host: str, version_args: list[str], env: dict[str, str]):
        self.host, self.version_args, self.env = host, version_args, env

    def get(self, oid: str) -> Optional[str]:
        argv = ["snmpget", *GET_OPTS, *BASE_OPTS, *self.version_args, self.host, oid]
        ok, out, _err = run_snmp_cmd(argv, self.env)
        if not ok:
            return None
        val = unquote(out.strip())
        if not val or val.startswith(("No Such", "No more")):
            return None
        return val

    def table(self, entry_oid: str) -> dict[str, dict[str, str]]:
        """Таблица SNMP: {индекс: {колонка: значение}} по строкам <entry>.<col>.<idx> = v."""
        argv = ["snmpbulkwalk", *WALK_OPTS, *BASE_OPTS, *self.version_args, self.host, entry_oid]
        ok, out, _err = run_snmp_cmd(argv, self.env)
        return parse_table(out, entry_oid) if ok else {}


def unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        val = val[1:-1]
    return val.strip()


def parse_table(text: str, entry_oid: str) -> dict[str, dict[str, str]]:
    base = entry_oid.rstrip(".") + "."
    rows: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        oid, sep, val = line.partition(" = ")
        oid = oid.strip()
        if not sep or not oid.startswith(base):
            continue
        col, _, idx = oid[len(base):].partition(".")
        if col.isdigit() and idx:
            rows.setdefault(idx, {})[col] = unquote(val)
    return rows


def to_int(val: Any) -> Optional[int]:
    m = re.match(r"^\s*(-?\d+)", str(val or ""))
    return int(m.group(1)) if m else None


def size_to_gb(val: Any) -> Optional[float]:
    """QNAP пишет размеры строкой: «1.79 TB», «512 GB», «900.5 MB»."""
    m = re.match(r"^\s*([\d.]+)\s*([KMGTP]?)B?", str(val or ""), re.I)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    mult = {"": 1 / 1024 ** 3, "K": 1 / 1024 ** 2, "M": 1 / 1024, "G": 1, "T": 1024, "P": 1024 ** 2}
    return num * mult[m.group(2).upper()]


def _sorted(rows: dict[str, dict[str, str]]):
    return sorted(rows.items(), key=lambda kv: [int(p) if p.isdigit() else 0 for p in kv[0].split(".")])


def _volume(name: str, total_gb: Optional[float], used_gb: Optional[float], status: str, raid: str = "") -> dict:
    vol: dict[str, Any] = {"name": name or "?", "status": status}
    if raid:
        vol["raid"] = raid
    if total_gb and total_gb > 0 and used_gb is not None and used_gb >= 0:
        vol["total_gb"] = round(total_gb)
        vol["used_gb"] = round(used_gb)
        vol["pct"] = min(100, round(used_gb * 100 / total_gb))
    return vol


# --- Общие части ---------------------------------------------------------------


def collect_ifaces(s: Snmp) -> list[dict[str, Any]]:
    out = []
    for idx, row in _sorted(s.table(IF_ENTRY)):
        name = row.get("2") or f"if{idx}"
        if name == "lo" or name.startswith("lo:"):
            continue
        iface: dict[str, Any] = {"name": name, "up": row.get("8") == "1"}
        speed = to_int(row.get("5"))
        if speed:
            iface["speed_mbps"] = speed // 1_000_000
        out.append(iface)
    return out


def collect_hr_volumes(s: Snmp) -> list[dict[str, Any]]:
    """HOST-RESOURCES-MIB hrStorage: файловые системы фиксированных дисков."""
    vols = []
    for _idx, row in _sorted(s.table(HR_STORAGE_ENTRY)):
        if row.get("2") != HR_FIXED_DISK:
            continue
        unit, size, used = to_int(row.get("4")), to_int(row.get("5")), to_int(row.get("6"))
        if not unit or size is None or used is None or size <= 0 or used < 0:
            continue
        gb = unit / 1024 ** 3
        vols.append(_volume(row.get("3") or "?", size * gb, used * gb, "ok"))
    return vols


# --- Synology --------------------------------------------------------------------

SYNO_DISK_STATUS = {"1": "ok", "2": "ok", "3": "warn", "4": "fail", "5": "fail"}
SYNO_DISK_HEALTH = {"1": "ok", "2": "warn", "3": "fail", "4": "fail"}
SYNO_RAID_STATUS = {"1": "ok", "11": "degraded", "12": "failed", "2": "rebuilding"}


def collect_synology(s: Snmp) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for field, oid in (("model", f"{SYNO}.1.5.1.0"), ("serial", f"{SYNO}.1.5.2.0"),
                       ("firmware", f"{SYNO}.1.5.3.0")):
        val = s.get(oid)
        if val:
            data[field] = val
    system = s.get(f"{SYNO}.1.1.0")
    if system is not None:
        data["system_ok"] = system == "1"
    temp = to_int(s.get(f"{SYNO}.1.2.0"))
    if temp is not None:
        data["temps_c"] = {"system": temp}
    fans = []
    for name, oid in (("system", f"{SYNO}.1.4.1.0"), ("cpu", f"{SYNO}.1.4.2.0")):
        val = s.get(oid)
        if val is not None:
            fans.append({"name": name, "status": "ok" if val == "1" else "fail"})
    if fans:
        data["fans"] = fans

    disks = []
    for idx, row in _sorted(s.table(f"{SYNO}.2.1.1")):
        disk: dict[str, Any] = {"slot": row.get("2") or row.get("12") or idx,
                                "model": row.get("3") or "?",
                                "status": SYNO_DISK_STATUS.get(row.get("5", ""), "?")}
        t = to_int(row.get("6"))
        if t is not None:
            disk["temp_c"] = t
        # diskHealthStatus есть с DSM 7.1; на старых — SMART неизвестен.
        disk["smart"] = SYNO_DISK_HEALTH.get(row.get("13", ""), "?")
        disks.append(disk)
    if disks:
        data["disks"] = disks

    vols = []
    for idx, row in _sorted(s.table(f"{SYNO}.3.1.1")):
        total, free = to_int(row.get("5")), to_int(row.get("4"))
        st = row.get("3", "")
        status = SYNO_RAID_STATUS.get(st, "ok" if st in ("3", "4", "7", "8", "13", "14") else "?")
        total_gb = total / 1024 ** 3 if total else None
        used_gb = (total - free) / 1024 ** 3 if total and free is not None else None
        vols.append(_volume(row.get("2") or f"vol{idx}", total_gb, used_gb, status))
    if vols:
        data["volumes"] = vols
    return data


# --- QNAP --------------------------------------------------------------------------

QNAP_DISK_STATUS = {"0": "ok", "-4": "warn", "-6": "fail", "-9": "fail"}


def qnap_smart(val: str) -> str:
    v = (val or "").strip().lower()
    if v in ("good", "normal"):
        return "ok"
    if v == "warning":
        return "warn"
    if v in ("abnormal", "bad", "error"):
        return "fail"
    return "?"


def qnap_volume_status(val: str) -> str:
    v = (val or "").strip().lower()
    if v in ("ready", "normal", "good"):
        return "ok"
    if "rebuild" in v or "sync" in v:
        return "rebuilding"
    if "degrad" in v:
        return "degraded"
    if any(w in v for w in ("fail", "crash", "error", "not active", "unmount")):
        return "failed"
    return "?"


def collect_qnap(s: Snmp) -> dict[str, Any]:
    data: dict[str, Any] = {}
    model = s.get(f"{QNAP}.12.0")
    if model:
        data["model"] = model
    temps = {}
    for name, oid in (("cpu", f"{QNAP}.5.0"), ("system", f"{QNAP}.6.0")):
        t = to_int(s.get(oid))
        if t is not None:
            temps[name] = t
    if temps:
        data["temps_c"] = temps
    fans = []
    for idx, row in _sorted(s.table(f"{QNAP}.15.1")):
        rpm = to_int(row.get("3"))
        fan: dict[str, Any] = {"name": row.get("2") or f"fan{idx}"}
        if rpm is not None:
            fan["rpm"] = rpm
            fan["status"] = "ok" if rpm > 0 else "fail"
        fans.append(fan)
    if fans:
        data["fans"] = fans

    disks = []
    for idx, row in _sorted(s.table(f"{QNAP}.11.1")):
        if row.get("4") == "-5":          # слот пуст
            continue
        disk: dict[str, Any] = {"slot": row.get("2") or idx, "model": row.get("5") or "?",
                                "status": QNAP_DISK_STATUS.get(row.get("4", ""), "?"),
                                "smart": qnap_smart(row.get("7", ""))}
        t = to_int(row.get("3"))
        if t is not None:
            disk["temp_c"] = t
        disks.append(disk)
    if disks:
        data["disks"] = disks

    vols = []
    for idx, row in _sorted(s.table(f"{QNAP}.17.1")):
        total, free = size_to_gb(row.get("4")), size_to_gb(row.get("5"))
        used = total - free if total is not None and free is not None else None
        vols.append(_volume(row.get("2") or f"vol{idx}", total, used,
                            qnap_volume_status(row.get("6", "")), row.get("3", "")))
    if vols:
        data["volumes"] = vols
    return data


def collect_generic(s: Snmp) -> dict[str, Any]:
    vols = collect_hr_volumes(s)
    return {"volumes": vols} if vols else {}


COLLECTORS = {"synology": collect_synology, "qnap": collect_qnap, "generic": collect_generic}


# --- Временный snmp.conf -----------------------------------------------------------


class SnmpConf:
    """Временный каталог 0700 с snmp.conf 0600; окружение для net-snmp."""

    def __init__(self, nas: dict[str, Any]):
        self.nas = nas
        self.tmpdir: Optional[str] = None
        self.path: Optional[str] = None

    def __enter__(self) -> dict[str, str]:
        self.tmpdir = tempfile.mkdtemp(prefix="snmpconf-")
        os.chmod(self.tmpdir, 0o700)
        self.path = os.path.join(self.tmpdir, "snmp.conf")
        lines = []
        if isinstance(self.nas.get("v3"), dict):
            v3 = self.nas["v3"]
            lines += [f"defSecurityName {v3['user']}", f"defAuthType {v3['auth_proto']}",
                      f"defAuthPassphrase {v3['auth_key']}", f"defPrivType {v3['priv_proto']}",
                      f"defPrivPassphrase {v3['priv_key']}", "defSecurityLevel authPriv",
                      "defVersion 3"]
        else:
            lines += [f"defCommunity {self.nas['v2c']['community']}", "defVersion 2c"]
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ")}
        env.update({"SNMPCONFPATH": self.tmpdir, "SNMP_PERSISTENT_DIR": self.tmpdir,
                    "MIBS": "", "HOME": self.tmpdir})
        return env

    def __exit__(self, *_exc) -> None:
        if self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)


# --- Сбор одного NAS ---------------------------------------------------------------


def compute_flags(result: dict[str, Any]) -> list[str]:
    flags = list(result.get("flags") or [])

    def add(f: str) -> None:
        if f not in flags:
            flags.append(f)

    if result.get("system_ok") is False:
        add("system-fail")
    for fan in result.get("fans") or []:
        if fan.get("status") == "fail":
            add("fan-fail")
    for disk in result.get("disks") or []:
        t = disk.get("temp_c")
        if isinstance(t, int) and t >= TEMP_HIGH_C:
            add("temp-high")
        states = (disk.get("status"), disk.get("smart"))
        if "fail" in states:
            add("disk-fail")
        elif "warn" in states:
            add("disk-warn")
    for vol in result.get("volumes") or []:
        st = vol.get("status")
        if st == "failed":
            add("raid-failed")
        elif st in ("degraded", "rebuilding"):
            add("raid-degraded")
        pct = vol.get("pct")
        if isinstance(pct, int):
            if pct >= 90:
                add("volume-90")
            elif pct >= 80:
                add("volume-80")
    return flags


def collect_nas(nas: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "key": nas["key"], "host": nas["host"], "profile": nas["profile"],
        "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reachable": False, "flags": [],
    }
    is_v3 = isinstance(nas.get("v3"), dict)
    result["snmp_version"] = "3" if is_v3 else "2c"
    if not is_v3:
        result["flags"].append("insecure-v2c")
    version_args = ["-v", "3", "-l", "authPriv"] if is_v3 else ["-v", "2c"]
    with SnmpConf(nas) as env:
        s = Snmp(nas["host"], version_args, env)
        descr = s.get(SYS_DESCR)
        if descr is None:
            result["flags"].append("nas-unreachable")
            return result
        result["reachable"] = True
        result["model"] = descr[:120]
        ticks = to_int(s.get(SYS_UPTIME))
        if ticks is not None:
            result["uptime_s"] = ticks // 100
        result.update(COLLECTORS[nas["profile"]](s))
        ifaces = collect_ifaces(s)
        if ifaces:
            result["ifaces"] = ifaces
    result["flags"] = compute_flags(result)
    return result


def atomic_write_json(path: Path, data: Any, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(config: dict[str, Any], out_dir: Path) -> tuple[int, list[str]]:
    """Опросить все NAS. Неверный NAS пропускается, остальные опрашиваются."""
    if not isinstance(config, dict) or not isinstance(config.get("nas"), list):
        return 1, ["missing or invalid 'nas' list"]
    failures, errors = 0, []
    seen: set[str] = set()
    for i, nas in enumerate(config["nas"]):
        errs = validate_nas(nas, f"nas[{i}]")
        if not errs and nas["key"] in seen:
            errs = [f"nas[{i}].key: duplicate"]
        if errs:
            failures += 1
            errors += errs
            continue
        seen.add(nas["key"])
        try:
            atomic_write_json(out_dir / f"{nas['key']}.json", collect_nas(nas))
        except OSError as exc:
            failures += 1
            errors.append(f"{nas['key']}: {exc}")
    return failures, errors


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="NAS SNMP Collector")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--state-dir", help="каталог состояния веба (snmp-nas.json, snmp-secrets.json)")
    g.add_argument("--config", help="JSON-конфиг с секретами (для ручной проверки)")
    p.add_argument("--out-dir", help="куда писать <key>.json (по умолчанию <state-dir>/snmp)")
    args = p.parse_args(argv)
    if args.state_dir:
        state = Path(args.state_dir)
        config = config_from_state_dir(state)
        out_dir = Path(args.out_dir) if args.out_dir else state / "snmp"
    else:
        try:
            config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"ERROR: config: {exc}", file=sys.stderr)
            return 1
        if not args.out_dir:
            print("ERROR: --out-dir required with --config", file=sys.stderr)
            return 1
        out_dir = Path(args.out_dir)
    if not config.get("nas"):
        return 0
    if not shutil.which("snmpget"):
        print("ERROR: snmpget not found (package snmp)", file=sys.stderr)
        return 1
    failures, errors = run(config, out_dir)
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
