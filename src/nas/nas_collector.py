#!/usr/bin/env python3
"""
NAS Monitor — сборщик состояния (работает на хосте Proxmox от root).

Только ЧИТАЕТ: zpool/zfs, smartctl -a, smbstatus в CT с Samba, список корзины.
Пишет один файл: $NAS_MONITOR_DATA/status.json (атомарно).

Ничего не прописано в коде: пулы, Samba и её шары находит nas_discover.py
при каждом запуске, диски пулов — из `zpool status -P -L`. Новые диски, пулы
и шары подхватываются сами.

Переопределения (systemd: /etc/nas-monitor/host.env), обычно не нужны:
  NAS_POOLS="tank backup"   NAS_SMB_CT=300|host|none   NAS_MONITOR_DATA=/var/lib/nas-monitor
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nas_discover as disc  # noqa: E402

DATA_DIR = Path(os.environ.get("NAS_MONITOR_DATA", "/var/lib/nas-monitor"))
STATUS_PATH = DATA_DIR / "status.json"
HISTORY_PATH = DATA_DIR / "smart_history.json"



def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"


def run_ok(cmd: list[str], timeout: int = 30) -> str | None:
    code, out, _ = run(cmd, timeout)
    return out if code == 0 else None


# --------------------------------------------------------------------------
# Пул
# --------------------------------------------------------------------------

LEAF_STATES = "ONLINE|DEGRADED|FAULTED|OFFLINE|UNAVAIL|REMOVED|AVAIL|INUSE"


def parse_zpool_status(text: str) -> dict[str, Any]:
    """Разбор `zpool status -P -L <pool>`."""
    out: dict[str, Any] = {
        "state": "UNKNOWN", "status_note": None, "errors": None,
        "scan": None, "vdevs": [], "leaf_paths": [],
    }
    lines = text.splitlines()
    key = None
    for line in lines:
        m = re.match(r"^\s*(pool|state|status|action|scan|errors|config):\s?(.*)$", line)
        if m:
            key = m.group(1)
            val = m.group(2).strip()
            if key == "state":
                out["state"] = val
            elif key == "status":
                out["status_note"] = val
            elif key == "errors":
                out["errors"] = val
            elif key == "scan":
                out["scan_raw"] = val
            continue
        # продолжение многострочного поля (начинается с табуляции)
        if key in ("status", "scan") and line.startswith("\t") and not line.strip().startswith("NAME"):
            extra = line.strip()
            if key == "status":
                out["status_note"] = f"{out['status_note']} {extra}".strip()
            else:
                out["scan_raw"] = f"{out.get('scan_raw', '')} {extra}".strip()

    out["scan"] = parse_scan(out.pop("scan_raw", "") or "")

    # Конфигурация: дерево vdev (первая строка после NAME — сам пул)
    in_cfg = False
    root_seen = False
    current: dict[str, Any] | None = None
    for line in lines:
        s = line.strip()
        if re.match(r"^NAME\s+STATE", s):
            in_cfg = True
            continue
        if not in_cfg:
            continue
        if not s or s.startswith("errors:"):
            if s.startswith("errors:"):
                break
            continue
        parts = s.split()
        name = parts[0]
        state = parts[1] if len(parts) > 1 else None
        counters = parts[2:5] if len(parts) >= 5 else [None, None, None]
        if not root_seen:
            root_seen = True
            continue
        if re.match(r"^(raidz\d?|draid\d?|mirror|spare|log|cache|special|dedup)(-\d+)?\b", name) or name in ("logs", "cache", "spares"):
            current = {"name": name, "state": state, "members": []}
            out["vdevs"].append(current)
            continue
        if state and re.fullmatch(LEAF_STATES, state):
            member = {
                "path": name, "state": state,
                "read": counters[0], "write": counters[1], "cksum": counters[2],
            }
            if current is None:
                current = {"name": "stripe", "state": None, "members": []}
                out["vdevs"].append(current)
            current["members"].append(member)
            if name.startswith("/dev/"):
                out["leaf_paths"].append(name)
    return out


def parse_scan(text: str) -> dict[str, Any] | None:
    """`scan:` → тип (scrub/resilver), состояние, дата, ошибки."""
    if not text or text.startswith("none requested"):
        return None
    scan: dict[str, Any] = {"raw": text, "kind": None, "state": None,
                            "errors": None, "finished_at": None, "progress": None}
    if "scrub" in text:
        scan["kind"] = "scrub"
    elif "resilver" in text:
        scan["kind"] = "resilver"
    if "in progress" in text:
        scan["state"] = "in_progress"
        m = re.search(r"([0-9.]+)% done", text)
        if m:
            scan["progress"] = float(m.group(1))
    elif "canceled" in text:
        scan["state"] = "canceled"
    else:
        scan["state"] = "finished"
    m = re.search(r"with (\d+) errors?", text)
    if m:
        scan["errors"] = int(m.group(1))
    m = re.search(r" on (\w{3} \w{3} +\d+ [\d:]+ \d{4})", text)
    if m:
        try:
            dt = datetime.strptime(re.sub(r" +", " ", m.group(1)), "%a %b %d %H:%M:%S %Y")
            scan["finished_at"] = dt.astimezone().isoformat(timespec="seconds")
        except ValueError:
            scan["finished_at"] = m.group(1)
    return scan


KNOWN_ERRORS_PATH = Path("/etc/nas-monitor/known_errors.json")


def collect_error_files(name: str, errors: str) -> dict[str, Any]:
    """Список повреждённых объектов из `zpool status -v`, без имени снимка (один объект живёт во многих
    снимках). Сверка с /etc/nas-monitor/known_errors.json: {"<pool>": ["<dataset>:<путь или <0x..>>", ...]}."""
    if not errors or errors.startswith("No known data errors"):
        return {"error_files": [], "error_files_new": []}
    text = run_ok(["zpool", "status", "-v", name], timeout=60) or ""
    files: set[str] = set()
    tail = text.split("errors:", 1)[1] if "errors:" in text else ""
    for line in tail.splitlines()[1:]:
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^([^@:]+)(?:@.*?)?:([/<].*)$", s)  # имя снимка тоже содержит «:»
        files.add(f"{m.group(1)}:{m.group(2)}" if m else s)
    try:
        known = set(json.loads(KNOWN_ERRORS_PATH.read_text(encoding="utf-8")).get(name, []))
    except (OSError, ValueError):
        known = set()
    return {"error_files": sorted(files), "error_files_new": sorted(files - known)}


def collect_pool(name: str) -> dict[str, Any]:
    out: dict[str, Any] = {"pool": name, "error": None}
    status = run_ok(["zpool", "status", "-P", "-L", name])
    if status is None:
        out.update({"state": "UNKNOWN", "error": "zpool status failed", "leaf_paths": []})
        return out
    out.update(parse_zpool_status(status))
    out.update(collect_error_files(name, out.get("errors") or ""))
    zl = run_ok(["zpool", "list", "-H", "-p", "-o", "size,alloc,free,frag,health", name])
    if zl:
        size, alloc, free, frag, health = (zl.split("\t") + [""] * 5)[:5]
        try:
            out["size_bytes"], out["allocated_bytes"], out["free_bytes"] = int(size), int(alloc), int(free)
            out["capacity_used_pct"] = round(int(alloc) / int(size) * 100, 1) if int(size) else 0.0
        except ValueError:
            pass
        out["fragmentation_pct"] = int(frag) if frag.strip().isdigit() else None
        out["health"] = health.strip()
    return out


def collect_datasets(pools: list[str]) -> list[dict[str, Any]]:
    res = []
    out = run_ok(["zfs", "list", "-r", "-p", "-H", "-t", "filesystem,volume",
                  "-o", "name,used,avail,refer,mountpoint"] + pools) if pools else None
    for line in (out or "").splitlines():
        p = line.split("\t")
        if len(p) < 5:
            continue
        res.append({
            "name": p[0], "used_bytes": _int(p[1]), "avail_bytes": _int(p[2]),
            "refer_bytes": _int(p[3]), "mountpoint": p[4],
        })
    return res


def collect_snapshots(pools: list[str]) -> dict[str, Any]:
    items = []
    out = run_ok(["zfs", "list", "-r", "-p", "-H", "-t", "snapshot",
                  "-o", "name,used,refer,creation"] + pools, timeout=60) if pools else None
    for line in (out or "").splitlines():
        p = line.split("\t")
        if len(p) < 4:
            continue
        ds, _, snap = p[0].partition("@")
        created = _int(p[3])
        items.append({
            "dataset": ds, "name": snap, "used_bytes": _int(p[1]), "refer_bytes": _int(p[2]),
            "created_at": datetime.fromtimestamp(created, timezone.utc).astimezone().isoformat(timespec="seconds") if created else None,
        })
    items.sort(key=lambda s: s["created_at"] or "")
    by_ds: dict[str, dict[str, Any]] = {}
    for s in items:
        e = by_ds.setdefault(s["dataset"], {"dataset": s["dataset"], "count": 0, "used_bytes": 0,
                                             "oldest": s["created_at"], "newest": None})
        e["count"] += 1
        e["used_bytes"] += s["used_bytes"]
        e["newest"] = s["created_at"]
    return {
        "items": items,
        "summary": {
            "total_count": len(items),
            "total_used_bytes": sum(s["used_bytes"] for s in items),
            "newest": items[-1] if items else None,
            "by_dataset": sorted(by_ds.values(), key=lambda e: e["dataset"]),
        },
    }


def _int(v: Any) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------
# Диски пула и SMART
# --------------------------------------------------------------------------

def disk_of(path: str) -> str | None:
    """/dev/sdc1 → sdc (через lsblk), /dev/sdc → sdc."""
    name = os.path.basename(os.path.realpath(path))
    pk = run_ok(["lsblk", "-ndo", "PKNAME", f"/dev/{name}"])
    pk = (pk or "").strip()
    return pk or name


def by_id_map() -> dict[str, str]:
    """sdc → /dev/disk/by-id/ata-... (предпочитаем ata-/nvme-/scsi-, не wwn-)."""
    res: dict[str, str] = {}
    base = Path("/dev/disk/by-id")
    if not base.is_dir():
        return res
    for link in sorted(base.iterdir()):
        n = link.name
        if "-part" in n or n.startswith(("wwn-", "nvme-eui", "nvme-nvme.")):
            continue
        target = os.path.basename(os.path.realpath(link))
        if target not in res or n.startswith(("ata-", "nvme-")):
            res[target] = str(link)
    return res


def pool_disks(leaf_paths: list[str]) -> list[dict[str, str]]:
    ids = by_id_map()
    seen, disks = set(), []
    for p in leaf_paths:
        d = disk_of(p)
        if d and d not in seen:
            seen.add(d)
            disks.append({"name": d, "device": f"/dev/{d}", "by_id": ids.get(d, f"/dev/{d}")})
    return disks


def flatten_smart(disk: dict[str, str], data: dict[str, Any]) -> dict[str, Any]:
    e: dict[str, Any] = {
        "device": disk["device"], "by_id": disk["by_id"], "error": None,
        "model": (data.get("model_name") or data.get("scsi_model_name") or "").strip() or None,
        "serial": (data.get("serial_number") or "").strip() or None,
        "firmware": (data.get("firmware_version") or "").strip() or None,
        "capacity_bytes": (data.get("user_capacity") or {}).get("bytes"),
        "power_on_hours": (data.get("power_on_time") or {}).get("hours"),
        "temperature_c": (data.get("temperature") or {}).get("current"),
        "reallocated_sectors": None, "pending_sectors": None, "offline_uncorrectable": None,
        "udma_crc_errors": None,
        "health": None, "self_test": None,
    }
    st = data.get("smart_status")
    if isinstance(st, dict) and "passed" in st:
        e["health"] = "PASSED" if st["passed"] else "FAILED"
    for a in (data.get("ata_smart_attributes") or {}).get("table", []) or []:
        raw = (a.get("raw") or {}).get("value")
        if a.get("id") == 5:
            e["reallocated_sectors"] = raw
        elif a.get("id") == 197:
            e["pending_sectors"] = raw
        elif a.get("id") == 198:
            e["offline_uncorrectable"] = raw
        elif a.get("id") == 199:
            e["udma_crc_errors"] = raw
    # NVMe: свои счётчики
    nv = data.get("nvme_smart_health_information_log")
    if isinstance(nv, dict):
        e["media_errors"] = nv.get("media_errors")
        e["percentage_used"] = nv.get("percentage_used")

    # Самотест: идёт ли сейчас + последний результат из журнала
    running = None
    sts = ((data.get("ata_smart_data") or {}).get("self_test") or {}).get("status") or {}
    if isinstance(sts.get("value"), int) and (sts["value"] >> 4) == 0xF:
        running = {"remaining_percent": sts.get("remaining_percent")}
    last = None
    table = ((data.get("ata_smart_self_test_log") or {}).get("standard") or {}).get("table") or []
    if table:
        t = table[0]
        last = {
            "type": (t.get("type") or {}).get("string"),
            "result": (t.get("status") or {}).get("string"),
            "passed": (t.get("status") or {}).get("passed"),
            "lifetime_hours": t.get("lifetime_hours"),
            "hours_ago": None,
        }
        poh = e["power_on_hours"]
        if isinstance(poh, int) and isinstance(t.get("lifetime_hours"), int):
            # в журнале самотестов наработка 16-битная — считаем по модулю
            last["hours_ago"] = (poh - t["lifetime_hours"]) % 65536
    e["self_test"] = {"running": running, "last": last}
    return e


def collect_smart(disks: list[dict[str, str]]) -> list[dict[str, Any]]:
    res = []
    for d in disks:
        code, out, err = run(["smartctl", "-j", "-a", d["by_id"]], timeout=60)
        try:
            data = json.loads(out) if out else {}
        except json.JSONDecodeError:
            data = {}
        if not data:
            res.append({"device": d["device"], "by_id": d["by_id"], "error": (err or "smartctl: no response").strip()})
            continue
        e = flatten_smart(d, data)
        # биты 0-1 exit-кода smartctl — ошибки запуска; остальные — признаки проблем диска
        if code & 0b11:
            e["error"] = "smartctl: cannot read the disk"
        res.append(e)
    return res


GROWTH_KEYS = ("reallocated_sectors", "pending_sectors", "offline_uncorrectable", "udma_crc_errors")


def apply_growth(disks: list[dict[str, Any]]) -> None:
    """Прирост счётчиков дефектов за сутки (по серийнику); история — до 8 дней."""
    try:
        hist = json.loads(HISTORY_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        hist = {}
    # находка №4: файл может быть семантически битым (валидный JSON, но не те
    # типы) — такие записи молча пропускаем, сбор NAS не должен падать
    raw_samples = hist.get("samples", []) if isinstance(hist, dict) else []
    samples: list[dict[str, Any]] = [s for s in raw_samples if isinstance(s, dict)]
    now = time.time()

    def age_of(s: dict[str, Any], fallback: float) -> float:
        t = s.get("t")
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            return fallback
        return now - float(t)

    base = None
    for s in samples:
        if age_of(s, 0) >= 24 * 3600:
            base = s  # самый свежий из тех, что старше суток
    for d in disks:
        sn = d.get("serial")
        growth = {}
        base_disks = (base or {}).get("disks")
        if isinstance(base_disks, dict) and isinstance(base_disks.get(sn), dict):
            old = base_disks[sn]
            for k in GROWTH_KEYS:
                if isinstance(old.get(k), int) and isinstance(d.get(k), int):
                    growth[k] = max(0, d[k] - old[k])
        d["growth_24h"] = growth
    # новый срез не чаще раза в час
    last = samples[-1] if samples else None
    if last is None or age_of(last, 0) >= 3600:
        samples.append({"t": now, "disks": {d["serial"]: {k: d.get(k) for k in GROWTH_KEYS}
                                             for d in disks if d.get("serial")}})
    samples = [s for s in samples if age_of(s, 0) <= 8 * 24 * 3600]
    atomic_write(HISTORY_PATH, {"samples": samples})


# --------------------------------------------------------------------------
# Samba
# --------------------------------------------------------------------------

def collect_samba(smb: dict | None) -> dict[str, Any] | None:
    """smb — результат nas_discover.discover_samba(): где Samba и её шары."""
    if not smb:
        return None
    ct = smb.get("ct")
    pre = ["pct", "exec", ct, "--"] if ct else []
    out: dict[str, Any] = {"where": smb["where"], "ct_id": ct, "ip": None, "smbd_active": False,
                           "sessions": [], "shares_in_use": [], "shares": smb.get("shares", []),
                           "error": None}
    out["smbd_active"] = disc.smbd_active(ct)
    ip = run_ok(pre + ["hostname", "-I"])
    out["ip"] = (ip or "").split()[0] if (ip or "").split() else None
    raw = run_ok(pre + ["smbstatus", "--json"], timeout=30)
    try:
        js = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        js = {}
        out["error"] = "smbstatus: invalid JSON"
    sessions = js.get("sessions") or {}
    for sid, s in sessions.items():
        m_ip = re.match(r"ipv[46]:\[?([0-9a-fA-F.:]+?)\]?:\d+$", s.get("hostname") or "")
        out["sessions"].append({
            "user": s.get("username"), "machine": s.get("remote_machine"), "ip": m_ip.group(1) if m_ip else None,
            "protocol": s.get("session_dialect"), "since": s.get("creation_time"),
            "encryption": (s.get("encryption") or {}).get("cipher"),
            "shares": sorted({t.get("service") for t in (js.get("tcons") or {}).values()
                              if t.get("session_id") == sid and t.get("service") != "IPC$"}),
        })
    out["sessions"].sort(key=lambda s: s.get("since") or "")
    out["shares_in_use"] = sorted({t.get("service") for t in (js.get("tcons") or {}).values()
                                   if t.get("service") and t.get("service") != "IPC$"})
    # аккаунты Samba — только имена (pdbedit -L печатает «имя:uid:полное имя», хешей паролей нет)
    pdb = run_ok(pre + ["pdbedit", "-L"], timeout=20)
    out["accounts"] = sorted({l.split(":", 1)[0] for l in (pdb or "").splitlines() if l.strip()}) if pdb is not None else None
    apply_known(out, time.time())
    return out


KNOWN_PATH = DATA_DIR / "samba_known.json"
LEARN_DEVICES_SECONDS = 7 * 24 * 3600   # первую неделю запоминаем «свои» устройства молча
NEW_FOR_SECONDS = 24 * 3600             # «новое» показываем сутки


def apply_known(samba: dict[str, Any], now: float, path: Path | None = None) -> None:
    """Журнал аккаунтов и устройств, которые уже видели. Помечает новые (флаг new)."""
    path = path or KNOWN_PATH

    def iso(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).astimezone().isoformat(timespec="seconds")

    try:
        known = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        known = {}
    # находка №4: битая структура файла состояния — начинаем с чистого журнала
    if not isinstance(known, dict):
        known = {}
    since = known.get("since")
    if not isinstance(since, (int, float)) or isinstance(since, bool):
        since = now
    accounts = known.get("accounts")
    accounts = accounts if isinstance(accounts, dict) else {}
    devices = known.get("devices")
    devices = devices if isinstance(devices, dict) else {}
    known["since"], known["accounts"], known["devices"] = since, accounts, devices

    acc_view = []
    if samba.get("accounts") is not None:
        for name in samba["accounts"]:
            first = accounts.setdefault(name, now)
            if not isinstance(first, (int, float)) or isinstance(first, bool):
                first = now
                accounts[name] = first
            # аккаунты, найденные при первом запуске, — исходные, не «новые»
            acc_view.append({"name": name, "first_seen": iso(first),
                             "new": first > since + 60 and now - first < NEW_FOR_SECONDS})
    sessions = samba.get("sessions")
    if not isinstance(sessions, list):
        sessions = []
    for s in sessions:
        if not isinstance(s, dict):
            continue
        # устройство узнаём по IP (имена NetBIOS бывают одинаковые), имя — для показа
        key = s.get("ip") or s.get("machine") or "?"
        d = devices.get(key)
        if not isinstance(d, dict) or not isinstance(d.get("users"), list) \
                or not isinstance(d.get("first"), (int, float)) or isinstance(d.get("first"), bool):
            d = {"first": now, "users": []}
            devices[key] = d
        d["last"] = now
        if s.get("machine") and s["machine"] != key:
            d["name"] = s["machine"]
        if s.get("user") and s["user"] not in d["users"]:
            d["users"].append(s["user"])
    # записи из битого файла, до которых не дошли сессии, отбрасываем
    devices = {m: d for m, d in devices.items()
               if isinstance(d, dict) and isinstance(d.get("first"), (int, float))
               and not isinstance(d.get("first"), bool)}
    known["devices"] = devices
    dev_view = [{"machine": m, "name": d.get("name"), "first_seen": iso(d["first"]),
                 "last_seen": iso(d.get("last", d["first"])), "users": d["users"],
                 "new": d["first"] > since + LEARN_DEVICES_SECONDS and now - d["first"] < NEW_FOR_SECONDS}
                for m, d in sorted(devices.items(), key=lambda kv: -(kv[1].get("last") or 0))]
    samba["accounts"] = acc_view if samba.get("accounts") is not None else None
    samba["devices"] = dev_view
    samba["known_since"] = iso(since)
    samba["learning_devices"] = now < since + LEARN_DEVICES_SECONDS
    atomic_write(path, known)


# --------------------------------------------------------------------------

def atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def all_pool_disks(pools: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Диски всех пулов (без повторов), у каждого — имя пула."""
    seen, res = set(), []
    for p in pools:
        for d in pool_disks(p.get("leaf_paths", [])):
            if d["name"] not in seen:
                seen.add(d["name"])
                res.append({**d, "pool": p["pool"]})
    return res


def build_status() -> dict[str, Any]:
    found = disc.discover()
    pools = [collect_pool(n) for n in found["pools"]]
    disks = all_pool_disks(pools)
    smart = collect_smart(disks)
    for s, d in zip(smart, disks):
        s["pool"] = d["pool"]
    # находка №4: история прироста не должна ронять основной сбор
    try:
        apply_growth(smart)
    except Exception as exc:  # noqa: BLE001
        print(f"apply_growth: skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
    samba = collect_samba(found["samba"])
    return {
        "schema_version": 3,
        "collected_at": now_iso(),
        "host": os.uname().nodename,
        "pools": pools,
        "datasets": collect_datasets(found["pools"]),
        "snapshots": collect_snapshots(found["pools"]),
        "disks": smart,
        "samba": samba,
    }


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else STATUS_PATH
    status = build_status()
    if str(out) == "-":
        json.dump(status, sys.stdout, ensure_ascii=False, indent=1)
        return 0
    atomic_write(out, status)
    print(f"записано {out} ({status['collected_at']})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
