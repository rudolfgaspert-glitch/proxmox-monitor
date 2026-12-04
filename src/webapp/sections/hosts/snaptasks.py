"""
Задания снимков (создать / удалить) для хостов, где владелец разрешил снимки.

Веб передаёт только данные {task, action, type, vmid, name}. Проверяет и
выполняет их сам хост (hm_snapshot.py): гость должен существовать, удалить
можно только снимок монитора pm-ГГГГММДД-ЧЧММСС, который есть в конфиге гостя;
ручные снимки и vzdump хост отклоняет, не чаще 6 заданий в час. В вебе удаление —
только с вводом точного имени.

Доставка:
  * хост с вебом (из config.json, есть папка запросов) — файл
    snap-<task>.json в папке запросов, его забирает path-юнит на хосте;
  * привязанный агентом хост — очередь в state_dir, агент забирает задания
    в ответе на свою следующую отправку /api/ingest (раз в 2 минуты).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from core import config, hostreg

PM_SNAP_RE = re.compile(r"^pm-\d{8}-\d{6}$")
# Допустимое имя снимка Proxmox (как в hm_snapshot.py); удалять из веба можно только PM_SNAP_RE.
SNAP_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,39}$")
PROTECTED_SNAPS = {"vzdump", "current"}
MAX_QUEUE = 4
MAX_PER_HOUR = 6
DELIVER_AT_ONCE = 2
# Межпроцессная блокировка (gunicorn -w 2): file_lock из hostreg, не threading.Lock.
# threading-лок остаётся на случай платформ без fcntl (Windows-разработка).
_lock = threading.RLock()


class _QueueLock:
    """file_lock + threading-лок: эксклюзив и между потоками, и между процессами."""

    def __init__(self):
        self._fl = None

    def __enter__(self):
        _lock.acquire()
        self._fl = hostreg.file_lock("snaptasks.lock")
        self._fl.__enter__()
        return self

    def __exit__(self, *exc):
        try:
            self._fl.__exit__(*exc)
        finally:
            self._fl = None
            _lock.release()
        return False


_queue_lock = _QueueLock()


def _queue_dir() -> Path:
    return config.state_dir() / "snap-queue"


def _queue_path(key: str) -> Path:
    return _queue_dir() / f"{key}.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    # Атомарная запись с уникальным именем временного файла (hostreg.atomic_write):
    # фиксированный «.name.tmp» два воркера gunicorn писали бы одновременно.
    hostreg.atomic_write(path, json.dumps(data, ensure_ascii=False), mode=0o600)


def is_local(key: str) -> bool:
    """Хост из config.json (рядом с вебом) — задания через папку запросов."""
    return any(i.get("key") == key for i in config.hosts_items())


def enabled(status: dict | None) -> bool:
    return bool(status) and "snapshots" in (status.get("caps") or [])


def guest_known(status: dict, gtype: str, vmid: int) -> bool:
    for g in (status.get("inventory") or status.get("guests") or []):
        if g.get("type") == gtype and g.get("id") == vmid:
            return True
    return False


def snapshot_blocked(status: dict, gtype: str, vmid: int) -> str:
    """'' — снимать можно; иначе причина от сборщика ('bind' | 'storage')."""
    for g in status.get("inventory") or []:
        if g.get("type") == gtype and g.get("id") == vmid and g.get("snap") is False:
            return g.get("snap_why") or "storage"
    return ""


def snapshot_known(status: dict, gtype: str, vmid: int, name: str) -> bool:
    return any(s.get("type") == gtype and s.get("id") == vmid and s.get("name") == name
               for s in status.get("snapshots") or [])


def deletable(name: str | None) -> bool:
    """Из веба удаляется только снимок монитора (pm-ГГГГММДД-ЧЧММСС): хост отклоняет остальные."""
    return bool(name) and bool(PM_SNAP_RE.match(name)) and name not in PROTECTED_SNAPS


def submit(key: str, status: dict, action: str, gtype: str, vmid: int, name: str = "") -> str:
    """Поставить задание. → '' при успехе, иначе код причины."""
    if not enabled(status):
        return "disabled"
    if action not in ("create", "delete") or gtype not in ("lxc", "qemu"):
        return "invalid"
    if not guest_known(status, gtype, vmid):
        return "unknown_guest"
    if action == "create" and snapshot_blocked(status, gtype, vmid):
        return "not_supported_" + snapshot_blocked(status, gtype, vmid)
    if action == "delete":
        if not deletable(name):
            return "protected_snapshot" if name in PROTECTED_SNAPS else "invalid"
        if not snapshot_known(status, gtype, vmid, name):
            return "no_such_snapshot"
    task = {"task": secrets.token_hex(8), "action": action, "type": gtype, "vmid": vmid}
    if action == "delete":
        task["name"] = name
    now = time.time()
    with _queue_lock:
        q = _load(_queue_path(key))
        sent = [t for t in q.get("sent") or [] if isinstance(t, (int, float)) and now - t < 3600]
        pending = [t for t in q.get("pending") or [] if isinstance(t, dict)]
        if len(sent) + len(pending) >= MAX_PER_HOUR:
            return "rate_limited"
        if len(pending) >= MAX_QUEUE:
            return "queue_full"
        if is_local(key):
            if not _write_local(task):
                return "no_request_dir"
            sent.append(now)
        else:
            pending.append({**task, "queued": now})
        _save(_queue_path(key), {"pending": pending, "sent": sent, "last": {**task, "queued": now}})
    return ""


def _write_local(task: dict) -> bool:
    directory = config.nas_requests_dir()
    if not directory or not directory.is_dir():
        return False
    final = directory / f"snap-{task['task']}.json"
    tmp = directory / f".snap-{task['task']}.tmp"
    try:
        tmp.write_text(json.dumps(task), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, final)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def take_for_agent(key: str, status: dict) -> list[dict]:
    """Отдать агенту до двух заданий (только если хост сам заявил caps=snapshots)."""
    if not enabled(status):
        return []
    now = time.time()
    with _queue_lock:
        path = _queue_path(key)
        if not path.exists():
            return []
        q = _load(path)
        pending = [t for t in q.get("pending") or [] if isinstance(t, dict)
                   and now - float(t.get("queued") or 0) < 3600]  # старше часа — выбросить
        out = pending[:DELIVER_AT_ONCE]
        sent = [t for t in q.get("sent") or [] if isinstance(t, (int, float)) and now - t < 3600]
        sent += [now] * len(out)
        _save(path, {**q, "pending": pending[DELIVER_AT_ONCE:], "sent": sent})
    return [{k: t[k] for k in ("task", "action", "type", "vmid", "name") if k in t} for t in out]


def pending_count(key: str) -> int:
    return len(_load(_queue_path(key)).get("pending") or [])
