"""
Конфигурация объединённого приложения Proxmox Monitor.

Источник — JSON-файл (по умолчанию config.json рядом с run.py; путь можно задать
через PROXMOX_MONITOR_CONFIG). Формат:

    {
      "app":   {"state_dir": "...", "auth_file": "...", "secure_cookie": false},
      "hosts": {"data_root": "...", "stale_seconds": 180,
                "items": [{"key": "pve", "ip": "10.0.0.1", "title": "pve"}]},
      "nas":   {"status_json": "...", "smart_state": "...", "requests_dir": "...",
                "shares_root": "...", "alerts_file": "...", "stale_seconds": 900}
    }

Пути могут быть абсолютными или относительными к каталогу самого конфига.
Раздел включается, только если он реально настроен (см. has_hosts / nas_status_path).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "app": {
        "state_dir": "/var/lib/proxmox-monitor",
        "auth_file": "/etc/proxmox-monitor/auth.json",
        "secret": None,  # nosec B105 — пустое значение, не пароль
        "secure_cookie": False,
        "reset_hint": "proxmox-monitor reset-password",
        "page_url": "",
        "allowed_networks": [
            "127.0.0.0/8", "::1/128",
            "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
            "fc00::/7", "fe80::/10",
        ],
    },
    "hosts": {
        "data_root": "/var/lib/host-monitor-web",
        "stale_seconds": 180,
        "items": [],
    },
    "nas": {
        "status_json": "",
        "smart_state": "",
        "requests_dir": "",
        "shares_root": "",
        "alerts_file": "",
        "stale_seconds": 900,
    },
}

_PATH_KEYS = {
    "app": ("state_dir", "auth_file"),
    "hosts": ("data_root",),
    "nas": ("status_json", "smart_state", "requests_dir", "shares_root", "alerts_file"),
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _resolve(base_dir: Path, value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    path = Path(value)
    return str(path if path.is_absolute() else (base_dir / path))


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path or os.environ.get("PROXMOX_MONITOR_CONFIG") or (APP_ROOT / "config.json"))
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"Не удалось прочитать конфиг {cfg_path}: {exc}")
    cfg = _deep_merge(DEFAULTS, raw if isinstance(raw, dict) else {})
    base = cfg_path.resolve().parent
    for section, keys in _PATH_KEYS.items():
        for key in keys:
            cfg[section][key] = _resolve(base, cfg[section].get(key))
    cfg["_config_path"] = str(cfg_path)
    cfg["_config_exists"] = cfg_path.exists()
    return cfg


CONFIG: dict[str, Any] = load_config()


# --- app ------------------------------------------------------------------

def auth_file() -> Path:
    return Path(CONFIG["app"]["auth_file"])


def state_dir() -> Path:
    return Path(CONFIG["app"]["state_dir"])


def secret() -> str | None:
    return CONFIG["app"].get("secret") or None


def secure_cookie() -> bool:
    return bool(CONFIG["app"].get("secure_cookie"))


def reset_hint() -> str:
    return CONFIG["app"].get("reset_hint") or "proxmox-monitor reset-password"


def page_url() -> str:
    return CONFIG["app"].get("page_url") or ""


def allowed_networks() -> list[str]:
    return list(CONFIG["app"].get("allowed_networks") or [])


# --- hosts ----------------------------------------------------------------

def hosts_items() -> list[dict]:
    items = CONFIG["hosts"].get("items") or []
    return [i for i in items if isinstance(i, dict) and i.get("key")]


def hosts_data_root() -> Path:
    return Path(CONFIG["hosts"]["data_root"])


def hosts_stale_seconds() -> int:
    try:
        return int(CONFIG["hosts"].get("stale_seconds") or 180)
    except (TypeError, ValueError):
        return 180


def has_hosts() -> bool:
    """Есть настроенные хосты или хотя бы один привязанный через /api/bind."""
    if hosts_items():
        return True
    try:
        data = json.loads((state_dir() / "hosts.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool(isinstance(data, dict) and data.get("hosts"))


# --- nas ------------------------------------------------------------------

def nas_status_path() -> Path | None:
    value = CONFIG["nas"].get("status_json")
    return Path(value) if value else None


def nas_enabled() -> bool:
    """NAS включён, когда есть ZFS-пул (status.json существует) ИЛИ добавлен
    хоть один внешний NAS по SNMP (snmp-nas.json в каталоге состояния)."""
    path = nas_status_path()
    if path and path.exists():
        return True
    from sections.nas import snmp as _snmp
    return _snmp.has_external_nas()


def nas_smart_state_path() -> Path | None:
    value = CONFIG["nas"].get("smart_state")
    if value:
        return Path(value)
    sp = nas_status_path()
    return sp.parent / "smart_test.json" if sp else None


def nas_requests_dir() -> Path | None:
    value = CONFIG["nas"].get("requests_dir")
    return Path(value) if value else None


def nas_shares_root() -> Path | None:
    value = CONFIG["nas"].get("shares_root")
    return Path(value) if value else None


def nas_alerts_file() -> Path | None:
    value = CONFIG["nas"].get("alerts_file")
    if value:
        return Path(value)
    sp = nas_status_path()
    return sp.parent / "alerts.json" if sp else None


def nas_stale_seconds() -> int:
    try:
        return int(CONFIG["nas"].get("stale_seconds") or 900)
    except (TypeError, ValueError):
        return 900
