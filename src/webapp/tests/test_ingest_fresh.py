#!/usr/bin/env python3
"""
Свежесть collected_at при приёме status.json (ingest_status) и отбрасывание
неизвестных верхнеуровневых ключей.

Запуск: PYTHONUTF8=1 .venv/Scripts/python.exe -X utf8 tests/test_ingest_fresh.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.ingest import freshness_problem  # noqa: E402

KEY = "freshhost"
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


def iso(delta_seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)).isoformat(timespec="seconds")


def body(collected_at: str, **extra) -> dict:
    data = {
        "schema": 1, "host": KEY, "collected_at": collected_at, "cpu_pct": 5.0,
        "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
        "guests": [], "flags": [],
    }
    data.update(extra)
    return data


def setup_app():
    root = Path(tempfile.mkdtemp(prefix="pm-fresh-"))
    hosts_root = root / "hosts"
    nas = root / "nas"
    nas.mkdir(parents=True, exist_ok=True)
    discovered = root / "discovered.json"
    discovered.write_text(json.dumps({"version": 1, "hosts": []}), encoding="utf-8")
    cfg = root / "config.json"
    cfg.write_text(json.dumps({
        "app": {"state_dir": str(root / "state"), "auth_file": str(root / "state" / "auth.json"),
                "secure_cookie": False, "page_url": "",
                "allowed_networks": ["127.0.0.0/8", "::1/128"]},
        "hosts": {"data_root": str(hosts_root), "stale_seconds": 180, "items": []},
        "nas": {"status_json": str(nas / "status.json"), "smart_state": str(nas / "smart_test.json"),
                "requests_dir": str(nas / "requests"), "shares_root": str(nas / "shares"),
                "alerts_file": str(nas / "alerts.json"), "stale_seconds": 900},
    }), encoding="utf-8")
    os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg)
    os.environ["PROXMOX_MONITOR_DISCOVERED"] = str(discovered)

    from core import hostreg
    from core.app import app

    code, _ = hostreg.create_bind_code(KEY, "fresh test")
    token = hostreg.bind(code, "127.0.0.1")["token"]
    app.config["TESTING"] = True
    return app.test_client(), token, hosts_root / KEY / "status.json"


def main() -> int:
    client, token, status_path = setup_app()
    headers = {"Authorization": f"Bearer {token}"}

    def post(data: dict):
        return client.post("/api/ingest", data=json.dumps(data, ensure_ascii=False),
                           headers=headers, content_type="application/json")

    def reset(stored: dict | None = None) -> None:
        if status_path.exists():
            status_path.unlink()
        if stored is not None:
            status_path.parent.mkdir(parents=True, exist_ok=True)
            status_path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

    def stored_file() -> dict:
        return json.loads(status_path.read_text(encoding="utf-8"))

    # --- unit-level freshness rules ----------------------------------------
    now = datetime.now(timezone.utc)
    check("freshness: future +10 min -> 400",
          (freshness_problem(iso(600), None) or (0,))[0] == 400)
    check("freshness: +2 min -> ok", freshness_problem(iso(120), None) is None)
    check("freshness: stored now+1h, new now -> ok",
          freshness_problem(iso(0), iso(3600)) is None)
    check("freshness: naive collected_at treated as UTC",
          (freshness_problem((now - timedelta(seconds=600)).replace(tzinfo=None).isoformat(),
                             iso(-120)) or (0,))[0] == 409)

    # --- endpoint: future and fresh ------------------------------------------
    reset()
    r = post(body(iso(600)))
    check("ingest: future +10 min -> 400", r.status_code == 400, f"got {r.status_code}")
    check("ingest: future +10 min not written", not status_path.exists())

    reset()
    r = post(body(iso(120)))
    check("ingest: +2 min -> 200", r.status_code == 200, f"got {r.status_code}")

    reset()
    r = post(body(iso(-30)))
    check("ingest: missing stored -> 200", r.status_code == 200, f"got {r.status_code}")

    # --- endpoint: older than stored -----------------------------------------
    reset({"schema": 1, "host": KEY, "collected_at": iso(-120)})
    kept_collected_at = stored_file()["collected_at"]
    r = post(body(iso(-600)))
    check("ingest: older than stored -> 409", r.status_code == 409, f"got {r.status_code}")
    check("ingest: 409 keeps stored file", stored_file()["collected_at"] == kept_collected_at)

    reset({"schema": 1, "host": KEY, "collected_at": iso(-120)})
    r = post(body(iso(-120)))
    check("ingest: equal to stored -> ok", r.status_code == 200, f"got {r.status_code}")

    reset({"schema": 1, "host": KEY, "collected_at": iso(3600)})
    r = post(body(iso(-30)))
    check("ingest: stored now+1h, new now -> 200", r.status_code == 200, f"got {r.status_code}")

    reset({"schema": 1, "host": KEY, "collected_at": iso(-120)})
    naive_old = (now - timedelta(seconds=600)).replace(tzinfo=None).isoformat(timespec="seconds")
    r = post(body(naive_old))
    check("ingest: naive collected_at older than stored (UTC) -> 409",
          r.status_code == 409, f"got {r.status_code}")

    # --- unknown keys dropped -------------------------------------------------
    reset()
    r = post(body(iso(-30), zzz={"x": 1}))
    saved = stored_file() if status_path.exists() else {}
    check("ingest: unknown key zzz -> 200", r.status_code == 200, f"got {r.status_code}")
    check("ingest: zzz absent from written file", "zzz" not in saved)
    check("ingest: known keys kept", saved.get("host") == KEY and saved.get("cpu_pct") == 5.0
          and "mem" in saved and "guests" in saved)

    # --- caps=snapshots: snaptasks gets the original data ---------------------
    from sections.hosts import snaptasks  # noqa: E402

    received: list[dict] = []
    original = snaptasks.take_for_agent

    def fake_take(key: str, status: dict) -> list[dict]:
        received.append(status)
        return [{"task": "t1", "action": "create", "type": "lxc", "vmid": 100, "name": "snap1"}]

    snaptasks.take_for_agent = fake_take
    try:
        reset()
        r = post(body(iso(-30), caps=["snapshots"], zzz=1))
    finally:
        snaptasks.take_for_agent = original
    check("caps=snapshots: 200 with tasks", r.status_code == 200 and bool(r.get_json().get("tasks")),
          f"got {r.status_code}")
    check("caps=snapshots: snaptasks gets original data with caps and zzz",
          len(received) == 1 and received[0].get("caps") == ["snapshots"] and received[0].get("zzz") == 1)

    if FAILED:
        print(f"\nПРОВАЛЕНО: {len(FAILED)} из {PASSED + len(FAILED)}")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    print(f"\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ ({PASSED} шт.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
