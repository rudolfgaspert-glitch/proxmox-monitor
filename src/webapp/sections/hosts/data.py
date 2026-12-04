"""
Загрузка и разбор данных раздела «Хосты»: status.json, history.json, actions.log.
Построение дерева объектов, тревог и карточки выбранного объекта.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import config, hostreg
from core.timeutil import age_seconds, parse_dt  # noqa: F401  (реэкспорт для страниц/шаблонов)
from core.ingest import _NAME_RE
from . import extras
from .flags import FLAG_DESC, FLAG_SEVERITY, FLAG_STATE, FLAG_TAB  # noqa: F401

DATA_ROOT = config.hosts_data_root()
STALE_SECONDS = config.hosts_stale_seconds()

_SEV = {"none": 0, "warning": 1, "danger": 2}
_COLOR = {0: "green", 1: "yellow", 2: "red"}


def host_configs() -> list[dict]:
    """Хосты из config.json + привязанные через /api/bind (реестр).

    Список читается на каждом запросе: только что привязанный хост появляется
    без перезапуска. Секретов здесь нет — реестр отдаёт только key/title/ip.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for item in config.hosts_items():
        key = item["key"]
        out.append({"key": key, "ip": item.get("ip") or "",
                    "title": item.get("title") or key})
        seen.add(key)
    for item in hostreg.public_hosts():
        key = item.get("key") or ""
        if not key or key in seen or not hostreg.KEY_RE.match(key):
            continue
        out.append({"key": key, "ip": item.get("ip") or "",
                    "title": item.get("title") or key,
                    "expected_ip": item.get("expected_ip") or "",
                    "ip_mismatch": bool(item.get("ip_mismatch"))})
        seen.add(key)
    return out


def is_main(key: str) -> bool:
    """Основной хост — тот, на котором стоит веб (он описан в config.json, не привязан агентом)."""
    return any(i.get("key") == key for i in config.hosts_items())


def get_host_cfg(key: str) -> dict | None:
    return next((h for h in host_configs() if h["key"] == key), None)


# --------------------------------------------------------------------------
# Загрузка файлов
# --------------------------------------------------------------------------

def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# Значения по умолчанию для полей, которые шаблоны используют безусловно.
# status.json формально валиден без них (validate_status требует только schema/
# host/collected_at), поэтому один «уродливый» агент мог уронить 500 все
# страницы раздела (находка аудита). Нормализация дополняет пропуски, не
# подменяя присланное: что хост прислал — то и показывается.
_STATUS_DEFAULTS: dict[str, Any] = {
    "cpu_pct": None, "load": [], "cores": None, "uptime_s": None, "cpu_model": "",
    "mem": {},
    "temps_c": {}, "ecc": [], "failed_units": [], "kernel_events_10m": {},
    "guests": [], "flags": [], "inventory": [], "storages": [], "allocation": {},
    "snapshots": [], "backups": {"last": {}, "excluded": [], "failed": []},
    "network": [], "cert": None, "caps": [], "snap_results": [],
}


def _num_or(value, default) -> object:
    """Число или None/значение по умолчанию; bool — не число."""
    if isinstance(value, bool):
        return default
    return value if isinstance(value, (int, float)) else default


def _list_of(value) -> list:
    return value if isinstance(value, list) else []


def _dict_of(value) -> dict:
    return value if isinstance(value, dict) else {}


def _normalize_mem(mem) -> dict:
    m = _dict_of(mem)
    # Отсутствующее поле остаётся отсутствующим (шаблон покажет «—»); неверный тип -> None.
    return {k: _num_or(m[k], None) for k in ("total_mb", "used_mb") if k in m}


def _normalize_cert(cert):
    """cert: None или dict; file — строка; days_left — число. Иначе шаблон вкладки
    «Сеть» упал бы на Partial-типах (days_left <= 3)."""
    if not isinstance(cert, dict):
        return None
    out = dict(cert)
    if not isinstance(out.get("file"), str):
        out["file"] = ""
    if not isinstance(out.get("days_left"), (int, float)) or isinstance(out.get("days_left"), bool):
        out["days_left"] = 0
    return out


