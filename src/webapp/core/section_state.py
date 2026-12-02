"""
Доступность разделов и цвет их точек состояния в шапке.
Раздел включается по конфигу и наличию данных, поэтому проверяется на каждом
запросе: если файл NAS пропал или появился — шапка меняется без перезапуска.
"""
from __future__ import annotations

from flask import request

from . import config, nav


def enabled_keys() -> list[str]:
    keys: list[str] = []
    if config.has_hosts():
        keys.append("hosts")
    if config.nas_enabled():
        keys.append("nas")
    return keys


def is_enabled(key: str) -> bool:
    return key in enabled_keys()


def active_section() -> str | None:
    path = request.path
    if path == "/hosts" or path.startswith("/hosts/"):
        return "hosts"
    if path == "/nas" or path.startswith("/nas/"):
        return "nas"
    return None


def color(key: str) -> str:
    if key == "hosts":
        from sections.hosts import status as hosts_status
        return hosts_status.color()
    if key == "nas":
        from sections.nas import status as nas_status
        return nas_status.color()
    return "gray"


def build_sections(active: str | None) -> list[dict]:
    """Все разделы. Не настроенный (например, NAS не найден установщиком) остаётся
    в шапке серым и некликабельным — видно, что он есть, но здесь не подключён."""
    out = []
    for section in nav.SECTIONS:
        on = is_enabled(section["key"])
        out.append({**section, "active": on and section["key"] == active, "enabled": on,
                    "color": color(section["key"]) if on else "gray"})
    return out


def build_tabs(active: str | None) -> list[dict]:
    if not active:
        return []
    return [{**tab, "active": request.path == tab["url"]}
            for tab in nav.TABS.get(active, [])]
