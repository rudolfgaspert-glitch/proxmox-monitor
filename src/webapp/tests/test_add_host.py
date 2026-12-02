#!/usr/bin/env python3
"""
«Добавить хост» с IP: проверка адреса, ожидающий узел в дереве, просроченные коды,
предупреждение о несовпадении IP.

Запуск: python -X utf8 src/webapp/tests/test_add_host.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from fixtures import APP, check, finish, get_csrf, login, write_json  # noqa: E402


def main() -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    root = Path(tempfile.mkdtemp(prefix="pm-addhost-"))
    hosts_root = root / "hosts"
    nas = fixtures.NAS
    nas.mkdir(parents=True, exist_ok=True)
    write_json(fixtures.DISCOVERED, {"version": 1, "hosts": [
        {"ip": "192.168.77.20", "name": "pve200", "kind": "standalone", "connected": False}]})
    os.environ["PROXMOX_MONITOR_DISCOVERED"] = str(fixtures.DISCOVERED)
    cfg = fixtures.ROOT / "config.json"
    write_json(hosts_root / "pve" / "status.json", {
        "schema": 1, "host": "pve", "collected_at": now, "cpu_pct": 5, "load": [0.1, 0.2, 0.3],
        "mem": {"total_mb": 1000, "used_mb": 500}, "guests": [], "flags": []})
    write_json(cfg, {
        "app": {"state_dir": str(fixtures.STATE), "auth_file": str(fixtures.AUTH_FILE),
                "secure_cookie": False, "page_url": "",
                "allowed_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8",
                                     "172.16.0.0/12", "192.168.0.0/16"]},
        "hosts": {"data_root": str(hosts_root), "stale_seconds": 180,
                  "items": [{"key": "pve", "ip": "127.0.0.1", "title": "pve"}]},
        "nas": {"status_json": str(nas / "status.json"), "smart_state": str(nas / "smart_test.json"),
                "requests_dir": str(nas / "requests"), "shares_root": str(nas / "shares"),
                "alerts_file": str(nas / "alerts.json"), "stale_seconds": 900},
    })
    os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg)
    sys.path.insert(0, str(APP))

    from core import auth, hostreg
    from core.app import app
    from sections.hosts import add_routes

    app.config["TESTING"] = True
    client = app.test_client()
    token = get_csrf(client, "/setup")
    pw = "correct horse battery staple"  # nosec B105
    client.post("/setup", data={"csrf_token": token, "setup_code": auth.ensure_setup_code(),
                                "username": "tester", "password": pw, "confirm": pw})
    login(client, "tester", pw)

    def post_add(title: str, ip: str):
        t = get_csrf(client, "/hosts/add")
        return client.post("/hosts/add", data={"csrf_token": t, "title": title, "ip": ip})

    # --- верный частный IP ---------------------------------------------------
    r = post_add("newbox", "192.168.5.20")
    html = r.get_data(as_text=True)
    pend = hostreg.pending_codes()
    check("верный IP → запись с expected_ip",
          r.status_code == 200 and len(pend) == 1 and pend[0]["expected_ip"] == "192.168.5.20")
    check("pending_codes не содержит секретов",
          not ({"code", "token_hash", "hash"} & set(pend[0])) and "codes" not in json.dumps(pend))
    check("карточка: ссылка :8006 с rel и target",
          'href="https://192.168.5.20:8006"' in html and 'rel="noopener noreferrer"' in html
          and 'target="_blank"' in html)
    check("карточка: команда установщика и нет ssh root@",
          "install.sh agent --web" in html and "ssh root@" not in html)
    key = pend[0]["key"]
    tree_html = client.get("/hosts/").get_data(as_text=True)
    check("в дереве серый узел pending", f'data-sel="pending:{key}"' in tree_html
          and "ожидает подключения" in tree_html)
    r = client.get(f"/hosts/?sel=pending:{key}")
    check("GET ?sel=pending:<key> → 200", r.status_code == 200
          and "192.168.5.20" in r.get_data(as_text=True))

    # --- плохие адреса -------------------------------------------------------
    before = hostreg.pending_codes()
    for bad in ("8.8.8.8", "999.1.1.1", "1.2.3", "10.0.0.1;id", "10.0.0.1'", "10.0.0.1 x",
                "172.32.0.1", "127.0.0.1", "<script>"):
        r = post_add("bad" + str(abs(hash(bad)) % 1000), bad)
        h = r.get_data(as_text=True)
        check(f"отклонён: {bad!r}", hostreg.pending_codes() == before and "Неверный IP" in h
              and "install.sh agent" not in h and "<script>" not in h)
    check("parse_private_ip: границы",
          add_routes.parse_private_ip("172.16.0.1") == "172.16.0.1"
          and add_routes.parse_private_ip("10.255.255.255") == "10.255.255.255"
          and add_routes.parse_private_ip("172.15.0.1") is None)

    # --- пустое название + IP из discovered.json -----------------------------
    r = post_add("", "192.168.77.20")
    titles = [p["title"] for p in hostreg.pending_codes()]
    check("пустое название + IP из discovered → suggest_title",
          add_routes.suggest_title("pve200", "192.168.77.20") in titles, str(titles))
    n = len(hostreg.pending_codes())
    post_add("", "192.168.5.99")
    check("пустое название, IP неизвестен → ошибка", len(hostreg.pending_codes()) == n)

    # --- просроченный код ----------------------------------------------------
    cp = fixtures.STATE / "bind_codes.json"
    data = json.loads(cp.read_text(encoding="utf-8"))
    for rec in data["codes"].values():
        if rec["host_key"] == key:
            rec["expires_at"] = int(time.time()) - 60
    cp.write_text(json.dumps(data), encoding="utf-8")
    tree_html = client.get("/hosts/").get_data(as_text=True)
    check("просроченный код не в дереве", f'data-sel="pending:{key}"' not in tree_html)
    check("pending:<key> просроченного → не падает",
          client.get(f"/hosts/?sel=pending:{key}").status_code == 200)
    page = client.get("/hosts/add").get_data(as_text=True)
    check("на странице добавления просроченный помечен", "просрочен" in page and "newbox" in page)
    for rec in data["codes"].values():
        if rec["host_key"] == key:
            rec["expires_at"] = int(time.time()) - 25 * 3600
    cp.write_text(json.dumps(data), encoding="utf-8")
    check("старше 24 ч не показывается", all(p["key"] != key for p in hostreg.pending_codes()))

    # --- привязка и несовпадение IP -------------------------------------------
    code, _exp = hostreg.create_bind_code("boundbox", "boundbox", "10.9.9.9")
    res = hostreg.bind(code)
    rec = hostreg.list_hosts()["boundbox"]
    check("bind копирует expected_ip", rec.get("expected_ip") == "10.9.9.9" and "token" in res)
    write_json(hosts_root / "boundbox" / "status.json", {
        "schema": 1, "host": "boundbox", "collected_at": now, "cpu_pct": 5, "load": [0, 0, 0],
        "mem": {"total_mb": 1000, "used_mb": 500}, "guests": [], "flags": []})
    hostreg.update_seen("boundbox", "10.9.9.9")
    h = client.get("/hosts/?sel=host:boundbox").get_data(as_text=True)
    check("IP совпал → предупреждения нет", "ожидался" not in h)
    hostreg.update_seen("boundbox", "10.1.1.1")
    h = client.get("/hosts/?sel=host:boundbox").get_data(as_text=True)
    check("IP не совпал → предупреждение на карточке",
          "ожидался" in h and "10.1.1.1" in h and "10.9.9.9" in h)

    # --- меню ----------------------------------------------------------------
    check("пункт «Добавить хост» в меню", 'href="/hosts/add" class="menu-item"' in
          client.get("/hosts/").get_data(as_text=True))

    # --- статическая проверка add_routes.py ------------------------------------
    src = (APP / "sections" / "hosts" / "add_routes.py").read_text(encoding="utf-8")
    check("add_routes.py не импортирует socket/subprocess/requests/urllib",
          not re.search(r"^\s*(import|from)\s+(socket|subprocess|requests|urllib)\b", src, re.M))
    check("в шаблонах add/overview нет |safe",
          "|safe" not in (APP / "templates/hosts/add.html").read_text(encoding="utf-8")
          and "|safe" not in (APP / "templates/hosts/overview.html").read_text(encoding="utf-8"))

    rc = finish()
    shutil.rmtree(root, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
