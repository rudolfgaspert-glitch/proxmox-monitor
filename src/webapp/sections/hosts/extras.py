"""
Хранилища, копии, снимки, сеть, сертификат и выделенные ресурсы хоста:
тревоги по ним, режим обслуживания и история для графиков гостей.

Пороги намеренно простые и одинаковые для всех хостов (как алармы ESXi).
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import config
from core.timeutil import parse_dt

STORAGE_WARN_PCT = 80.0
STORAGE_DANGER_PCT = 90.0
SNAP_OLD_DAYS = 14
BACKUP_OLD_DAYS = 7
CERT_WARN_DAYS = 14
CERT_DANGER_DAYS = 3
NIC_SLOW_MBPS = 1000

HISTORY_STEP = 300               # одна точка в 5 минут
HISTORY_KEEP = 7 * 24 * 3600     # неделя
MAINT_CHOICES = (1, 4, 24)       # часы

_lock = threading.Lock()


def _now() -> float:
    return time.time()


def _age_days(iso: str | None, now: float) -> float | None:
    dt = parse_dt(iso) if iso else None
    if dt is None:
        return None
    return (now - dt.timestamp()) / 86400


def _json_load(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _json_save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Режим обслуживания
# --------------------------------------------------------------------------

def _maint_path() -> Path:
    return config.state_dir() / "maintenance.json"


def maintenance_until(key: str, now: float | None = None) -> float | None:
    now = now or _now()
    until = _json_load(_maint_path(), {}).get(key)
    return float(until) if isinstance(until, (int, float)) and until > now else None


def set_maintenance(key: str, hours: int | None) -> None:
    with _lock:
        data = {k: v for k, v in _json_load(_maint_path(), {}).items()
                if isinstance(v, (int, float)) and v > _now()}
        if hours:
            data[key] = _now() + hours * 3600
        else:
            data.pop(key, None)
        _json_save(_maint_path(), data)


# --------------------------------------------------------------------------
# Тревоги по новым блокам
# --------------------------------------------------------------------------

def guest_label(status: dict, gtype: str, gid: Any) -> str:
    for g in (status.get("inventory") or []) + (status.get("guests") or []):
        if g.get("type") == gtype and g.get("id") == gid:
            return f"{'CT' if gtype == 'lxc' else 'VM'} {gid} {g.get('name') or ''}".strip()
    return f"{'CT' if gtype == 'lxc' else 'VM'} {gid}"


def backup_rows(status: dict, now: float | None = None) -> list[dict]:
    """Каждый гость хоста и его последняя копия."""
    now = now or _now()
    last = ((status.get("backups") or {}).get("last") or {})
    excluded = set((status.get("backups") or {}).get("excluded") or [])
    rows = []
    for g in status.get("inventory") or []:
        b = last.get(str(g.get("id"))) or {}
        age = _age_days(b.get("ts"), now)
        state = "none" if age is None else ("old" if age > BACKUP_OLD_DAYS else "ok")
        if g.get("id") in excluded:
            state = "excluded"  # владелец исключил гостя из заданий копирования
        rows.append({"type": g.get("type"), "id": g.get("id"), "name": g.get("name"),
                     "status": g.get("status"), "ts": b.get("ts"), "storage": b.get("storage"),
                     "age_days": age, "state": state})
    rows.sort(key=lambda r: ({"none": 0, "old": 1, "ok": 2, "excluded": 3}[r["state"]], r["id"] or 0))
    return rows


def host_problems(key: str, status: dict | None, now: float | None = None) -> list[dict]:
    """→ [{flag, severity, object, sel}] по хранилищам, копиям, снимкам, сети, сертификату."""
    if not status:
        return []
    now = now or _now()
    host_sel = f"host:{key}"
    out: list[dict] = []

    running = {str(g.get("id")) for g in status.get("guests") or []}

    def add(flag: str, sev: str, obj: str, sel: str = host_sel, key_object: str | None = None) -> None:
        # у остановленного гостя карточки нет — ведём на вкладку хоста
        if sel.startswith("guest:") and sel.rsplit(":", 1)[-1] not in running:
            sel = host_sel
        out.append({"flag": flag, "severity": sev, "object": obj, "sel": sel, "key_object": key_object})

    for st in status.get("storages") or []:
        if not st.get("active"):
            continue
        pct = float(st.get("pct") or 0)
        if pct >= STORAGE_DANGER_PCT:
            add("storage-full", "danger", f"{st.get('name')} {pct:.0f}%", key_object=str(st.get("name")))
        elif pct >= STORAGE_WARN_PCT:
            add("storage-high", "warning", f"{st.get('name')} {pct:.0f}%", key_object=str(st.get("name")))

    for s in status.get("snapshots") or []:
        age = _age_days(s.get("ts"), now)
        if s.get("name") != "vzdump" and age is not None and age > SNAP_OLD_DAYS:
            add("snap-old", "warning", f"{guest_label(status, s.get('type'), s.get('id'))}: {s.get('name')}",
                f"guest:{key}:{s.get('id')}")

    rows = backup_rows(status, now)
    for r in rows:
        if r["state"] == "old":
            add("backup-old", "warning", guest_label(status, r["type"], r["id"]), f"guest:{key}:{r['id']}")
    none = [r for r in rows if r["state"] == "none"]
    if none and status.get("backups") is not None:
        add("backup-none", "warning", str(len(none)))
    for f in (status.get("backups") or {}).get("failed") or []:
        add("backup-failed", "danger", f"{('ID ' + f['id']) if f.get('id') else 'vzdump'} {f.get('status', '')}".strip())

    for nic in status.get("network") or []:
        if nic.get("kind") == "bond":
            down = [s.get("name") for s in nic.get("slaves") or [] if not s.get("up")]
            if not nic.get("up"):
                add("bond-down", "danger", nic.get("name"))
            elif down:
                add("bond-degraded", "danger", f"{nic.get('name')}: {', '.join(down)}")
        elif nic.get("up") and nic.get("speed_mbps") and nic["speed_mbps"] < NIC_SLOW_MBPS:
            add("nic-slow", "warning", f"{nic.get('name')} {nic['speed_mbps']} Mb/s", key_object=str(nic.get("name")))

    cert = status.get("cert") or {}
    if cert.get("not_after"):
        days = cert.get("days_left")
        if isinstance(days, (int, float)):
            if days <= CERT_DANGER_DAYS:
                add("cert-expiring", "danger", f"{cert.get('file')}: {int(days)}", key_object=str(cert.get("file")))
            elif days <= CERT_WARN_DAYS:
                add("cert-soon", "warning", f"{cert.get('file')}: {int(days)}", key_object=str(cert.get("file")))

    alloc = status.get("allocation") or {}
    if alloc.get("host_mem_mb") and alloc.get("mem_mb_running", 0) > alloc["host_mem_mb"]:
        add("mem-overcommit", "warning",
            f"{alloc['mem_mb_running'] // 1024} / {alloc['host_mem_mb'] // 1024} GB")
    return out


def allocation_view(status: dict) -> dict | None:
    a = status.get("allocation")
    if not isinstance(a, dict) or not a.get("host_threads"):
        return None
    t, m = a.get("host_threads") or 1, a.get("host_mem_mb") or 1
    return {**a,
            "cpu_ratio_running": round(a.get("vcpus_running", 0) / t, 1),
            "cpu_ratio_all": round(a.get("vcpus_all", 0) / t, 1),
            "mem_pct_running": round(a.get("mem_mb_running", 0) / m * 100),
            "mem_pct_all": round(a.get("mem_mb_all", 0) / m * 100)}


# --------------------------------------------------------------------------
# История (для графиков гостей и хостов за сутки/неделю)
# --------------------------------------------------------------------------

def _hist_path(key: str) -> Path:
    return config.state_dir() / "history" / f"{key}.json"


def record_point(key: str, status: dict | None) -> bool:
    """Добавить точку, если данные новые и прошло ≥5 минут с прошлой."""
    if not status:
        return False
    dt = parse_dt(status.get("collected_at"))
    if dt is None:
        return False
    t = int(dt.timestamp())
    path = _hist_path(key)
    with _lock:
        pts = _json_load(path, [])
        if pts and isinstance(pts[-1], dict) and t - int(pts[-1].get("t", 0)) < HISTORY_STEP - 30:
            return False
        guests = {}
        for g in status.get("guests") or []:
            guests[f"{g.get('type')}:{g.get('id')}"] = [round(float(g.get("cpu_pct_core") or 0), 1),
                                                       int(g.get("mem_mb") or 0)]
        mem = status.get("mem") or {}
        # Network history: per-port dict {name: [speed_mbps, carrier_changes, rx_errors+tx_errors, rx_dropped+tx_dropped]}
        n = {}
        for nic in status.get("network") or []:
            name = nic.get("name")
            if not name:
                continue
            speed = nic.get("speed_mbps")
            carrier = nic.get("carrier_changes")
            rx_err = nic.get("rx_errors")
            tx_err = nic.get("tx_errors")
            rx_drop = nic.get("rx_dropped")
            tx_drop = nic.get("tx_dropped")
            # Отсутствующий счётчик не пишем как 0: если нет обоих ключей пары — None.
            errs = None if rx_err is None and tx_err is None else (rx_err or 0) + (tx_err or 0)
            drops = None if rx_drop is None and tx_drop is None else (rx_drop or 0) + (tx_drop or 0)
            n[name] = [
                speed if speed is not None else None,
                carrier if carrier is not None else None,
                errs,
                drops,
            ]
        pts.append({"t": t, "cpu": status.get("cpu_pct"), "mem": mem.get("used_mb"), "g": guests, "n": n})
        pts = [p for p in pts if isinstance(p, dict) and t - int(p.get("t", 0)) <= HISTORY_KEEP]
        _json_save(path, pts)
    return True


def series(key: str, gkey: str | None, field: int | str, window: int) -> list[dict]:
    """Ряд {'t': iso, 'cpu': value} для formatting.cpu_svg за окно в секундах."""
    pts = _json_load(_hist_path(key), [])
    if not pts:
        return []
    newest = int(pts[-1].get("t", 0))
    out = []
    for p in pts:
        t = int(p.get("t", 0))
        if newest - t > window:
            continue
        if gkey is None:
            v = p.get(field)
        else:
            g = (p.get("g") or {}).get(gkey)
            v = g[field] if isinstance(g, list) and len(g) > field else None
        if v is None:
            continue
        out.append({"t": datetime.fromtimestamp(t, timezone.utc).isoformat(), "cpu": v})
    return out


WEEK = 7 * 24 * 3600
DAY = 24 * 3600
HOUR = 3600


def _net_history(key: str, now: int) -> list[dict]:
    """Load history points with 'n' field for the given key."""
    pts = _json_load(_hist_path(key), [])
    return [p for p in pts if isinstance(p, dict) and "n" in p]


def net_rows(key: str, status: dict | None, now: float | None = None) -> list[dict]:
    """
    Calculate network row data for each port from history.

    Returns list of dicts per port:
    {
        'name': str, 'kind': str, 'up': bool, 'speed': int|None, 'mtu': int|None,
        'ipv4': str|None,
        'max_speed_7d': int|None,
        'link_changes_24h': int,
        'errors_1h': int,
        'drops_1h': int,
        'color': 'red'|'yellow'|'green'|'gray',
        'was_up_7d': bool,
    }
    """
    if not status:
        return []
    now = int(now or _now())
    history = _net_history(key, now)

    # Build current port info from status
    current = {}
    for nic in status.get("network") or []:
        name = nic.get("name")
        if not name:
            continue
        current[name] = {
            "kind": nic.get("kind", "nic"),
            "up": nic.get("up", False),
            "speed": nic.get("speed_mbps"),
            "mtu": nic.get("mtu"),
            "ipv4": nic.get("ipv4"),
        }

    rows = []
    for name, cur in current.items():
        # Was this port up at any point in the last 7 days?
        was_up_7d = False
        max_speed_7d = None
        first_carrier_24h = None
        last_carrier_24h = None
        first_errors_1h = None
        last_errors_1h = None
        first_drops_1h = None
        last_drops_1h = None

        for p in history:
            t = int(p.get("t", 0))
            n = p.get("n") or {}
            port = n.get(name)
            if not port:
                continue

            # Port up status in 7-day window
            if t >= now - WEEK:
                speed = port[0]
                if speed is not None:
                    if max_speed_7d is None or speed > max_speed_7d:
                        max_speed_7d = speed
                # Check if port was up (speed > 0 or carrier changes > 0)
                if speed and speed > 0:
                    was_up_7d = True

            # Carrier changes in last 24h: current - oldest in window
            if t >= now - DAY:
                carrier = port[1]
                if carrier is not None:
                    if first_carrier_24h is None:
                        first_carrier_24h = carrier
                    last_carrier_24h = carrier

            # Errors growth in last hour
            if t >= now - HOUR:
                errors = port[2]
                if errors is not None:
                    if first_errors_1h is None:
                        first_errors_1h = errors
                    last_errors_1h = errors

            # Drops growth in last hour
            if t >= now - HOUR:
                drops = port[3]
                if drops is not None:
                    if first_drops_1h is None:
                        first_drops_1h = drops
                    last_drops_1h = drops

        # Calculate link changes in 24h (handle counter reset)
        link_changes_24h = 0
        if last_carrier_24h is not None and first_carrier_24h is not None:
            diff = last_carrier_24h - first_carrier_24h
            link_changes_24h = diff if diff >= 0 else 0

        # Calculate errors growth in 1h
        errors_1h = 0
        if last_errors_1h is not None and first_errors_1h is not None:
            diff = last_errors_1h - first_errors_1h
            errors_1h = diff if diff >= 0 else 0

        # Calculate drops growth in 1h
        drops_1h = 0
        if last_drops_1h is not None and first_drops_1h is not None:
            diff = last_drops_1h - first_drops_1h
            drops_1h = diff if diff >= 0 else 0

        # Determine row color
        # red: port down now but was up at some point in 7 days
        # gray: port down and never was up in 7 days (no cable)
        # yellow: speed < max_speed_7d, or errors_1h > 0, or link_changes_24h > 3
        # (drops_1h informational only: Linux counts harmless LLDP/unknown-protocol frames there)
        # green: otherwise
        if not cur["up"]:
            color = "red" if was_up_7d else "gray"
        else:
            color = "green"
            if max_speed_7d is not None and cur["speed"] is not None and cur["speed"] < max_speed_7d:
                color = "yellow"
            if errors_1h > 0:
                color = "yellow"
            if link_changes_24h > 3:
                color = "yellow"

        rows.append({
            "name": name,
            "kind": cur["kind"],
            "up": cur["up"],
            "speed": cur["speed"],
            "mtu": cur["mtu"],
            "ipv4": cur["ipv4"],
            "max_speed_7d": max_speed_7d,
            "link_changes_24h": link_changes_24h,
            "errors_1h": errors_1h,
            "drops_1h": drops_1h,
            "color": color,
            "was_up_7d": was_up_7d,
        })

    # Sort: red, yellow, green, gray
    color_order = {"red": 0, "yellow": 1, "green": 2, "gray": 3}
    rows.sort(key=lambda r: color_order.get(r["color"], 3))

    return rows


def record_all(now: float | None = None) -> int:
    """Записать точки всех хостов (вызывается таймером check-alerts раз в 5 минут)."""
    from . import data  # noqa: E402
    n = 0
    for cfg in data.host_configs():
        if record_point(cfg["key"], data.load_status(cfg["key"])):
            n += 1
    return n