def _normalize_temps(temps) -> dict:
    t = _dict_of(temps)
    return {k: (v if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
            for k, v in t.items()}


def _normalize_guest(g) -> dict:
    """Гость (guests/inventory): id — число (сортировка в шаблоне), name/status/type —
    строки, containers — список dict, flags — список строк, числа — числа."""
    if not isinstance(g, dict):
        return {"id": 0, "type": "qemu", "name": "", "status": "", "containers": [], "flags": []}
    g = dict(g)
    gid = g.get("id")
    g["id"] = gid if isinstance(gid, int) and not isinstance(gid, bool) else 0
    for key in ("name", "status", "type"):
        if not isinstance(g.get(key), str):
            g[key] = ""
    for key in ("cpu_pct_core", "mem_mb", "mem_alloc_mb", "disk_io_kbs", "net_kbs",
                "vcpus", "total_gb", "used_gb", "pct", "speed_mbps", "restart_count"):
        v = g.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
            g[key] = 0
    g["containers"] = [_normalize_container(c) for c in _list_of(g.get("containers"))]
    g["flags"] = [f for f in _list_of(g.get("flags")) if isinstance(f, str)]
    return g


def _normalize_container(c) -> dict:
    """Docker-контейнер гостя: name — строка, state/health — строки или ''."""
    if not isinstance(c, dict):
        return {"name": "", "state": "", "health": "", "flags": []}
    c = dict(c)
    if not isinstance(c.get("name"), str):
        c["name"] = ""
    for key in ("state", "health"):
        if not isinstance(c.get(key), str):
            c[key] = ""
    v = c.get("restart_count")
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
        c["restart_count"] = 0
    c["flags"] = [f for f in _list_of(c.get("flags")) if isinstance(f, str)]
    return c


def _normalize_dict_list(value, num_keys=()) -> list[dict]:
    """Список dict (storages/snapshots/network/snap_results/failed): поля, по которым
    шаблон сравнивает или арифметичитит, приводятся к числу; элементы-не-dict отбрасываются."""
    out = []
    for item in _list_of(value):
        if not isinstance(item, dict):
            continue
        item = dict(item)
        for key in num_keys:
            v = item.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
                item[key] = 0
        out.append(item)
    return out


def normalize_status(data: dict) -> dict:
    """Дополнить status значениями по умолчанию, чтобы шаблон не упал на пропуске.

    Значения, присланные хостом, не меняются; недостающее или неверного типа —
    становится «нет данных» (None/0/[]/""), а не 500 на рендере.
    """
    out = dict(data)
    for key, default in _STATUS_DEFAULTS.items():
        out.setdefault(key, default)
    # Отсутствующее или None поле = «нет данных» (None, шаблоны показывают «—»);
    # None на 0 не подменяем. Не число (неверный тип, bool) -> None.
    out["cpu_pct"] = _num_or(out.get("cpu_pct"), None)
    out["cores"] = _num_or(out.get("cores"), None)
    out["uptime_s"] = _num_or(out.get("uptime_s"), None)
    if not isinstance(out.get("cpu_model"), str):
        out["cpu_model"] = ""
    out["load"] = [v for v in _list_of(out.get("load"))
                   if isinstance(v, (int, float)) and not isinstance(v, bool)]
    out["mem"] = _normalize_mem(out.get("mem"))
    out["temps_c"] = _normalize_temps(out.get("temps_c"))
    out["guests"] = [_normalize_guest(g) for g in _list_of(out.get("guests"))]
    out["inventory"] = [_normalize_guest(g) for g in _list_of(out.get("inventory"))]
    out["flags"] = [f for f in _list_of(out.get("flags")) if isinstance(f, str)]
    out["failed_units"] = [u for u in _list_of(out.get("failed_units")) if isinstance(u, str)]
    out["storages"] = _normalize_dict_list(out.get("storages"), ("pct", "total_gb", "used_gb"))
    out["snapshots"] = _normalize_dict_list(out.get("snapshots"))
    out["network"] = _normalize_dict_list(out.get("network"), ("speed_mbps",))
    out["snap_results"] = _normalize_dict_list(out.get("snap_results"), ("vmid",))
    out["caps"] = [c for c in _list_of(out.get("caps")) if isinstance(c, str)]
    backups = _dict_of(out.get("backups"))
    out["backups"] = {"last": _dict_of(backups.get("last")),
                      "excluded": _list_of(backups.get("excluded")),
                      "failed": _normalize_dict_list(backups.get("failed"))}
    out["cert"] = _normalize_cert(out.get("cert"))
    return out


def load_status(key: str) -> dict | None:
    data = _load_json(DATA_ROOT / key / "status.json")
    if not isinstance(data, dict):
        return None
    try:
        return normalize_status(data)
    except (TypeError, ValueError, AttributeError, RecursionError):  # защита: лучше как было, чем 500
        return data


def load_history(key: str) -> list[dict]:
    data = _load_json(DATA_ROOT / key / "history.json")
    if isinstance(data, dict):
        data = data.get("points") or data.get("data") or []
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict)]


