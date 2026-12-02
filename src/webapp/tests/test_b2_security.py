#!/usr/bin/env python3
"""
Пакет B2 (аудит 01.12): ключ nas, параллельная привязка, expected_ip, вход и сессии,
редиректы, исходящие запросы, allowed_networks, вложенный JSON, имена хостов, история
сбоев копий.

Запуск: python -X utf8 src/webapp/tests/test_b2_security.py
Тест параллельной привязки (multiprocessing + fcntl) работает на Linux; на Windows пропускается.
"""
from __future__ import annotations

import io
import json
import multiprocessing
import os
import sys
import tempfile
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from fixtures import APP, check, finish, get_csrf, login, write_json  # noqa: E402


def _bind_worker(code, barrier, queue):
    from core import hostreg
    barrier.wait()
    try:
        queue.put(("ok", hostreg.bind(code)["token"]))
    except hostreg.BindError as exc:
        queue.put(("err", exc.status))


def main() -> int:
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")
    root = Path(tempfile.mkdtemp(prefix="pm-b2-"))
    hosts_root = root / "hosts"
    nas = fixtures.NAS
    nas.mkdir(parents=True, exist_ok=True)
    cfg = fixtures.ROOT / "config.json"
    base_status = {"schema": 1, "host": "pve", "collected_at": now_iso, "cpu_pct": 5,
                   "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
                   "guests": [], "flags": []}
    write_json(hosts_root / "pve" / "status.json", base_status)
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

    from core import auth, config, hostreg, heartbeat, security
    from core.app import app
    from core.auth_routes import safe_next
    from sections.hosts import backup_events, data
    from sections.nas import alerts

    app.config["TESTING"] = True
    client = app.test_client()
    pw = "correct horse battery staple"  # nosec B105
    client.post("/setup", data={"csrf_token": get_csrf(client, "/setup"),
                                "setup_code": auth.ensure_setup_code(),
                                "username": "tester", "password": pw, "confirm": pw})
    login(client, "tester", pw)

    # --- D3: ключ «nas» зарезервирован -----------------------------------------
    check("D3: make_key('NAS') не даёт 'nas'", hostreg.make_key("NAS") != "nas")
    try:
        hostreg.create_bind_code("nas", "NAS")
        refused = False
    except hostreg.BindError as exc:
        refused = exc.status in (400, 409)
    check("D3: код привязки для ключа nas отклонён", refused)

    # --- D5: expected_ip при привязке ------------------------------------------
    code, _exp = hostreg.create_bind_code("ipbox", "ipbox", "10.9.9.9")
    r = client.post("/api/bind", json={"code": code}, environ_overrides={"REMOTE_ADDR": "10.1.1.1"})
    still = any(p["key"] == "ipbox" for p in hostreg.pending_codes())
    check("D5: bind с чужого IP → 403, код остался", r.status_code == 403 and still,
          str(r.status_code))
    r = client.post("/api/bind", json={"code": code}, environ_overrides={"REMOTE_ADDR": "10.9.9.9"})
    check("D5: bind с ожидаемого IP → 200 и токен",
          r.status_code == 200 and bool(r.get_json().get("token")), str(r.status_code))

    # --- D4: два одновременных bind одного кода → ровно один токен ---------------
    if hasattr(multiprocessing, "get_context") and hostreg.fcntl is not None \
            and "fork" in multiprocessing.get_all_start_methods():
        ctx = multiprocessing.get_context("fork")
        good = True
        for i in range(8):
            code, _exp = hostreg.create_bind_code(f"race{i}", f"race{i}")
            barrier, queue = ctx.Barrier(4), ctx.Queue()
            procs = [ctx.Process(target=_bind_worker, args=(code, barrier, queue)) for _ in range(4)]
            for p in procs:
                p.start()
            results = [queue.get(timeout=30) for _ in procs]
            for p in procs:
                p.join(30)
            if [r[0] for r in results].count("ok") != 1:
                good = False
        hosts = json.loads((fixtures.STATE / "hosts.json").read_text(encoding="utf-8"))["hosts"]
        check("D4: 4 процесса, один код → ровно один токен (8 раундов)", good)
        check("D4: hosts.json цел, все 8 привязок на месте",
              all(f"race{i}" in hosts for i in range(8)))
    else:
        print("SKIP  D4: параллельная привязка требует Linux (fcntl + fork)")

    # --- D8: argon2 для неизвестного пользователя --------------------------------
    calls = []
    real = auth.PH

    class CountingPH:
        def verify(self, h, p):
            calls.append(1)
            return real.verify(h, p)

        def hash(self, p):
            return real.hash(p)

    auth.PH = CountingPH()
    try:
        res_unknown = auth.verify("nobody", "x" * 12)
        n_unknown = len(calls)
        res_known = auth.verify("tester", "wrong password!")
    finally:
        auth.PH = real
    check("D8: неизвестный пользователь → argon2 считается", n_unknown == 1 and not res_unknown)
    check("D8: известный с неверным паролем → тоже один argon2", len(calls) == 2 and not res_known)

    # --- D8: /change-password считает неудачи ------------------------------------
    ip = {"REMOTE_ADDR": "10.5.5.5"}
    for _i in range(auth.MAX_LOGIN_ATTEMPTS):
        tok = get_csrf(client, "/change-password")
        client.post("/change-password", environ_overrides=ip, data={
            "csrf_token": tok, "old_password": "wrong password!!",
            "new_password": "n" * 14, "confirm_password": "n" * 14})
    check("D8: неверные пароли в /change-password ведут к блокировке",
          auth.lockout_remaining("10.5.5.5") > 0)
    tok = get_csrf(client, "/change-password")
    client.post("/change-password", environ_overrides=ip, data={
        "csrf_token": tok, "old_password": pw, "new_password": "n" * 14,
        "confirm_password": "n" * 14})
    check("D8: при блокировке верный пароль не принимается", auth.verify("tester", pw)
          and not auth.verify("tester", "n" * 14))

    # --- D8: общий счётчик: >100 за час → пауза для всех, кроме loopback ----------
    (fixtures.STATE / "login_attempts.json").unlink(missing_ok=True)
    for i in range(auth.GLOBAL_FAIL_LIMIT):
        auth.register_failure(f"10.7.{i // 200}.{i % 200 + 1}", "x")
    check("D8: 100 неудач — ещё без общей блокировки", auth.lockout_remaining("10.8.8.8") == 0)
    auth.register_failure("10.7.9.9", "x")
    check("D8: 101-я неудача → пауза для чужого адреса", auth.lockout_remaining("10.8.8.8") > 0)
    check("D8: loopback не блокируется общим счётчиком", auth.lockout_remaining("127.0.0.1") == 0)
    (fixtures.STATE / "login_attempts.json").unlink()

    # --- D10: next ---------------------------------------------------------------
    bad = ["/\\evil.com", "//evil.com", "https://evil.com", "/\\\\evil.com", "javascript:alert(1)"]
    check("D10: safe_next отбрасывает чужие адреса", all(safe_next(b) == "/" for b in bad)
          and safe_next("/hosts/?sel=host:pve") == "/hosts/?sel=host:pve")
    for b in bad[:3]:
        for route in ("/lang/en", "/theme/dark"):
            r = client.get(route, query_string={"next": b})
            check(f"D10: {route}?next={b} → /", r.headers.get("Location") == "/", str(r.headers))

    # --- удаление снимков из веба: только pm-ГГГГММДД-ЧЧММСС -----------------------------
    from sections.hosts import snaptasks
    check("snaptasks.deletable: pm-снимок можно, ручной/vzdump/current нельзя",
          snaptasks.deletable("pm-20261201-101500")
          and not any(snaptasks.deletable(n) for n in ("before-upgrade", "vzdump", "current", "pm-1", "", None)))
    st = {"inventory": [{"type": "lxc", "id": 101}], "caps": ["snapshots"],
          "snapshots": [{"type": "lxc", "id": 101, "name": "manual1"},
                        {"type": "lxc", "id": 101, "name": "pm-20261201-101500"}]}
    real_en = snaptasks.enabled
    snaptasks.enabled = lambda s: True
    try:
        res = snaptasks.submit("pve", st, "delete", "lxc", 101, "manual1")
    finally:
        snaptasks.enabled = real_en
    check("submit: удаление ручного снимка отклонено", res == "invalid", res)

    # --- D11: исходящие запросы ---------------------------------------------------
    check("D11: loopback и link-local закрыты",
          all(security.outbound_blocked(u) for u in (
              "http://127.0.0.1:8090/x", "http://169.254.169.254/latest", "http://[::1]/x",
              "http://[fe80::1]/x", "http://0.0.0.0/x", "http://0.1.2.3/x")))
    check("D11: адрес LAN разрешён", security.outbound_blocked("http://192.168.1.50:8080/topic") is None)
    try:
        alerts._http("http://127.0.0.1:1/x", data=b"t")
        blocked = False
    except alerts.SendError as exc:
        blocked = "not allowed" in str(exc)
    check("D11: ntfy на 127.0.0.1 отклонён", blocked)
    real_open = security.open_outbound

    def fake_open(req, timeout, context=None):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, io.BytesIO(b"SECRET-BODY-123"))

    security.open_outbound = fake_open
    try:
        try:
            alerts._http("http://192.168.1.50:8080/t", data=b"t")
            msg = ""
        except alerts.SendError as exc:
            msg = str(exc)
    finally:
        security.open_outbound = real_open
    check("D11: в ошибке только код, без тела ответа", msg == "HTTP 500" and "SECRET" not in msg, msg)
    check("D11: heartbeat на link-local отклонён",
          heartbeat.ping({"heartbeat_url": "https://169.254.169.254/latest"}, True,
                         get=lambda u: 200, port="8090").startswith("error"))

    # --- D13: пустой allowed_networks -----------------------------------------------
    real_nets = config.allowed_networks
    try:
        for value in ([], ["не-сеть"]):
            config.allowed_networks = lambda v=value: v
            check(f"D13: allowed_networks={value} → только частные сети",
                  security.client_allowed("192.168.1.10") and security.client_allowed("127.0.0.1")
                  and not security.client_allowed("8.8.8.8") and not security.client_allowed("1.1.1.1"))
    finally:
        config.allowed_networks = real_nets

    # --- D17: вложенный JSON → 400 -----------------------------------------------------
    code, _exp = hostreg.create_bind_code("jsonbox", "jsonbox")
    token = hostreg.bind(code)["token"]
    deep = ("[" * 200000 + "]" * 200000).encode()
    for name, body in (("массивы", deep), ("объекты", b'{"a":' * 50000 + b"1" + b"}" * 50000)):
        r = client.post("/api/ingest", data=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        check(f"D17: вложенный JSON ({name}) → 400", r.status_code == 400, str(r.status_code))
    r = client.post("/api/bind", data=deep, content_type="application/json")
    check("D17: вложенный JSON в /api/bind → 400/413", r.status_code in (400, 413), str(r.status_code))

    # --- D15: название из реестра, самозаявленное — вторичная метка ------------------
    code, _exp = hostreg.create_bind_code("mybox", "mybox")
    hostreg.bind(code)
    write_json(hosts_root / "mybox" / "status.json", {**base_status, "host": "evil-name"})
    check("D15: имя хоста — из реестра", data._host_name("mybox", data.load_status("mybox")) == "mybox")
    # Дерево: названия в <span class="tree-name"> без заявленного имени; карточка (sel=host:mybox) — с ним
    tree_names = [seg.split("</span>")[0] for seg in client.get("/hosts/").get_data(as_text=True).split('<span class="tree-name">')[1:]]
    check("D15: в дереве название из реестра, заявленного имени нет",
          any("mybox" in n for n in tree_names) and not any("(evil-name)" in n for n in tree_names))
    html = client.get("/hosts/?sel=host:mybox").get_data(as_text=True)
    check("D15: в карточке малая метка с заявленным именем", "(evil-name)" in html)
    write_json(hosts_root / "mybox" / "status.json", {**base_status, "host": "mybox"})
    html = client.get("/hosts/?sel=host:mybox").get_data(as_text=True)
    check("D15: совпадающее имя метки не даёт", "(mybox)" not in html)

    # --- D19: сбой копии, снятие и запись в «События» ---------------------------------
    client.get("/lang/ru")  # проверки D10 выше переключили язык на английский
    failed_ts = (now - timedelta(hours=3)).isoformat(timespec="seconds")
    write_json(hosts_root / "pve" / "status.json", {
        **base_status, "backups": {"last": {}, "failed": [
            {"ts": failed_ts, "id": "101", "status": "job errors"}]}})
    page = client.get("/hosts/events").get_data(as_text=True)
    check("D19: сбой копии записан в «События»", "сбой копии ID 101" in page and "job errors" in page)
    check("D19: пока сбой не снят, записи о снятии нет", "снят: следующий запуск успешен" not in page)
    write_json(hosts_root / "pve" / "status.json", {
        **base_status, "backups": {"last": {}, "failed": []}})
    page = client.get("/hosts/events").get_data(as_text=True)
    check("D19: сбой исчез → событие «снят: следующий запуск успешен», алерта нет",
          "снят: следующий запуск успешен" in page and "сбой копии ID 101: job errors" in page
          and not [a for a in data.compute_alerts(data.load_all()) if a["flag"] == "backup-failed"])
    again = len(backup_events.load("pve"))
    backup_events.track(data.load_all())
    check("D19: повторная проверка не дублирует события", len(backup_events.load("pve")) == again)

    # --- D9: выход обесценивает старые куки ----------------------------------------------
    cookie = client.get_cookie("session")
    other = app.test_client()
    other.set_cookie("session", cookie.value)
    check("D9: вторая копия куки сейчас действует", other.get("/hosts/").status_code == 200)
    tok = get_csrf(client, "/hosts/")
    client.post("/logout", data={"csrf_token": tok})
    r = other.get("/hosts/")
    check("D9: после выхода старая кука недействительна",
          r.status_code == 302 and "/login" in r.headers.get("Location", ""), str(r.status_code))
    check("D9: срок сессии 7 суток", app.config["PERMANENT_SESSION_LIFETIME"] == 7 * 24 * 3600)

    return finish()


if __name__ == "__main__":
    raise SystemExit(main())
