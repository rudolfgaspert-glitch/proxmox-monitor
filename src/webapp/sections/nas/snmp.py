"""
Внешние NAS по SNMP: конфиг (snmp-nas.json), секреты (snmp-secrets.json, 0600)
и чтение файлов сборщика /var/lib/proxmox-monitor/snmp/<key>.json.

Секреты (SNMPv3 ключи, community v2c) лежат отдельно от обычного конфига:
веб их не показывает целиком — только последние 4 символа, как тему ntfy.
Имя файла данных — только key по [a-z0-9-]{1,32}, никаких путей из запроса.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from core import config

KEY_RE = re.compile(r"^[a-z0-9-]{1,32}$")
PROFILES = ("synology", "qnap", "generic")
AUTH_PROTOS = ("SHA", "SHA-256")
PRIV_PROTOS = ("AES",)

# Частные сети RFC 1918 + loopback: внешний (публичный) адрес не принимаем.
PRIVATE_NETWORKS = [
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("127.0.0.0/8"),
]

_lock = threading.Lock()

# Флаги сборщика внешних NAS: важность и короткое название (как у хостов).
SNMP_FLAG_SEVERITY = {
    "nas-unreachable": "danger",
    "system-fail": "danger",
    "fan-fail": "danger",
    "disk-fail": "danger",
    "raid-failed": "danger",
    "temp-high": "danger",
    "volume-90": "danger",
    "disk-warn": "warning",
    "raid-degraded": "warning",
    "volume-80": "warning",
    "insecure-v2c": "warning",
}
SNMP_FLAG_STATE = {
    "nas-unreachable": "NAS не отвечает по SNMP",
    "system-fail": "NAS сообщает о сбое системы",
    "fan-fail": "Отказ вентилятора",
    "disk-fail": "Диск сообщает об отказе",
    "raid-failed": "RAID том отказал",
    "temp-high": "Высокая температура",
    "volume-90": "Том заполнен на 90%+",
    "disk-warn": "Диск в состоянии warn",
    "raid-degraded": "RAID том degraded",
    "volume-80": "Том заполнен на 80%+",
    "insecure-v2c": "SNMPv2c без шифрования",
}


def snmp_dir() -> Path:
    """Папка, куда сборщик кладёт <key>.json."""
    return config.state_dir() / "snmp"


def nas_config_path() -> Path:
    return config.state_dir() / "snmp-nas.json"


def secrets_path() -> Path:
    return config.state_dir() / "snmp-secrets.json"


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _save_json(path: Path, data: Any, mode: int) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def list_nas() -> list[dict[str, Any]]:
    """Список внешних NAS из конфига (без секретов)."""
    raw = _load_json(nas_config_path())
    if not isinstance(raw, dict):
        return []
    items = raw.get("nas")
    return [n for n in items if isinstance(n, dict) and n.get("key")] if isinstance(items, list) else []


def has_external_nas() -> bool:
    return bool(list_nas())


def get_nas(key: str) -> dict[str, Any] | None:
    if not KEY_RE.match(key or ""):
        return None
    for n in list_nas():
        if n.get("key") == key:
            return n
    return None


def validate_host(host: str) -> bool:
    """Только частные адреса (RFC 1918 + loopback)."""
    try:
        ip = ipaddress.IPv4Address((host or "").strip())
    except ipaddress.AddressValueError:
        return False
    return any(ip in net for net in PRIVATE_NETWORKS)


SECRET_RE = re.compile(r"^[\x21-\x7e]{1,128}$")   # как в сборщике: печатные ASCII без пробелов
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _valid_secret_value(value: Any, min_len: int = 1) -> bool:
    """Секрет уходит строкой в snmp.conf: пробел или перевод строки дали бы чужую директиву."""
    return isinstance(value, str) and len(value) >= min_len and bool(SECRET_RE.match(value))


def add_nas(form: dict) -> tuple[bool, str, dict | None]:
    """Добавить NAS из формы. Возвращает (ok, сообщение, запись без секретов)."""
    key = (form.get("key") or "").strip().lower()
    host = (form.get("host") or "").strip()
    profile = (form.get("profile") or "").strip()
    use_v2c = form.get("v2c") == "1"

    if not KEY_RE.match(key):
        return False, "Ключ NAS: только [a-z0-9-]{1,32}.", None
    if not validate_host(host):
        return False, "Адрес NAS должен быть из частной сети (10/8, 172.16/12, 192.168/16).", None
    if profile not in PROFILES:
        return False, "Профиль: synology, qnap или generic.", None
    if get_nas(key) is not None:
        return False, f"NAS с ключом «{key}» уже добавлен.", None

    secrets: dict[str, Any] = {}
    entry: dict[str, Any] = {"key": key, "host": host, "profile": profile}
    if use_v2c:
        community = (form.get("community") or "").strip()
        if not _valid_secret_value(community):
            return False, "Community для SNMPv2c: 1–128 печатных символов без пробелов.", None
        entry["v2c"] = True
        secrets[key] = {"v2c": {"community": community}}
    else:
        user = (form.get("user") or "").strip()
        auth_proto = (form.get("auth_proto") or "").strip()
        auth_key = (form.get("auth_key") or "").strip()
        priv_proto = (form.get("priv_proto") or "").strip()
        priv_key = (form.get("priv_key") or "").strip()
        if not USER_RE.match(user):
            return False, "SNMPv3 user: латиница, цифры, . _ - (до 64).", None
        if auth_proto not in AUTH_PROTOS:
            return False, "auth_proto: SHA или SHA-256.", None
        if priv_proto not in PRIV_PROTOS:
            return False, "priv_proto: только AES.", None
        if not _valid_secret_value(auth_key, 8) or not _valid_secret_value(priv_key, 8):
            return False, "Ключи auth и priv: 8–128 печатных символов без пробелов.", None
        entry["v3"] = {"user": user, "auth_proto": auth_proto, "priv_proto": priv_proto}
        secrets[key] = {"v3": {"user": user, "auth_proto": auth_proto,
                                "auth_key": auth_key, "priv_proto": priv_proto,
                                "priv_key": priv_key}}

    with _lock:
        nas_list = list_nas()
        nas_list.append(entry)
        if not _save_json(nas_config_path(), {"nas": nas_list}, 0o640):
            return False, "Не удалось записать конфиг NAS.", None
        all_secrets = _load_json(secrets_path())
        if not isinstance(all_secrets, dict):
            all_secrets = {}
        all_secrets.update(secrets)
        if not _save_json(secrets_path(), all_secrets, 0o600):
            return False, "Не удалось записать файл секретов.", None
    return True, "NAS добавлен.", {**entry, "secrets_hint": _hint_of(secrets[key])}


def remove_nas(key: str, confirm_key: str) -> tuple[bool, str]:
    """Удалить NAS — только с вводом его ключа."""
    if not KEY_RE.match(key or "") or key != (confirm_key or "").strip().lower():
        return False, "Ключ не совпал — NAS не удалён."
    with _lock:
        nas_list = list_nas()
        remaining = [n for n in nas_list if n.get("key") != key]
        if len(remaining) == len(nas_list):
            return False, "Такого NAS нет в конфиге."
        if not _save_json(nas_config_path(), {"nas": remaining}, 0o640):
            return False, "Не удалось записать конфиг NAS."
        all_secrets = _load_json(secrets_path())
        if isinstance(all_secrets, dict) and key in all_secrets:
            del all_secrets[key]
            _save_json(secrets_path(), all_secrets, 0o600)
        # Файл данных сборщика тоже убираем, чтобы карточка не висела.
        try:
            (snmp_dir() / f"{key}.json").unlink()
        except OSError:
            pass
    return True, "NAS удалён."


def _hint_of(secret_entry: dict) -> str:
    """Последние 4 символа самого длинного секрета — как тема ntfy."""
    values = [v for part in secret_entry.values() if isinstance(part, dict)
              for v in part.values() if isinstance(v, str)]
    if not values:
        return ""
    longest = max(values, key=len)
    return "…" + longest[-4:]


def secret_hint(key: str) -> str:
    """…XXXX для страницы (секрет целиком никогда не уходит в шаблон)."""
    if not KEY_RE.match(key or ""):
        return ""
    data = _load_json(secrets_path())
    if not isinstance(data, dict):
        return ""
    entry = data.get(key)
    return _hint_of(entry) if isinstance(entry, dict) else ""


def nas_config_for_collector() -> dict[str, Any] | None:
    """Конфиг для сборщика: общие поля + секреты из отдельного файла 0600."""
    nas_list = list_nas()
    if not nas_list:
        return None
    secrets = _load_json(secrets_path())
    if not isinstance(secrets, dict):
        secrets = {}
    merged = []
    for n in nas_list:
        item = {"key": n["key"], "host": n["host"], "profile": n["profile"]}
        sec = secrets.get(n["key"])
        if isinstance(sec, dict):
            item.update(sec)
        merged.append(item)
    return {"nas": merged}


def load_snmp_file(key: str) -> dict[str, Any] | None:
    """Прочитать snmp/<key>.json. Имя файла — только валидный key, без путей."""
    if not KEY_RE.match(key or ""):
        return None
    return _load_json(snmp_dir() / f"{key}.json") or None


def load_all_snmp() -> list[dict[str, Any]]:
    """Все файлы данных внешних NAS (только из папки snmp, имена — валидные key)."""
    out: list[dict[str, Any]] = []
    try:
        entries = sorted(snmp_dir().iterdir())
    except OSError:
        return out
    for path in entries:
        if not path.name.endswith(".json"):
            continue
        key = path.name[:-5]
        if not KEY_RE.match(key):
            continue
        data = _load_json(path)
        if isinstance(data, dict) and data.get("key") == key:
            out.append(data)
    return out


def snmp_problems(items: list[dict[str, Any]] | None = None,
                  stale_seconds: int | None = None) -> list[dict[str, Any]]:
    """Проблемы внешних NAS: флаги + устаревание данных. Одна логика для обзора и уведомлений."""
    from core.common import _, get_lang
    from core.formatting import fmt_age
    from core.timeutil import age_seconds

    out: list[dict[str, Any]] = []
    lang = get_lang()
    threshold = stale_seconds if stale_seconds is not None else config.nas_stale_seconds()

    def add(pkey, level, text, event=False, **kw):
        out.append({"key": pkey, "level": level, "text": text, "kw": kw, "event": event})

    for item in (items if items is not None else load_all_snmp()):
        key = item.get("key") or "?"
        prefix = f"snmp:{key}"
        age = age_seconds(item.get("collected_at"))
        if age is None or age > threshold:
            add(f"{prefix}:stale", "danger",
                "Внешний NAS {key} давно не присылал данные ({age}).",
                key=key, age=fmt_age(age, lang))
        if not item.get("reachable"):
            add(f"{prefix}:unreachable", "danger",
                "Внешний NAS {key} ({host}) не отвечает по SNMP.", key=key, host=item.get("host") or "?")
        for flag in item.get("flags") or []:
            if flag == "nas-unreachable":
                continue  # уже показано выше
            sev = SNMP_FLAG_SEVERITY.get(flag, "warning")
            add(f"{prefix}:{flag}", sev,
                "Внешний NAS {key}: {flag}.", key=key,
                flag=_(SNMP_FLAG_STATE.get(flag, flag)))
    return out
