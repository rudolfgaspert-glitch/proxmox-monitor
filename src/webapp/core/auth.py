"""
Один вход объединённого приложения: одна учётная запись.

Имя пользователя не зашито в код — оно задаётся на экране первого входа
вместе с паролем и хранится рядом с хешем пароля (argon2id).

Защита от перебора: 3 неверные попытки → пауза 5 минут. Счётчик — в
state_dir/login_attempts.json, привязан к адресу подключения. Кроме того,
общий счётчик: больше 100 неверных входов за час -> пауза 15 минут для всех
адресов, кроме loopback. Снять блокировку: в консоли хоста Proxmox выполнить
`install.sh reset-setup-code` — он же очищает login_attempts.json в CT.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # на Windows (разработка) fcntl нет: остаётся только блокировка потоков
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

from argon2 import PasswordHasher
# InvalidHash — старое имя, есть во всех версиях argon2-cffi.
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
MAX_LOGIN_ATTEMPTS = 3
LOCKOUT_SECONDS = 5 * 60
SETUP_CODE_LIFETIME_SECONDS = 24 * 3600
GLOBAL_FAIL_LIMIT = 100          # неверных входов с любых адресов...
GLOBAL_FAIL_WINDOW = 3600        # ...за этот период (с)
GLOBAL_LOCKOUT_SECONDS = 15 * 60
_GLOBAL_KEY = "__global__"

PH = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)

_AUTH_FILE = Path("/etc/proxmox-monitor/auth.json")
_STATE_DIR = Path("/var/lib/proxmox-monitor")
_lock = threading.RLock()
_dummy_hash_value: str | None = None


@contextmanager
def _flock(name: str):
    """Блокировка потоков и процессов (два воркера) вокруг чтения-записи файла в state_dir."""
    with _lock:
        if fcntl is None:
            yield
            return
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(_STATE_DIR / name), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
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


def _dummy_hash() -> str:
    """Хеш-пустышка: для неизвестного пользователя argon2 всё равно считается."""
    global _dummy_hash_value
    if _dummy_hash_value is None:
        _dummy_hash_value = PH.hash(secrets.token_hex(16))
    return _dummy_hash_value


def configure(auth_file: str | Path, state_dir: str | Path) -> None:
    global _AUTH_FILE, _STATE_DIR
    _AUTH_FILE = Path(auth_file)
    _STATE_DIR = Path(state_dir)


def auth_file_path() -> Path:
    return _AUTH_FILE


# --- учётная запись -------------------------------------------------------

def load_credentials() -> dict[str, Any] | None:
    try:
        data = json.loads(_AUTH_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("password_hash"):
        return None
    return data


def username() -> str:
    creds = load_credentials() or {}
    return str(creds.get("username") or "")


def has_credentials() -> bool:
    return load_credentials() is not None


def set_credentials(user: str, password: str) -> None:
    """Сохранить учётку. Новый session_version завершает все прошлые сессии."""
    payload = {
        "username": user.strip(),
        "password_hash": PH.hash(password),
        "session_version": secrets.token_hex(16),
    }
    with _flock("auth.lock"):
        _atomic_write(_AUTH_FILE, json.dumps(payload, ensure_ascii=False))


def invalidate_sessions() -> None:
    """Выход: новый session_version на сервере — все куки этого пользователя перестают работать."""
    with _flock("auth.lock"):
        creds = load_credentials()
        if not creds:
            return
        creds["session_version"] = secrets.token_hex(16)
        _atomic_write(_AUTH_FILE, json.dumps(creds, ensure_ascii=False))


def change_password(password: str) -> None:
    set_credentials(username(), password)


def session_version() -> str:
    creds = load_credentials() or {}
    return str(creds.get("session_version") or "")


def session_matches(value: str | None) -> bool:
    """Сессия действительна, пока совпадает версия из auth.json."""
    stored = session_version()
    return bool(stored and value and secrets.compare_digest(stored, str(value)))


# --- одноразовый код настройки -------------------------------------------

def _setup_code_path() -> Path:
    return _STATE_DIR / "setup_code"


def ensure_setup_code() -> str:
    """Вернуть действующий код настройки или создать новый (файл 600)."""
    path = _setup_code_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        code = str(data.get("code") or "")
        created = float(data.get("created_at") or 0)
        if code and time.time() - created < SETUP_CODE_LIFETIME_SECONDS:
            return code
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    code = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
    _STATE_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps({"code": code, "created_at": time.time()}))
    return code


def setup_code_valid(code: str) -> bool:
    """Код настройки верен и ещё не использован."""
    if not code or has_credentials():
        return False
    return secrets.compare_digest(ensure_setup_code(), code.strip())


def consume_setup_code() -> None:
    try:
        _setup_code_path().unlink()
    except OSError:
        pass


def verify(user: str, password: str) -> bool:
    creds = load_credentials()
    stored_user = str((creds or {}).get("username") or "")
    user_ok = bool(creds) and secrets.compare_digest(
        stored_user.encode(), (user or "").strip().encode())
    # Argon2 считается всегда (для неизвестного имени — по хешу-пустышке):
    # время ответа не выдаёт, существует ли пользователь.
    stored_hash = str(creds.get("password_hash")) if user_ok else _dummy_hash()
    try:
        ok = PH.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHash):
        ok = False
    return bool(user_ok and ok)


# --- попытки входа --------------------------------------------------------

def _attempts_path() -> Path:
    return _STATE_DIR / "login_attempts.json"


def _read_attempts() -> dict[str, Any]:
    try:
        data = json.loads(_attempts_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_attempts(data: dict[str, Any]) -> None:
    try:
        _atomic_write(_attempts_path(), json.dumps(data))
    except OSError:
        pass


def _is_loopback(key: str) -> bool:
    try:
        return ipaddress.ip_address(str(key)).is_loopback
    except ValueError:
        return False


def lockout_remaining(key: str) -> int:
    with _flock("attempts.lock"):
        data = _read_attempts()
        now = time.time()
        left = float((data.get(key) or {}).get("locked_until", 0)) - now
        if not _is_loopback(key):
            left = max(left, float((data.get(_GLOBAL_KEY) or {}).get("locked_until", 0)) - now)
        return int(max(0, left))


def _log_failure(key: str, username: str) -> None:
    """Журнал неудачных входов: время, IP, введённое имя. Файл 600."""
    line = json.dumps({
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ip": key,
        "username": (username or "")[:100],
    }, ensure_ascii=False)
    try:
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = _STATE_DIR / "login_failures.log"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def register_failure(key: str, username: str = "") -> tuple[int, int]:
    """Неверный пароль. Возвращает (ошибок подряд, секунд блокировки)."""
    _log_failure(key, username)
    with _flock("attempts.lock"):
        data = _read_attempts()
        now = time.time()
        # Записи старше окна блокировки — мусор: атакующий с 200+ адресов иначе
        # раздувал бы login_attempts.json (находка аудита 5). Чистим при каждой записи.
        for k in list(data):
            if k == _GLOBAL_KEY:
                continue
            entry = data[k] if isinstance(data[k], dict) else {}
            last_fail = float(entry.get("last_fail") or 0)
            locked_until = float(entry.get("locked_until") or 0)
            if max(last_fail, locked_until) + LOCKOUT_SECONDS <= now:
                data.pop(k, None)
        g = data.get(_GLOBAL_KEY) or {}
        recent = [t for t in (g.get("ts") or []) if isinstance(t, (int, float))
                  and now - t < GLOBAL_FAIL_WINDOW][-(GLOBAL_FAIL_LIMIT + 1):]
        recent.append(now)
        g["ts"] = recent
        if len(recent) > GLOBAL_FAIL_LIMIT and float(g.get("locked_until", 0)) <= now:
            g["locked_until"] = now + GLOBAL_LOCKOUT_SECONDS
            g["ts"] = []
        data[_GLOBAL_KEY] = g
        entry = data.get(key) or {"failures": 0, "locked_until": 0}
        if float(entry.get("locked_until", 0)) and time.time() >= float(entry["locked_until"]):
            entry = {"failures": 0, "locked_until": 0}
        entry["failures"] = int(entry.get("failures", 0)) + 1
        entry["last_fail"] = now  # для очистки старых записей выше
        if entry["failures"] >= MAX_LOGIN_ATTEMPTS:
            entry["locked_until"] = time.time() + LOCKOUT_SECONDS
        data[key] = entry
        _write_attempts(data)
        left = float(entry.get("locked_until", 0)) - time.time()
        if not _is_loopback(key):
            left = max(left, float(g.get("locked_until", 0)) - time.time())
        return entry["failures"], int(max(0, left))


def clear_failures(key: str) -> None:
    with _flock("attempts.lock"):
        data = _read_attempts()
        if data.pop(key, None) is not None:
            _write_attempts(data)
