"""
Общие помощники: язык интерфейса, перевод, CSRF-токен, текущее время.
Ими пользуются и core, и оба раздела.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from flask import has_request_context, request, session

from . import i18n

# Язык фоновой рассылки (вне запроса браузера): push/pop вокруг отправки.
_FORCED_LANG: list[str] = []


def get_lang() -> str:
    if _FORCED_LANG:
        return _FORCED_LANG[-1]
    if not has_request_context():
        return "ru"
    lang = request.cookies.get("lang")
    if lang in i18n.LANGS:
        return lang
    return request.accept_languages.best_match(["ru", "zh", "en"], default=i18n.DEFAULT_LANG) or i18n.DEFAULT_LANG


# Тема оформления: auto — как в системе (prefers-color-scheme), иначе выбранная в меню.
THEMES = ("auto", "light", "dark")


def get_theme() -> str:
    if not has_request_context():
        return "auto"
    t = request.cookies.get("theme")
    return t if t in THEMES else "auto"


def translate(text: str, /, **kw):
    return i18n.translate(text, get_lang(), **kw)


# Короткий псевдоним для шаблонов и модулей.
_ = translate


def now() -> datetime:
    return datetime.now(timezone.utc)


def csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


def client_key() -> str:
    # Прокси нет — берём адрес соединения. X-Forwarded-For не доверяем,
    # иначе блокировку можно обойти подменой заголовка.
    return request.remote_addr or "unknown"


def push_lang(lang: str) -> None:
    _FORCED_LANG.append(lang)


def pop_lang() -> None:
    if _FORCED_LANG:
        _FORCED_LANG.pop()