_ACT_RE = re.compile(r"^(?P<ts>\S+)\s+(?P<rest>.*)$")


def load_actions(key: str) -> list[dict]:
    """Строки actions.log: '<ISO-время> <действие>'. Мягкий разбор."""
    try:
        text = (DATA_ROOT / key / "actions.log").read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[dict] = []
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        m = _ACT_RE.match(line)
        if m:
            rest, ts = m.group("rest"), m.group("ts")
        else:
            rest, ts = line, ""
        dry = "dry" in rest.lower() or "drу" in rest.lower()
        out.append({"ts": ts, "text": rest, "dry_run": dry})
    return out


def load_all() -> dict[str, dict | None]:
    return {cfg["key"]: load_status(cfg["key"]) for cfg in host_configs()}


def is_stale(status: dict | None, now: datetime | None = None) -> bool:
    if not status:
        return True
    age = age_seconds(status.get("collected_at"), now)
    return age is None or age > STALE_SECONDS


# --------------------------------------------------------------------------
# Дерево и цвета
# --------------------------------------------------------------------------

def _sev(flags: list) -> int:
    best = 0
    for f in flags or []:
        best = max(best, _SEV.get(FLAG_SEVERITY.get(f, "warning"), 1))
    return best


def _color(sev: int, stale: bool) -> str:
    return "gray" if stale else _COLOR.get(sev, "green")


def _host_name(key: str, status: dict | None) -> str:
    """Имя хоста — название из реестра (его задал владелец). Имя, которое хост сообщил
    о себе в status.json, подменить нельзя: оно показывается только как вторичная метка."""
    cfg = get_host_cfg(key) or {}
    return cfg.get("title") or (status or {}).get("host") or key


def _reported_name(key: str, status: dict | None) -> str:
    """Самозаявленное имя хоста, если оно отличается от названия в реестре; иначе пусто."""
    reported = (status or {}).get("host")
    if not isinstance(reported, str):
        return ""
    reported = "".join(ch for ch in reported if ch.isprintable()).strip()[:64]
    return "" if reported.lower() == _host_name(key, status).lower() else reported


def guest_name(g: dict) -> str:
    return g.get("name") or f"{g.get('type', 'guest')} {g.get('id', '?')}"


def _cluster_name(status: dict | None) -> str:
    """Имя кластера, как его сообщил агент; пусто, если хост сам по себе или имя неверное."""
    c = (status or {}).get("cluster")
    name = c.get("name") if isinstance(c, dict) else None
    return name if isinstance(name, str) and _NAME_RE.match(name) else ""


_WORST = {"red": 3, "yellow": 2, "gray": 1, "green": 0}


def _worst(colors: list[str]) -> str:
    """Худший цвет: красный > жёлтый > серый > зелёный."""
    return max(colors, key=lambda c: _WORST.get(c, 0), default="green")


