"""
Реестр хостов, привязанных к вебу, и одноразовые коды привязки.

Токен хоста существует только в момент выдачи (его сохраняет агент на хосте).
Веб хранит SHA-256 токена в файле 600; коды привязки — тоже только хешами.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config

try:  # на Windows (разработка) fcntl нет: остаётся только блокировка потоков
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

BIND_CODE_TTL_SECONDS = 10 * 60
EXPIRED_KEEP_SECONDS = 24 * 3600  # просроченные коды видны на странице добавления сутки
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
# Ключи, которые нельзя отдать хосту: «nas» — папка статуса NAS в корне данных.
RESERVED_KEYS = frozenset({"nas"})
_lock = threading.RLock()


class BindError(Exception):
    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.message = message
        self.status = status


@contextmanager
def file_lock(name: str = "registry.lock"):
    """Эксклюзивная блокировка на время «прочитал-изменил-записал»: потоки и процессы
    (два воркера gunicorn). Файл блокировки лежит в state_dir."""
    with _lock:
        if fcntl is None:
            yield
            return
        d = config.state_dir()
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(d / name), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    """Запись через временный файл в той же папке + os.replace (имя уникально)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _hosts_path() -> Path:
    return config.state_dir() / "hosts.json"


def _codes_path() -> Path:
    return config.state_dir() / "bind_codes.json"


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write(path: Path, data: dict[str, Any]) -> None:
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def list_hosts() -> dict[str, dict[str, Any]]:
    hosts = _read(_hosts_path()).get("hosts") or {}
    return hosts if isinstance(hosts, dict) else {}


def public_hosts() -> list[dict[str, Any]]:
    """Без хешей токенов — для страниц и списка хостов."""
    out = []
    for key, rec in list_hosts().items():
        out.append({"key": key, "title": rec.get("title") or key,
                    "ip": rec.get("ip") or "", "bound": bool(rec.get("token_hash")),
                    "last_seen": rec.get("last_seen"),
                    "expected_ip": rec.get("expected_ip") or "",
                    "ip_mismatch": bool(rec.get("ip_mismatch"))})
    return out


def host_exists(key: str) -> bool:
    return (key in RESERVED_KEYS or key in list_hosts()
            or any(h["key"] == key for h in config.hosts_items()))


def make_key(title: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    base = base[:24] or "host"
    if not KEY_RE.match(base):
        base = "host"
    key, n = base, 2
    while host_exists(key):
        key = f"{base}{n}"
        n += 1
    return key


def create_bind_code(key: str, title: str = "", expected_ip: str = "") -> tuple[str, int]:
    """Создать одноразовый код привязки на 10 минут. Возвращает (код, срок)."""
    key = (key or "").strip()
    if not KEY_RE.match(key) or key in RESERVED_KEYS:
        raise BindError("Недопустимый ключ хоста.", 400)
    if host_exists(key):
        raise BindError("Хост с таким ключом уже есть.", 409)
    code = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
    expires = int(time.time()) + BIND_CODE_TTL_SECONDS
    with file_lock():
        data = _read(_codes_path())
        codes = data.setdefault("codes", {})
        now = time.time()
        for h, rec in list(codes.items()):
            if float(rec.get("expires_at") or 0) + EXPIRED_KEEP_SECONDS < now:
                codes.pop(h, None)
        codes[hash_secret(code)] = {"host_key": key, "title": title or key,
                                    "created_at": _now_iso(), "expires_at": expires}
        if expected_ip:
            codes[hash_secret(code)]["expected_ip"] = str(expected_ip)[:15]
        _write(_codes_path(), data)
    return code, expires


def pending_codes(now: float | None = None) -> list[dict[str, Any]]:
    """Выданные, но не использованные коды — без кода и его хеша."""
    now = time.time() if now is None else now
    out = []
    for rec in (_read(_codes_path()).get("codes") or {}).values():
        key = rec.get("host_key") or ""
        if not KEY_RE.match(key):
            continue
        exp = float(rec.get("expires_at") or 0)
        if exp + EXPIRED_KEEP_SECONDS < now:
            continue
        out.append({"key": key, "title": rec.get("title") or key,
                    "expected_ip": rec.get("expected_ip") or "",
                    "expires_at": exp, "expired": exp < now})
    out.sort(key=lambda r: r["expires_at"], reverse=True)
    return out


def bind(code: str, source_ip: str | None = None) -> dict[str, Any]:
    """Обменять код привязки на токен хоста. Код одноразовый.

    Если у кода задан expected_ip, а запрос пришёл с другого адреса (source_ip не None),
    привязка отклоняется (403), код остаётся действительным."""
    code = (code or "").strip()
    if not code:
        raise BindError("Не указан код привязки.", 400)
    with file_lock():
        data = _read(_codes_path())
        codes = data.get("codes") or {}
        digest = hash_secret(code)
        rec = codes.get(digest)
        if not rec or float(rec.get("expires_at") or 0) < time.time():
            raise BindError("Код привязки неверен, истёк или уже использован.", 403)
        expected = str(rec.get("expected_ip") or "")
        if expected and source_ip is not None and str(source_ip) != expected:
            raise BindError("Код привязки выдан для другого адреса хоста.", 403)
        key = rec.get("host_key") or ""
        if not KEY_RE.match(key) or key in RESERVED_KEYS:
            raise BindError("Недопустимый ключ хоста.", 400)
        title = rec.get("title") or key
        codes.pop(digest, None)
        _write(_codes_path(), data)

        hosts = _read(_hosts_path()).setdefault("hosts", {})
        token = secrets.token_urlsafe(32)
        hosts[key] = {"title": title, "token_hash": hash_secret(token),
                      "created_at": _now_iso(), "last_seen": None, "ip": ""}
        if rec.get("expected_ip"):
            hosts[key]["expected_ip"] = str(rec["expected_ip"])
        _write(_hosts_path(), {"hosts": hosts})
    return {"key": key, "title": title, "token": token}


def host_by_token(token: str) -> str | None:
    """Найти ключ хоста по токену (сравнение постоянного времени)."""
    if not token:
        return None
    digest = hash_secret(token)
    for key, rec in list_hosts().items():
        stored = str(rec.get("token_hash") or "")
        if stored and secrets.compare_digest(stored, digest):
            return key
    return None


def update_seen(key: str, ip: str = "") -> None:
    with file_lock():
        data = _read(_hosts_path())
        hosts = data.get("hosts") or {}
        if key not in hosts:
            return
        hosts[key]["last_seen"] = _now_iso()
        if ip:
            hosts[key]["ip"] = str(ip)[:64]
            exp = hosts[key].get("expected_ip")
            if exp:
                hosts[key]["ip_mismatch"] = str(ip)[:64] != exp
        _write(_hosts_path(), {"hosts": hosts})
