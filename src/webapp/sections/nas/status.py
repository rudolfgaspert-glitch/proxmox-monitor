"""
Цвет точки на кнопке раздела «NAS» в шапке.
"""
from __future__ import annotations

from core import config

from . import data, snmp


def color() -> str:
    if not config.nas_enabled():
        return "gray"
    status = data.load_status()
    problems = data.compute_problems(status) if status else []
    problems += snmp.snmp_problems()
    if any(p["level"] == "danger" for p in problems):
        return "red"
    if any(p["level"] == "warning" for p in problems):
        return "yellow"
    if status is None and not snmp.has_external_nas():
        return "gray"
    return "green"