def _group_clusters(per_host: list[tuple[str, list[dict]]]) -> list[dict]:
    """Собрать плоский список: кластеры (по имени), затем одиночные хосты."""
    clusters: dict[str, list[list[dict]]] = {}
    alone: list[list[dict]] = []
    for cname, nodes in per_host:
        (clusters.setdefault(cname, []) if cname else alone).append(nodes)
    out: list[dict] = []

    def add(nodes: list[dict], shift: int, parent: str) -> None:
        host_sel = nodes[0]["sel"]
        gsel = ""
        for n in nodes:
            n["depth"] += shift
            if n["kind"] == "host":
                n["parent"] = parent
            elif n["kind"] == "guest":
                n["parent"] = host_sel
                gsel = n["sel"]
            else:
                n["parent"] = gsel
            n["has_children"] = n["kind"] == "host" and len(nodes) > 1
        out.extend(nodes)

    for name in sorted(clusters):
        members = clusters[name]
        csel = f"cluster:{name}"
        out.append({"sel": csel, "kind": "cluster", "depth": 0, "name": name, "host_ip": "",
                    "color": _worst([m[0]["color"] for m in members]), "stale": False,
                    "flags": [], "status": None, "parent": "", "has_children": True})
        for nodes in members:
            add(nodes, 1, csel)
    for nodes in alone:
        add(nodes, 0, "")
    for p in hostreg.pending_codes():
        if not p["expired"] and not hostreg.host_exists(p["key"]):
            out.append({"sel": f"pending:{p['key']}", "kind": "pending", "depth": 0,
                        "name": p["title"], "host_ip": p["expected_ip"], "color": "gray",
                        "stale": False, "flags": [], "status": None, "parent": "",
                        "has_children": False})
    return out


def build_tree(hosts_data: dict[str, dict | None], now: datetime | None = None) -> list[dict]:
    """Плоский список узлов в порядке обхода: [кластер →] хост → гости → контейнеры.

    У каждого узла есть parent (sel родителя или "") и has_children. Хосты с одним
    именем кластера в status.json собираются под узлом cluster:<имя>.
    """
    per_host: list[tuple[str, list[dict]]] = []
    for cfg in host_configs():
        key = cfg["key"]
        status = hosts_data.get(key)
        stale = is_stale(status, now)
        hname = _host_name(key, status)
        hip = cfg.get("ip") or ""
        host_flags = list((status or {}).get("flags") or [])
        nodes: list[dict] = []
        per_host.append((_cluster_name(status), nodes))
        if not status:
            nodes.append({"sel": f"host:{key}", "kind": "host", "depth": 0, "name": hname,
                          "host_ip": hip, "color": "gray", "stale": True, "flags": [], "main": is_main(key),
                          "reported": "",
                          "host_key": key, "status": None})
            continue

        host_sev = _sev(host_flags)
        maint = extras.maintenance_until(key) is not None
        if not maint:
            for p in extras.host_problems(key, status):
                host_sev = max(host_sev, _SEV.get(p["severity"], 1))
        guest_entries = []
        for g in status.get("guests") or []:
            gflags = list(g.get("flags") or [])
            gsev = _sev(gflags)
            if g.get("type") == "lxc" and g.get("responsive") is False:
                gsev = max(gsev, 1)
            if g.get("type") == "qemu" and g.get("agent_ok") is False:
                gsev = max(gsev, 1)
            ct_entries = []
            for c in g.get("containers") or []:
                cflags = list(c.get("flags") or [])
                csev = _sev(cflags)
                if c.get("health") not in (None, "none", "ok", "healthy", "starting"):
                    csev = max(csev, 1)
                ct_entries.append((c, csev, cflags))
                gsev = max(gsev, csev)
            guest_entries.append((g, gsev, gflags, ct_entries))
            host_sev = max(host_sev, gsev)

        nodes.append({"sel": f"host:{key}", "kind": "host", "depth": 0, "name": hname,
                      "host_ip": hip, "color": "gray" if maint else _color(host_sev, stale),
                      "stale": stale, "flags": host_flags, "maint": maint, "main": is_main(key),
                      "reported": _reported_name(key, status),
                      "host_key": key, "status": status})
        for g, gsev, gflags, ct_entries in guest_entries:
            gsel = f"guest:{key}:{g.get('id')}"
            nodes.append({"sel": gsel, "kind": "guest", "depth": 1, "name": guest_name(g),
                          "gtype": g.get("type"), "color": _color(gsev, stale), "stale": stale,
                          "flags": gflags, "host_key": key})
            for c, csev, cflags in ct_entries:
                nodes.append({"sel": f"ct:{key}:{g.get('id')}:{c.get('name')}", "kind": "ct",
                              "depth": 2, "name": c.get("name") or "?", "color": _color(csev, stale),
                              "stale": stale, "flags": cflags, "host_key": key})
    return _group_clusters(per_host)


