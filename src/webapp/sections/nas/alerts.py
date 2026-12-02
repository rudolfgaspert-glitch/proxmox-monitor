"""
NAS — уведомления в телефон: ntfy или Telegram.

Настройки задаются на странице «Уведомления» раздела NAS. Проверка
запускается таймером (check-alerts):
  * новая проблема        → сообщение;
  * проблема ушла         → «исправлено»;
  * красная висит сутки   → напоминание.
Только исходящие HTTPS-запросы; на NAS ничего не меняется.
"""
from __future__ import annotations

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

REPEAT_DANGER_SECONDS = 24 * 3600
TIMEOUT = 15

DEFAULT_CONFIG: dict[str, Any] = {
    "channel": "off",              # off | ntfy | telegram
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "tg_token": "",  # nosec B105 — пустой шаблон, токен задаётся в файле 600
    "tg_chat": "",
    "tg_chat_name": "",
    "warnings": True,              # присылать и жёлтые предупреждения
    "lang": "ru",
    # события хостов (раздел «Хосты» → «Уведомления»)
    "host_offline": True,          # хост перестал присылать данные / снова на связи
    "host_reboot": True,           # хост перезагрузился
    "guest_events": True,          # гость остановлен / запущен / перезапущен
    "host_discovered": True,       # в сети найден новый, не привязанный Proxmox
    "security_events": True,       # входы, смена пароля, удаления (core/secnotify.py)
}


def new_topic() -> str:
    # случайное имя темы ntfy: кто его не знает — не подпишется
    return "nas-" + secrets.token_urlsafe(12).replace("_", "").replace("-", "").lower()[:16]


def load_json(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {**default, **data} if isinstance(data, dict) else dict(default)
    except (OSError, json.JSONDecodeError):
        return dict(default)


def save_json(path: Path, data: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_config(path: Path) -> dict:
    cfg = load_json(path, DEFAULT_CONFIG)
    if not cfg.get("ntfy_topic"):
        cfg["ntfy_topic"] = new_topic()
    return cfg


# --------------------------------------------------------------------------
# Отправка
# --------------------------------------------------------------------------

class SendError(Exception):
    pass


def _http(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    # Разрешены только http(s): адрес ntfy проверяется формой, Telegram — фиксированный.
    if not str(url).startswith(("https://", "http://")):
        raise SendError("allowed only http(s) URL")
    from core import security
    if security.outbound_blocked(url):  # loopback, link-local, 0.0.0.0/8, адреса самого CT
        raise SendError("address not allowed")
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method="POST" if data is not None else "GET")
    try:
        with security.open_outbound(req, TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        # Тело ответа не показываем (ни в интерфейсе, ни в журнале): только код.
        raise SendError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise SendError(str(getattr(exc, "reason", exc))) from exc


def send(cfg: dict, title: str, text: str, urgent: bool = False, http: Callable = _http) -> None:
    ch = cfg.get("channel")
    if ch == "ntfy":
        if not cfg.get("ntfy_topic"):
            raise SendError("ntfy: no topic")
        query = urllib.parse.urlencode({"title": title, "priority": "high" if urgent else "default",
                                        "tags": "rotating_light" if urgent else "floppy_disk"})
        url = (cfg.get("ntfy_server") or "https://ntfy.sh").rstrip("/") + "/" + urllib.parse.quote(cfg["ntfy_topic"]) + "?" + query
        http(url, data=text.encode("utf-8"), headers={"Content-Type": "text/plain; charset=utf-8"})
    elif ch == "telegram":
        if not cfg.get("tg_token") or not cfg.get("tg_chat"):
            raise SendError("telegram: no bot token or chat")
        url = f"https://api.telegram.org/bot{cfg['tg_token']}/sendMessage"
        body = json.dumps({"chat_id": cfg["tg_chat"], "text": f"{title}\n{text}",
                           "disable_web_page_preview": True}).encode("utf-8")
        http(url, data=body, headers={"Content-Type": "application/json"})
    else:
        raise SendError("channel is off")


def telegram_find_chat(token: str, http: Callable = _http) -> tuple[str, str] | None:
    """Последний чат, где боту написали /start (или что угодно). → (chat_id, имя)."""
    raw = http(f"https://api.telegram.org/bot{token}/getUpdates")
    data = json.loads(raw.decode("utf-8"))
    if not data.get("ok"):
        raise SendError(data.get("description") or "telegram error")
    for upd in reversed(data.get("result") or []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            name = chat.get("username") or chat.get("title") or " ".join(
                x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            return str(chat["id"]), name or str(chat["id"])
    return None


# --------------------------------------------------------------------------
# Что отправить
# --------------------------------------------------------------------------

def plan(problems: list[dict], state: dict, cfg: dict, now: float) -> tuple[list[dict], list[dict], dict]:
    """→ (новые/повторные, исправленные, новое состояние)."""
    wanted = [p for p in problems if p["level"] == "danger" or cfg.get("warnings", True)]
    active = dict(state.get("active") or {})
    current = {p["key"]: p for p in wanted}
    to_send, resolved = [], []
    for key, p in current.items():
        prev = active.get(key)
        if prev is None or (p["level"] == "danger" and prev.get("level") != "danger"):
            to_send.append(p)
            active[key] = {"level": p["level"], "rendered": p["rendered"], "sent": now, "event": p.get("event", False)}
        elif p.get("event"):
            pass  # разовое событие: одно сообщение, без напоминаний
        elif p["level"] == "danger" and now - prev.get("sent", 0) >= REPEAT_DANGER_SECONDS:
            to_send.append({**p, "repeat": True})
            active[key] = {**prev, "sent": now, "rendered": p["rendered"]}
        else:
            active[key] = {**prev, "level": p["level"], "rendered": p["rendered"]}
    for key in list(active):
        if key not in current:
            gone = active.pop(key)
            if not gone.get("event"):
                resolved.append({"key": key, **gone})
    return to_send, resolved, {"active": active, "checked": now}
