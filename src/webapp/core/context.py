"""
Глобальные переменные шаблонов: шапка (разделы/вкладки/точки), язык, CSRF,
имя пользователя и таблицы флагов Host Monitor.
"""
from __future__ import annotations

from markupsafe import Markup

from sections.hosts.flags import FLAG_DESC, FLAG_SEVERITY, FLAG_STATE

from . import auth, config, i18n, section_state
from .common import _, csrf_token, get_lang, get_theme


def inject_globals() -> dict:
    active = section_state.active_section()
    return {
        "csrf_token": csrf_token(),
        "username": auth.username(),
        "_": _,
        "lang": get_lang(),
        "langs": i18n.LANGS,
        "theme": get_theme(),
        "themes": (("auto", "Как в системе"), ("light", "Светлая"), ("dark", "Тёмная")),
        "sections": section_state.build_sections(active),
        "tabs": section_state.build_tabs(active),
        "active_section": active,
        "reset_hint": config.reset_hint(),
        "flag_desc": FLAG_DESC,
        "flag_severity": FLAG_SEVERITY,
        "flag_state": FLAG_STATE,
        "stale_seconds": config.hosts_stale_seconds(),
        "Markup": Markup,
    }
