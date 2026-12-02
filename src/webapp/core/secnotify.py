"""
Уведомления о действиях, важных для безопасности: вход с нового адреса,
блокировка входа, смена пароля, первая настройка, удаление снимка или NAS,
изменение настроек уведомлений, привязка нового хоста.

Канал тот же, что у тревог (alerts.json). Флажок «security_events» на странице
«Уведомления», по умолчанию включён. Отправка — в фоновом потоке, чтобы медленный
ntfy/Telegram не задерживал страницу; ошибка отправки только пишется в stderr.
"""
from __future__ import annotations

import sys
import threading

from .common import _

# Событие журнала → нужно ли уведомление (и всегда ли, или только при успехе).
NOTIFY_EVENTS = {
    "login_new_ip", "login_locked", "password_change", "setup",
    "nas_delete", "notify_settings", "host_bind", "snapshot_delete",
}


def _cfg():
    from sections.nas import alerts
    from .notify_page import cfg_path
    return alerts, alerts.load_config(cfg_path())


def _deliver(alerts, cfg, title: str, text: str) -> None:
    try:
        alerts.send(cfg, title, text, urgent=True)
    except Exception as exc:  # noqa: BLE001 — уведомление не должно ронять веб
        print(f"secnotify: {exc}", file=sys.stderr, flush=True)


def notify(event: str, text: str, cfg=None, wait: bool = False) -> bool:
    """Отправить, если канал включён и флажок не снят. → True, если ушло в отправку."""
    if event not in NOTIFY_EVENTS:
        return False
    try:
        alerts, loaded = _cfg()
    except Exception as exc:  # noqa: BLE001
        print(f"secnotify: config: {exc}", file=sys.stderr, flush=True)
        return False
    cfg = cfg or loaded
    if cfg.get("channel") in (None, "", "off") or not cfg.get("security_events", True):
        return False
    title = str(_("🔐 Proxmox Monitor: безопасность"))
    t = threading.Thread(target=_deliver, args=(alerts, cfg, title, text), daemon=True)
    t.start()
    if wait:
        t.join(20)
    return True
