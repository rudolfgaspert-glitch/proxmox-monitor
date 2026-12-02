"""Временный конфиг и помощники для tests/security_checks.py."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="pm-security-"))
STATE = ROOT / "state"
AUTH_FILE = STATE / "auth.json"
HOSTS_ROOT = ROOT / "hosts"
NAS = ROOT / "nas"
SHARES = NAS / "shares"
REQUESTS = NAS / "requests"
DISCOVERED = ROOT / "discovered.json"

FAILED: list[str] = []
PASSED = 0


def check(name: str, condition: bool, extra: str = "") -> None:
    global PASSED
    if condition:
        PASSED += 1
        print(f"PASS  {name}")
    else:
        print(f"FAIL  {name} {extra}")
        FAILED.append(name)


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def setup_fixture() -> Path:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    SHARES.mkdir(parents=True, exist_ok=True)
    REQUESTS.mkdir(parents=True, exist_ok=True)
    (SHARES / "docs").mkdir(exist_ok=True)
    # В имени файла на Linux не может быть «/», поэтому закрывающий тег
    # записан без слэша — тест всё равно проверяет экранирование «<script>».
    (SHARES / "docs" / "<script>alert(1)<script>.txt").write_text("x", encoding="utf-8")
    outside = ROOT / "outside"
    outside.mkdir(exist_ok=True)
    (outside / "passwd").write_text("secret", encoding="utf-8")
    os.symlink(outside, SHARES / "docs" / "escape")
    write_json(HOSTS_ROOT / "pve" / "status.json", {
        "schema": 1, "host": "pve", "collected_at": now, "cpu_pct": 5,
        "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
        "guests": [], "flags": [],
    })
    write_json(NAS / "status.json", {
        "schema": 3, "host": "nas", "collected_at": now,
        "pools": [{"pool": "tank", "state": "ONLINE", "errors": "No known data errors"}],
        "disks": [{"device": "/dev/sdb", "serial": "SER123", "model": "Demo",
                   "pool": "tank", "health": "PASSED", "reallocated_sectors": 2,
                   "growth_24h": {}}],
        "snapshots": {}, "datasets": [], "samba": {},
    })
    write_json(NAS / "alerts.json", {
        "channel": "ntfy", "ntfy_server": "https://ntfy.sh",
        "ntfy_topic": "supersecrettopic1234",
        "tg_token": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh",  # nosec B105 — тестовые данные
        "tg_chat": "", "tg_chat_name": "", "warnings": True, "lang": "ru",
    })
    # install.sh writes this on the host; the web reads it through the read-only
    # /srv/local-var mount. The two entries are not in the known host list.
    write_json(DISCOVERED, {
        "version": 1, "generated_at": now, "cluster": "lab",
        "hosts": [
            {"ip": "192.168.77.11", "name": "node2", "kind": "cluster",
             "cluster": "lab", "connected": False},
            {"ip": "192.168.77.20", "name": "pve200", "kind": "standalone",
             "cluster": None, "connected": False},
        ],
    })
    os.environ["PROXMOX_MONITOR_DISCOVERED"] = str(DISCOVERED)
    cfg = ROOT / "config.json"
    write_json(cfg, {
        "app": {"state_dir": str(STATE), "auth_file": str(AUTH_FILE),
                "secure_cookie": False, "page_url": "",
                "allowed_networks": ["127.0.0.0/8", "::1/128",
                                     "10.0.0.0/8", "172.16.0.0/12",
                                     "192.168.0.0/16"]},
        "hosts": {"data_root": str(HOSTS_ROOT), "stale_seconds": 180,
                  "items": [{"key": "pve", "ip": "127.0.0.1", "title": "pve"}]},
        "nas": {"status_json": str(NAS / "status.json"),
                "smart_state": str(NAS / "smart_test.json"),
                "requests_dir": str(REQUESTS), "shares_root": str(SHARES),
                "alerts_file": str(NAS / "alerts.json"), "stale_seconds": 900},
    })
    return cfg


def get_csrf(client, path: str) -> str:
    response = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"',
                      response.get_data(as_text=True))
    check(f"CSRF-токен на {path}", response.status_code == 200 and bool(match),
          f"status={response.status_code}")
    return match.group(1) if match else ""


def login(client, username: str, password: str):
    token = get_csrf(client, "/login")
    return client.post("/login", data={"csrf_token": token, "username": username,
                                       "password": password})


def finish() -> int:
    if FAILED:
        print(f"\nПРОВАЛЕНО: {len(FAILED)} из {PASSED + len(FAILED)}")
        for name in FAILED:
            print(f"  - {name}")
        print(f"Каталог для разбора: {ROOT}")
        return 1
    print(f"\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ ({PASSED} шт.)")
    shutil.rmtree(ROOT, ignore_errors=True)
    return 0
