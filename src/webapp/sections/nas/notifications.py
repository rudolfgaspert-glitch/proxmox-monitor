"""
Фоновая проверка проблем NAS и отправка уведомлений (ntfy / Telegram).
Вызывается из CLI: `python3 run.py check-alerts` (таймер systemd).
"""
from __future__ import annotations

import html
import sys
import time

from core import config
from core.common import _, pop_lang, push_lang

from . import alerts, data, snmp


def _plain(m) -> str:
    # _() возвращает Markup с уже экранированными подстановками.
    # Для текста уведомления снимаем экранирование без создания нового Markup.
    return html.unescape(str(m))


def _state_path():
    return config.state_dir() / "alerts_state.json"


def render_alert_message(status: dict | None, to_send: list[dict],
                         resolved: list[dict]) -> tuple[str, str, bool]:
    lines = []
    for p in to_send:
        mark = "🔴" if p["level"] == "danger" else "🟡"
        lines.append(f"{mark} {p['rendered']}" + (f" {_plain(_('(напоминание)'))}" if p.get("repeat") else ""))
    for r in resolved:
        lines.append("✅ " + _plain(_("Исправлено: {text}", text=r["rendered"])))
    page_url = config.page_url()
    if page_url:
        lines.append(page_url)
    title = _plain(_("NAS Monitor: {host}", host=(status or {}).get("host") or "NAS"))
    return title, "\n".join(lines), any(p["level"] == "danger" for p in to_send)


def run_alert_check(now: float | None = None, http=None) -> int:
    """Одна проверка: отправить новое/исправленное. 0 — ок, 1 — не удалось отправить."""
    cfg_path = config.nas_alerts_file()
    if cfg_path is None:
        return 0
    cfg = alerts.load_config(cfg_path)
    if cfg.get("channel") == "off":
        return 0
    push_lang(cfg.get("lang") or "ru")
    try:
        status = data.load_status()
        problems = data.compute_problems(status) if status else []
        problems += snmp.snmp_problems()
        items = [{"key": p["key"], "level": p["level"], "event": p["event"],
                  "rendered": _plain(_(p["text"], **p["kw"]))}
                 for p in problems]
        state = alerts.load_json(_state_path(), {})
        to_send, resolved, new_state = alerts.plan(items, state, cfg, now or time.time())
        if to_send or resolved:
            title, text, urgent = render_alert_message(status, to_send, resolved)
            alerts.send(cfg, title, text, urgent, **({"http": http} if http else {}))
        alerts.save_json(_state_path(), new_state)
        return 0
    except alerts.SendError as exc:
        # состояние не сохраняем — повторим через 5 минут
        print(f"alert send failed: {exc}", file=sys.stderr)
        return 1
    finally:
        pop_lang()
