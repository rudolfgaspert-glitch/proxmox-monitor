#!/usr/bin/env python3
"""
Тест страницы /hosts/network (вкладка «Сеть»).

Запуск: python3 -X utf8 src/webapp/tests/test_network_tab.py
Данные — временный каталог, реальные файлы не трогаются.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from fixtures import APP, check, finish, login, get_csrf, write_json  # noqa: E402

KEYS = ["pve"]


def status(host: str, now: str, network: list | None = None, **extra) -> dict:
    s = {"schema": 1, "host": host, "collected_at": now, "cpu_pct": 5,
         "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
         "guests": [], "flags": []}
    if network is not None:
        s["network"] = network
    s.update(extra)
    return s


def row_block(html: str, port: str) -> str | None:
    """Фрагмент HTML со строкой порта: от её <tr> до закрывающего </tr>."""
    marker = f">{port}<"
    pos = html.find(marker)
    if pos < 0:
        return None
    start = html.rfind("<tr", 0, pos)
    end = html.find("</tr>", pos)
    if start < 0 or end < 0:
        return None
    return html[start:end]


def nic(name: str, up: bool = True, speed_mbps: int | None = 1000,
        rx_errors: int = 0, tx_errors: int = 0, rx_dropped: int = 0,
        tx_dropped: int = 0, carrier_changes: int = 0, mtu: int = 1500,
        ipv4: str | None = None, kind: str = "nic") -> dict:
    return {"name": name, "kind": kind, "up": up, "speed_mbps": speed_mbps,
            "rx_errors": rx_errors, "tx_errors": tx_errors,
            "rx_dropped": rx_dropped, "tx_dropped": tx_dropped,
            "carrier_changes": carrier_changes, "mtu": mtu, "ipv4": ipv4}


def main() -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    now_ts = int(datetime.fromisoformat(now).timestamp())
    WEEK = 7 * 24 * 3600
    DAY = 24 * 3600
    HOUR = 3600

    root = Path(tempfile.mkdtemp(prefix="pm-network-tab-"))
    hosts_root = root / "hosts"
    nas = fixtures.NAS
    nas.mkdir(parents=True, exist_ok=True)

    # Build config pointing to our temp dirs
    cfg = fixtures.ROOT / "config.json"
    write_json(cfg, {
        "app": {"state_dir": str(fixtures.STATE), "auth_file": str(fixtures.AUTH_FILE),
                "secure_cookie": False, "page_url": "",
                "allowed_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8",
                                     "172.16.0.0/12", "192.168.0.0/16"]},
        "hosts": {"data_root": str(hosts_root), "stale_seconds": 180,
                  "items": [{"key": k, "ip": f"10.1.0.{i + 1}", "title": k}
                            for i, k in enumerate(KEYS)]},
        "nas": {"status_json": str(nas / "status.json"), "smart_state": str(nas / "smart_test.json"),
                "requests_dir": str(nas / "requests"), "shares_root": str(nas / "shares"),
                "alerts_file": str(nas / "alerts.json"), "stale_seconds": 900},
    })
    os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg)
    sys.path.insert(0, str(APP))

    from core import auth, config
    from core.app import app

    app.config["TESTING"] = True

    # ---- Helper: write status and history ----
    def write_status(net: list):
        write_json(hosts_root / "pve" / "status.json", status("pve", now, net))

    def write_history(pts: list[dict]):
        """Write history file directly."""
        path = config.state_dir() / "history" / "pve.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, pts)

    def make_point(t: int, n_data: dict) -> dict:
        return {"t": t, "cpu": 5, "mem": 500, "g": {}, "n": n_data}

    def run_checks(name: str, expected_rows: int, expected_colors: dict[str, str],
                   expect_200: bool = True):
        """Run the route and check status + row colors using the logged-in client."""
        r = client.get("/hosts/network")
        check(f"{name}: status", r.status_code == 200 if expect_200 else r.status_code == 302,
              f"got {r.status_code}")
        if expect_200:
            html = r.get_data(as_text=True)
            # Count rows (excluding header and "нет данных")
            row_count = html.count('<tr class="row-')
            check(f"{name}: row count", row_count == expected_rows,
                  f"got {row_count}, expected {expected_rows}")
            for port_name, expected_color in expected_colors.items():
                # Ищем класс цвета именно в строке этого порта, а не где-то на странице.
                block = row_block(html, port_name)
                check(f"{name}: {port_name} color={expected_color}",
                      block is not None and f'row-{expected_color}' in block,
                      f"port {port_name} not found or wrong color in HTML")

    # ---- SETUP ----
    # Create user once
    client = app.test_client()
    token = get_csrf(client, "/setup")
    code = auth.ensure_setup_code()
    pw = "correct horse battery staple"  # nosec B105
    client.post("/setup", data={"csrf_token": token, "setup_code": code,
                                "username": "tester", "password": pw, "confirm": pw})
    login(client, "tester", pw)

    # ---- Test 1: 302 without login ----
    # Use a fresh client with NO login
    anon_client = app.test_client()
    r = anon_client.get("/hosts/network")
    check("Без входа: 302 редирект", r.status_code == 302, f"got {r.status_code}")
    # location should point to /login
    check("Без входа: редирект на /login", r.headers.get("Location", "").endswith("/login"))

    # ---- Test 2: Port down after up → RED ----
    # Current status: port down
    # History: port was up 1 day ago
    write_status([nic("eth0", up=False, speed_mbps=None)])
    write_history([
        make_point(now_ts - DAY + 100, {"eth0": [1000, 1, 0, 0]}),  # was up
        make_point(now_ts - 100, {"eth0": [1000, 1, 0, 0]}),        # was up recently
    ])
    run_checks("down_after_up", 1, {"eth0": "red"})

    # ---- Test 3: Speed dropped 10000 → 1000 → YELLOW ----
    write_status([nic("eth1", up=True, speed_mbps=1000)])
    write_history([
        make_point(now_ts - WEEK + 100, {"eth1": [10000, 1, 0, 0]}),  # max was 10000
        make_point(now_ts - 100, {"eth1": [1000, 1, 0, 0]}),          # now 1000
    ])
    run_checks("speed_drop", 1, {"eth1": "yellow"})

    # ---- Test 4: rx_errors growth in 1 hour → YELLOW ----
    write_status([nic("eth2", up=True, speed_mbps=1000, rx_errors=100)])
    write_history([
        make_point(now_ts - HOUR + 100, {"eth2": [1000, 1, 0, 0]}),   # errors=0
        make_point(now_ts - 100, {"eth2": [1000, 1, 50, 0]}),         # errors=50 (growth)
    ])
    run_checks("errors_growth", 1, {"eth2": "yellow"})

    # ---- Test 5: 4 link changes in 24h → YELLOW ----
    write_status([nic("eth3", up=True, speed_mbps=1000, carrier_changes=5)])
    write_history([
        make_point(now_ts - DAY + 100, {"eth3": [1000, 1, 0, 0]}),    # carrier=1
        make_point(now_ts - HOUR + 100, {"eth3": [1000, 3, 0, 0]}),   # carrier=3
        make_point(now_ts - 100, {"eth3": [1000, 5, 0, 0]}),          # carrier=5 (diff=4)
    ])
    run_checks("link_changes", 1, {"eth3": "yellow"})

    # ---- Test 6: Port never up → GRAY ----
    write_status([nic("eth4", up=False, speed_mbps=None)])
    write_history([
        make_point(now_ts - WEEK + 100, {"eth4": [None, None, 0, 0]}),
        make_point(now_ts - 100, {"eth4": [None, None, 0, 0]}),
    ])
    run_checks("never_up", 1, {"eth4": "gray"})

    # ---- Test 7: status.json without new fields and history without "n" → 200 ----
    # This simulates old status.json (no rx_errors, tx_errors, etc. in network)
    # and old history without "n" field
    write_json(hosts_root / "pve" / "status.json", {
        "schema": 1, "host": "pve", "collected_at": now, "cpu_pct": 5,
        "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
        "guests": [], "flags": [],
        "network": [
            {"name": "eth0", "kind": "nic", "up": True, "speed_mbps": 1000},
            {"name": "eth1", "kind": "nic", "up": False, "speed_mbps": None},
        ],
    })
    # Old history format: no "n" field
    write_history([
        {"t": now_ts - DAY, "cpu": 5, "mem": 500, "g": {}},
        {"t": now_ts - 100, "cpu": 5, "mem": 500, "g": {}},
    ])
    run_checks("old_format", 2, {"eth0": "green", "eth1": "gray"})

    # ---- Test 8: Port up and healthy → GREEN ----
    write_status([nic("eth5", up=True, speed_mbps=1000)])
    write_history([
        make_point(now_ts - DAY + 100, {"eth5": [1000, 1, 0, 0]}),
        make_point(now_ts - 100, {"eth5": [1000, 1, 0, 0]}),
    ])
    run_checks("healthy", 1, {"eth5": "green"})

    # ---- Test 9: rx_dropped growth in 1 hour → GREEN (drops are informational only) ----
    write_status([nic("eth6", up=True, speed_mbps=1000, rx_dropped=10)])
    write_history([
        make_point(now_ts - HOUR + 100, {"eth6": [1000, 1, 0, 0]}),
        make_point(now_ts - 100, {"eth6": [1000, 1, 0, 5]}),
    ])
    run_checks("drops_growth", 1, {"eth6": "green"})

    # ---- Test 9b: missing counters are not stored as 0 → no fake drops growth ----
    write_status([{"name": "eth8", "kind": "nic", "up": True, "speed_mbps": 1000,
                   "carrier_changes": 0, "mtu": 1500, "ipv4": None}])
    # Old point without counters, then a point where counters appear with large values
    write_history([
        {"t": now_ts - HOUR + 100, "cpu": 5, "mem": 500, "g": {}, "n": {"eth8": [1000, 1, None, None]}},
        {"t": now_ts - 100, "cpu": 5, "mem": 500, "g": {}, "n": {"eth8": [1000, 1, 5, 2865]}},
    ])
    write_status([nic("eth8", up=True, speed_mbps=1000, rx_dropped=2865, rx_errors=5)])
    run_checks("missing_counters", 1, {"eth8": "green"})
    html_block = row_block(client.get("/hosts/network").get_data(as_text=True), "eth8") or ""
    check("missing_counters: drops_1h == 0 (no fake growth)", "рост потерь" not in html_block,
          "drops growth shown for missing-counter history")

    # ---- Test 10: Port was up 8 days ago (outside 7d window), now down → GRAY ----
    write_status([nic("eth7", up=False, speed_mbps=None)])
    write_history([
        make_point(now_ts - WEEK - 1000, {"eth7": [1000, 1, 0, 0]}),  # > 7 days ago
        make_point(now_ts - 100, {"eth7": [None, None, 0, 0]}),
    ])
    run_checks("old_up_only", 1, {"eth7": "gray"})

    # ---- Cleanup ----
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    return finish()


if __name__ == "__main__":
    sys.exit(main())