# --------------------------------------------------------------------------
# Тревоги
# --------------------------------------------------------------------------

def compute_alerts(hosts_data: dict[str, dict | None], now: datetime | None = None) -> list[dict]:
    alerts: list[dict] = []

    def add(sev: str, flag: str, obj: str, host_key: str, sel: str, key_object: str | None = None) -> None:
        alerts.append({"severity": sev, "flag": flag, "desc_key": FLAG_DESC.get(flag, ""),
                       "object": obj, "host": _host_name(host_key, hosts_data.get(host_key)),
                       "host_key": host_key, "sel": sel, "key_object": key_object,
                       "stale": is_stale(hosts_data.get(host_key), now)})

    for cfg in host_configs():
        key = cfg["key"]
        status = hosts_data.get(key)
        if not status:
            continue
        hname = _host_name(key, status)
        for f in status.get("flags") or []:
            add(FLAG_SEVERITY.get(f, "warning"), f, hname, key, f"host:{key}")
        for g in status.get("guests") or []:
            gsel = f"guest:{key}:{g.get('id')}"
            for f in g.get("flags") or []:
                add(FLAG_SEVERITY.get(f, "warning"), f, guest_name(g), key, gsel)
            for c in g.get("containers") or []:
                csel = f"ct:{key}:{g.get('id')}:{c.get('name')}"
                for f in c.get("flags") or []:
                    add(FLAG_SEVERITY.get(f, "warning"), f, c.get("name") or "?", key, csel)
                if c.get("health") not in (None, "none", "ok", "healthy", "starting"):
                    add("warning", "unhealthy", c.get("name") or "?", key, csel)
        for p in extras.host_problems(key, status):
            add(p["severity"], p["flag"], p["object"], key, p["sel"], p.get("key_object"))

    for a in alerts:
        a["muted"] = extras.maintenance_until(a["host_key"]) is not None
        tab = FLAG_TAB.get(a["flag"])
        # у гостя есть только «Обзор» и «Снимки»
        a["tab"] = tab if tab and (a["sel"].startswith("host:") or tab == "snapshots") else None
    alerts.sort(key=lambda a: (a["muted"], {"danger": 0, "warning": 1}.get(a["severity"], 2),
                               a["host"], a["object"]))
    return alerts


def select_default(hosts_data: dict[str, dict | None], now: datetime | None = None) -> str:
    alerts = compute_alerts(hosts_data, now)
    if alerts:
        return alerts[0]["sel"]
    hosts = host_configs()
    for cfg in hosts:
        if hosts_data.get(cfg["key"]):
            return f"host:{cfg['key']}"
    return f"host:{hosts[0]['key']}" if hosts else ""


