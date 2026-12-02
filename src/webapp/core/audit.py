"""
Журнал действий: кто, что, когда, с какого адреса.

Каждое действие — строка JSON в <state_dir>/audit.log (права 600). В каждой записи
хеш предыдущей (цепочка SHA-256): исправленную, вставленную или удалённую строку
видно при проверке (verify), страница «Журнал действий» показывает результат.
Копия каждой записи уходит строкой «AUDIT {...}» в stderr службы — это журнал
systemd внутри CT, его веб (пользователь pmmon) изменить не может.

Секреты не пишутся: из формы берутся только поля из SAFE_FIELDS.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from . import config

try:
    import fcntl
except ImportError:  # Windows (только разработка)
    fcntl = None  # type: ignore[assignment]

GENESIS = "0" * 64
MAX_BYTES = 5 * 1024 * 1024
SAFE_FIELDS = ("host", "action", "type", "vmid", "guest", "name", "hours", "key", "profile",
               "disk", "test", "channel", "title")
MAX_VALUE = 80

# Действие по адресу формы: (код события, подпись для страницы).
ACTIONS = {
    "/hosts/snapshot": ("snapshot", "Снимок гостя"),
    "/hosts/maintenance": ("maintenance", "Режим обслуживания"),
    "/hosts/notify": ("notify_settings", "Настройки уведомлений"),
    "/nas/alerts": ("notify_settings", "Настройки уведомлений"),
    "/hosts/notify/test": ("notify_test", "Тест уведомлений"),
    "/nas/alerts/test": ("notify_test", "Тест уведомлений"),
    "/hosts/notify/telegram-find": ("notify_tg", "Поиск чата Telegram"),
    "/nas/alerts/telegram-find": ("notify_tg", "Поиск чата Telegram"),
    "/hosts/add": ("host_add", "Код привязки хоста"),
    "/hosts/add/cancel": ("host_add_cancel", "Отмена привязки хоста"),
    "/nas/external/add": ("nas_add", "Добавлен внешний NAS"),
    "/nas/external/delete": ("nas_delete", "Удалён внешний NAS"),
    "/nas/smart-test": ("smart_test", "SMART-тест диска"),
    "/nas/smart-test-all": ("smart_test", "SMART-тест всех дисков"),
    "/api/bind": ("host_bind", "Хост привязан по коду"),
}
LABELS = {code: label for code, label in ACTIONS.values()}
LABELS.update({
    "login": "Вход", "login_failed": "Неверный пароль", "login_locked": "Вход заблокирован",
    "logout": "Выход", "setup": "Первая настройка пароля", "password_change": "Смена пароля",
    "password_change_failed": "Смена пароля отклонена",
})


def log_path() -> Path:
    return config.state_dir() / "audit.log"


def _digest(prev: str, entry: dict) -> str:
    body = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + "\n" + body).encode("utf-8")).hexdigest()


def _last_hash(fh) -> str:
    fh.seek(0, os.SEEK_END)
    size = fh.tell()
    if size == 0:
        return GENESIS
    fh.seek(max(0, size - 8192))
    lines = fh.read().decode("utf-8", "replace").strip().splitlines()
    try:
        return json.loads(lines[-1])["h"]
    except (IndexError, ValueError, KeyError, TypeError):
        return "broken"


def _rotate(path: Path) -> None:
    try:
        if path.stat().st_size > MAX_BYTES:
            os.replace(path, path.with_suffix(".log.1"))
    except OSError:
        pass


def safe_form(form) -> dict[str, str]:
    out = {}
    for k in SAFE_FIELDS:
        v = form.get(k) if form is not None else None
        if v:
            out[k] = str(v)[:MAX_VALUE]
    return out


def record(event: str, user: str | None, ip: str | None, ok: bool = True, **detail: Any) -> dict:
    """Дописать запись. Ошибка записи не ломает запрос — она уходит в stderr."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, "user": user or "",
             "ip": ip or "", "ok": bool(ok)}
    entry.update({k: (str(v)[:200] if not isinstance(v, (dict, bool, int)) else v)
                  for k, v in detail.items() if v not in (None, "", {})})
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(path)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "r+b") as fh:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_EX)
            prev = _last_hash(fh)
            entry["p"] = prev
            entry["h"] = _digest(prev, entry)
            fh.seek(0, os.SEEK_END)
            fh.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
            fh.flush()
        os.chmod(path, 0o600)
    except OSError as exc:
        print(f"AUDIT-ERROR {exc}", file=sys.stderr, flush=True)
    print("AUDIT " + json.dumps(entry, ensure_ascii=False), file=sys.stderr, flush=True)
    return entry


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def verify() -> dict[str, Any]:
    """Проверить цепочку. → {"ok", "count", "bad_line" (1-based) | None}."""
    lines = _lines(log_path())
    prev = None
    for n, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
            h = entry.pop("h")
        except (ValueError, KeyError, TypeError, AttributeError):
            return {"ok": False, "count": len(lines), "bad_line": n}
        # первая строка после ротации продолжает цепочку старого файла
        if prev is not None and entry.get("p") != prev:
            return {"ok": False, "count": len(lines), "bad_line": n}
        if _digest(entry.get("p", ""), entry) != h:
            return {"ok": False, "count": len(lines), "bad_line": n}
        prev = h
    return {"ok": True, "count": len(lines), "bad_line": None}


def read(limit: int = 300) -> list[dict[str, Any]]:
    out = []
    for line in reversed(_lines(log_path())[-limit:]):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entry["label"] = LABELS.get(entry.get("event"), entry.get("event"))
            out.append(entry)
    return out


def known_ip(ip: str) -> bool:
    """Был ли успешный вход с этого адреса (последние 5000 записей)."""
    for entry in read(5000):
        if entry.get("event") == "login" and entry.get("ok") and entry.get("ip") == ip:
            return True
    return False
