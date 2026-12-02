"""
Цвет точки на кнопке раздела «Хосты» в шапке.
"""
from __future__ import annotations

from core import config

from . import data


def color() -> str:
    if not config.has_hosts():
        return "gray"
    hosts = data.load_all()
    statuses = list(hosts.values())
    if not any(statuses):
        return "gray"
    alerts = data.compute_alerts(hosts)
    if any(a["severity"] == "danger" for a in alerts):
        return "red"
    if any(a["severity"] == "warning" for a in alerts):
        return "yellow"
    if any(st is None for st in statuses) or any(data.is_stale(st) for st in statuses if st):
        return "yellow"
    return "green"