def _cluster_node(hosts_data: dict[str, dict | None], name: str, sel: str,
                  now: datetime | None) -> dict | None:
    """Карточка кластера: его узлы из дерева (имя, IP, цвет, число гостей, последние данные)."""
    tree = build_tree(hosts_data, now)
    cnode = next((n for n in tree if n["sel"] == f"cluster:{name}"), None)
    if not cnode:
        return None
    rows = [{"sel": n["sel"], "name": n["name"], "ip": n["host_ip"], "color": n["color"],
             "guests": len((n["status"] or {}).get("guests") or []),
             "collected_at": (n["status"] or {}).get("collected_at")}
            for n in tree if n["parent"] == cnode["sel"]]
    return {"kind": "cluster", "name": name, "sel": sel, "color": cnode["color"], "status": None,
            "stale": False, "flags": [], "host_ip": "", "guest": None, "container": None,
            "nodes": rows}


def find_node(hosts_data: dict[str, dict | None], sel: str, now: datetime | None = None) -> dict | None:
    """Разбор sel: cluster:NAME | host:KEY | guest:KEY:ID | ct:KEY:GID:NAME."""
    parts = (sel or "").split(":")
    if len(parts) < 2:
        return None
    kind, key = parts[0], parts[1]
    if kind == "cluster":
        return _cluster_node(hosts_data, key, sel, now)
    if kind == "pending":
        p = next((x for x in hostreg.pending_codes()
                  if x["key"] == key and not x["expired"] and not hostreg.host_exists(key)), None)
        if not p:
            return None
        return {"kind": "pending", "name": p["title"], "sel": sel, "color": "gray", "status": None,
                "stale": False, "flags": [], "host_ip": p["expected_ip"], "guest": None,
                "container": None, "pending_key": key,
                "expires_at": datetime.fromtimestamp(p["expires_at"], timezone.utc)}
    status = hosts_data.get(key)
    if status is None:
        cfg = get_host_cfg(key) or {}
        return {"kind": "host", "host_key": key, "name": cfg.get("title", key), "status": None,
                "guest": None, "container": None, "color": "gray", "stale": True,
                "flags": [], "host_ip": cfg.get("ip", "?"), "sel": sel, "missing": True}
    stale = is_stale(status, now)
    hcfg = get_host_cfg(key) or {}
    ctx = {"host_key": key, "status": status, "host_ip": hcfg.get("ip", "?"),
           "main": is_main(key), "expected_ip": hcfg.get("expected_ip") or "",
           "ip_mismatch": bool(hcfg.get("ip_mismatch")),
           "stale": stale, "sel": sel, "host_name": _host_name(key, status),
           "reported": _reported_name(key, status)}

    if kind == "host":
        host_flags = list(status.get("flags") or [])
        state_text = [FLAG_STATE.get(f, f) for f in host_flags] if host_flags else None
        ctx.update(kind="host", name=ctx["host_name"], guest=None, container=None,
                   flags=host_flags, state=state_text)
        sev = max(_sev(ctx["flags"]), _sev(status.get("flags") or []))
        ctx["color"] = _color(sev, stale)
        return ctx

    guests = {str(g.get("id")): g for g in status.get("guests") or []}
    g = guests.get(parts[2]) if len(parts) > 2 else None
    if kind == "guest":
        if not g:
            return None
        gflags = list(g.get("flags") or [])
        sev = _sev(gflags)
        if g.get("type") == "lxc" and g.get("responsive") is False:
            sev = max(sev, 1)
        if g.get("type") == "qemu" and g.get("agent_ok") is False:
            sev = max(sev, 1)
        ctx.update(kind="guest", name=guest_name(g), guest=g, container=None, flags=gflags)
        ctx["color"] = _color(sev, stale)
        return ctx

    if kind == "ct":
        if not g:
            return None
        name = parts[3] if len(parts) > 3 else ""
        c = next((x for x in g.get("containers") or [] if x.get("name") == name), None)
        if not c:
            return None
        cflags = list(c.get("flags") or [])
        sev = _sev(cflags)
        if c.get("health") not in (None, "none", "ok", "healthy", "starting"):
            sev = max(sev, 1)
        ctx.update(kind="ct", name=c.get("name"), guest=g, container=c, flags=cflags)
        ctx["color"] = _color(sev, stale)
        return ctx
    return None
