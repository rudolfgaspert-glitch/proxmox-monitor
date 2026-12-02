#!/usr/bin/env python3
"""
Лимиты /api/bind и /api/ingest (core/ratelimit.py) и заголовки безопасности
(Cache-Control, HSTS в security.apply_headers).

Запуск: PYTHONUTF8=1 .venv/Scripts/python.exe -X utf8 tests/test_ratelimit.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ratelimit  # noqa: E402

KEY = "ratelimit-host"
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


def body(collected_at: str) -> dict:
    return {
        "schema": 1, "host": KEY, "collected_at": collected_at, "cpu_pct": 5.0,
        "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
        "guests": [], "flags": [],
    }


def setup_app():
    root = Path(tempfile.mkdtemp(prefix="pm-ratelimit-"))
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

    from core import audit, hostreg, tls
    from core.app import app

    code, _ = hostreg.create_bind_code(KEY, "ratelimit test")
    token = hostreg.bind(code, "127.0.0.1")["token"]
    app.config["TESTING"] = True
    return app, app.test_client(), token, audit, tls


def audit_count(audit) -> int:
    path = audit.log_path()
    if not path.exists():
        return 0
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("event") == "ingest_bad_token":
            count += 1
    return count


def main() -> int:
    app, client, token, audit, tls = setup_app()
    valid = {"Authorization": f"Bearer {token}"}
    bad = {"Authorization": "Bearer not-a-real-token"}

    def post_bind(code: str):
        return client.post("/api/bind", data=json.dumps({"code": code}),
                           content_type="application/json")

    def post_ingest(data: dict, headers: dict):
        return client.post("/api/ingest", data=json.dumps(data, ensure_ascii=False),
                           headers=headers, content_type="application/json")

    # --- bind: 10 per IP per 600 s -----------------------------------------
    ratelimit.reset()
    codes = [post_bind("000000").status_code for _ in range(10)]
    check("bind: first 10 from one IP not rate-limited", all(c != 429 for c in codes), f"got {codes}")
    r = post_bind("000000")
    check("bind: 11th from one IP -> 429", r.status_code == 429, f"got {r.status_code}")

    # --- ingest: failed auth 20 per IP, then blocked even with a valid token -
    ratelimit.reset()
    before = audit_count(audit)
    statuses = [post_ingest(body(iso(-1000)), bad).status_code for _ in range(20)]
    check("ingest: 20 bad tokens -> 401", all(c == 401 for c in statuses), f"got {statuses}")
    r = post_ingest(body(iso(-1000)), bad)
    check("ingest: 21st bad token -> 429", r.status_code == 429, f"got {r.status_code}")
    r = post_ingest(body(iso(-1000)), valid)
    check("ingest: valid token refused while IP blocked -> 429", r.status_code == 429,
          f"got {r.status_code}")
    check("ingest: exactly one audit entry for the crossing",
          audit_count(audit) - before == 1, f"got {audit_count(audit) - before}")

    # --- ingest: accepted 30 per host per 60 s ------------------------------
    ratelimit.reset()
    base = -1000
    statuses = [post_ingest(body(iso(base + i)), valid).status_code for i in range(30)]
    check("ingest: 30 valid ingests within a minute -> 200", all(c == 200 for c in statuses),
          f"got {statuses}")
    r = post_ingest(body(iso(base + 30)), valid)
    check("ingest: 31st valid ingest within a minute -> 429", r.status_code == 429,
          f"got {r.status_code}")

    # --- reset clears counters ----------------------------------------------
    ratelimit.reset()
    r = post_ingest(body(iso(base + 31)), valid)
    check("reset: counters cleared, ingest accepted again", r.status_code == 200,
          f"got {r.status_code}")

    # --- headers -------------------------------------------------------------
    ratelimit.reset()
    r = client.get("/login")
    check("headers: HTML page has Cache-Control no-store",
          r.headers.get("Cache-Control") == "no-store", f"got {r.headers.get('Cache-Control')}")

    ratelimit.reset()
    r = post_ingest(body(iso(-1000)), bad)
    check("headers: /api/ingest response has Cache-Control no-store",
          r.headers.get("Cache-Control") == "no-store", f"got {r.headers.get('Cache-Control')}")

    ratelimit.reset()
    r = client.get("/health/no-such-page-for-test")
    check("headers: 404 page has Cache-Control no-store",
          r.status_code == 404 and r.headers.get("Cache-Control") == "no-store",
          f"got {r.status_code} {r.headers.get('Cache-Control')}")

    static_dir = Path(app.static_folder)
    css = next(static_dir.rglob("*.css"), None)
    if css is None:
        check("headers: static file present", False, "no .css under static")
    else:
        rel = css.relative_to(static_dir).as_posix()
        r = client.get(f"/static/{rel}")
        check("headers: /static file has no Cache-Control no-store",
              r.status_code == 200 and r.headers.get("Cache-Control") != "no-store",
              f"got {r.status_code} {r.headers.get('Cache-Control')}")

    check("headers: HSTS absent when TLS off", "Strict-Transport-Security" not in client.get("/login").headers)
    original = tls.enabled
    tls.enabled = lambda: True
    try:
        r = client.get("/login")
        check("headers: HSTS present when TLS on",
              r.headers.get("Strict-Transport-Security") == "max-age=31536000",
              f"got {r.headers.get('Strict-Transport-Security')}")
    finally:
        tls.enabled = original
    ratelimit.reset()

    if FAILED:
        print(f"\nПРОВАЛЕНО: {len(FAILED)} из {PASSED + len(FAILED)}")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    print(f"\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ ({PASSED} шт.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
