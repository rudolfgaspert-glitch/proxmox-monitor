#!/usr/bin/env python3
"""
Проверки безопасности из SECURITY.md, раздел 5.

Запуск: python3 tests/security_checks.py

Скрипт поднимает приложение на временном конфиге (отдельные state/auth/данные),
проходит первый вход с одноразовым кодом, проверяет CSRF, заголовки, «Папки»
(обход пути и симлинк), XSS в имени файла, /api/ingest с разными токенами и
JSON, одноразовость кода привязки, SMART-запрос и завершение сессий.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import (  # noqa: E402
    APP, AUTH_FILE, HOSTS_ROOT, NAS, REQUESTS, SHARES, STATE,
    check, finish, get_csrf, login, setup_fixture, write_json,
)


def main() -> int:
    cfg_path = setup_fixture()
    os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg_path)
    sys.path.insert(0, str(APP))

    from core import auth, config, hostreg
    from core.app import app
    from sections.nas import data as nas_data
    from sections.nas import alerts as nas_alerts
    from core import audit

    # Уведомления о безопасности уходят в фоне: подменяем отправку и собираем тексты.
    sent: list[str] = []
    nas_alerts.send = lambda cfg, title, text, urgent=False, http=None: sent.append(
        f"{cfg.get('channel')}|{text}")

    def wait_sent(fragment: str) -> bool:
        import time as _t
        for _i in range(40):
            if any(fragment in s for s in sent):
                return True
            _t.sleep(0.05)
        return False

    app.config["TESTING"] = True
    client = app.test_client()
    api = app.test_client()

    # --- доступ только из частных сетей и заголовки ------------------------
    response = client.get("/login", environ_base={"REMOTE_ADDR": "8.8.8.8"})
    check("чужой адрес (8.8.8.8) → 403", response.status_code == 403)
    response = client.get("/setup")
    check("локальный адрес → экран настройки", response.status_code == 200)
    html = response.get_data(as_text=True)
    check("подсказка где искать код настройки",
          'grep "SETUP CODE" /var/log/proxmox-monitor/install.log' in html)
    check("подсказка как выдать новый код",
          "install.sh reset-setup-code" in html
          and "/var/lib/proxmox-monitor/setup_code" in html)
    headers = response.headers
    check("CSP без inline и внешних источников",
          "script-src 'self'" in headers.get("Content-Security-Policy", "")
          and "frame-ancestors 'none'" in headers.get("Content-Security-Policy", ""))
    check("X-Frame-Options: DENY", headers.get("X-Frame-Options") == "DENY")
    check("X-Content-Type-Options: nosniff",
          headers.get("X-Content-Type-Options") == "nosniff")
    check("Referrer-Policy: no-referrer",
          headers.get("Referrer-Policy") == "no-referrer")

    # --- первый вход: без кода / короткий пароль / валидный ----------------
    response = client.post("/setup", data={"username": "tester", "password": "x" * 12})
    check("POST без CSRF → 400", response.status_code == 400)

    token = get_csrf(client, "/setup")
    code = auth.ensure_setup_code()
    check("код настройки хранится в файле 600",
          stat.S_IMODE((STATE / "setup_code").stat().st_mode) == 0o600)
    password = "correct horse battery staple"  # nosec B105 — тестовый пароль
    response = client.post("/setup", data={
        "csrf_token": token, "username": "tester", "password": password,
        "confirm": password})
    check("первый вход без кода настройки → 403", response.status_code == 403)
    check("учётная запись не создана", not auth.has_credentials())

    response = client.post("/setup", data={
        "csrf_token": token, "setup_code": code, "username": "tester",
        "password": "short", "confirm": "short"})  # nosec B105 — проверка длины
    check("пароль короче 12 символов → 403", response.status_code == 403)
    check("код настройки не израсходован", auth.setup_code_valid(code))

    response = client.post("/setup", data={
        "csrf_token": token, "setup_code": code, "username": "tester",
        "password": password, "confirm": password})
    check("верный код и пароль → /login", response.status_code == 302
          and response.headers.get("Location", "").endswith("/login"))
    check("учётная запись создана", auth.has_credentials())
    check("код настройки одноразовый",
          not (STATE / "setup_code").exists()
          and client.get("/setup").status_code == 302)

    # --- пауза после 3 неверных попыток и лог с IP -------------------------
    fail_client = app.test_client()
    last = None
    for _ in range(auth.MAX_LOGIN_ATTEMPTS):
        token = get_csrf(fail_client, "/login")
        last = fail_client.post("/login", data={
            "csrf_token": token, "username": "tester", "password": "wrong-password"})  # nosec B105
    check("3 неверные попытки → пауза",
          auth.lockout_remaining("127.0.0.1") > 0
          and "заблокирован" in last.get_data(as_text=True))
    log_path = STATE / "login_failures.log"
    check("лог неудачных входов с IP",
          log_path.exists() and "127.0.0.1" in log_path.read_text(encoding="utf-8")
          and stat.S_IMODE(log_path.stat().st_mode) == 0o600)
    token = get_csrf(fail_client, "/login")
    response = fail_client.post("/login", data={
        "csrf_token": token, "username": "tester", "password": password})
    check("верный пароль во время паузы отклонён",
          response.status_code == 200 and "Подождите" in response.get_data(as_text=True))
    auth.clear_failures("127.0.0.1")

    # --- вход и страницы ---------------------------------------------------
    response = login(client, "tester", password)
    check("вход с верным паролем → редирект",
          response.status_code == 302 and response.headers.get("Location", "").endswith("/"))
    cookies = "; ".join(response.headers.getlist("Set-Cookie"))
    check("cookie HttpOnly и SameSite=Strict",
          "HttpOnly" in cookies and "SameSite=Strict" in cookies)

    response = client.get("/hosts/")
    html = response.get_data(as_text=True)
    check("/hosts/ → 200", response.status_code == 200)
    check("переключатель разделов с точками",
          "section-switch" in html and "Хосты" in html and "NAS" in html
          and 'class="dot' in html)
    from core import config as _cfg
    _orig_nas = _cfg.nas_enabled
    _cfg.nas_enabled = lambda: False
    try:
        html = client.get("/hosts/").get_data(as_text=True)
        check("NAS не настроен: кнопка серая, без ссылки",
              'section-btn disabled' in html and 'href="/nas/"' not in html)
        check("NAS не настроен: /nas/ → 404", client.get("/nas/").status_code == 404)
        check("NAS не настроен: в меню ссылка «Подключить внешний NAS»", 'href="/nas/external"' in html)
        check("NAS не настроен: /nas/external открыт (иначе первый NAS не добавить)",
              client.get("/nas/external").status_code == 200)
        check("NAS не настроен: остальные страницы NAS → 404",
              client.get("/nas/disks").status_code == 404)
    finally:
        _cfg.nas_enabled = _orig_nas
    response = client.get("/nas/")
    check("/nas/ → 200", response.status_code == 200)
    disks_html = client.get("/nas/disks").get_data(as_text=True)
    check("на странице дисков нет inline onsubmit", "onsubmit=" not in disks_html)
    response = client.get("/disks")
    check("/disks → 302 /nas/disks",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/nas/disks"))
    response = client.get("/hosts")
    check("/hosts → 302 /hosts/hosts",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/hosts/hosts"))
    response = client.get("/alerts")
    check("/alerts → 302 /hosts/alerts",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/hosts/alerts"))
    response = client.get("/")
    check("/ открывает последний раздел (cookie)",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/nas/"))
    response = client.post("/change-password", data={
        "old_password": password, "new_password": "x" * 12, "confirm_password": "x" * 12})
    check("POST смены пароля без CSRF → 400", response.status_code == 400)

    # --- «Добавить хост» → код привязки → токен → /api/ingest --------------
    token = get_csrf(client, "/hosts/add")
    response = client.post("/hosts/add", data={"csrf_token": token, "title": "Test Host"},
                           follow_redirects=True)
    html = response.get_data(as_text=True)
    match = re.search(r'font-size:1\.25rem"><b>([^<]+)</b>', html)
    check("страница «Добавить хост» выдала код", bool(match))
    bind_code = match.group(1) if match else ""
    response = api.post("/api/bind", json={"code": bind_code})
    record = response.get_json() or {}
    check("/api/bind: код → токен",
          response.status_code == 200 and record.get("ok") is True
          and bool(record.get("token")) and bool(record.get("host_key")))
    host_key = record.get("host_key", "")
    host_token = record.get("token", "")
    check("повтор кода привязки → отказ",
          api.post("/api/bind", json={"code": bind_code}).status_code == 403)
    registry_text = (STATE / "hosts.json").read_text(encoding="utf-8")
    check("веб хранит только хеш токена", host_token and host_token not in registry_text)
    check("привязанный хост появился в списке",
          "Test Host" in client.get("/hosts/hosts").get_data(as_text=True))

    # --- «Добавить хост»: найденные в сети, но не подключённые -------------
    add_html = client.get("/hosts/add").get_data(as_text=True)
    check("страница «Добавить хост» показывает найденных в сети",
          "Найдены в сети, не подключены" in add_html)
    check("в найденных есть отдельный хост",
          "192.168.77.20" in add_html and "pve200" in add_html)
    check("в найденных есть узел кластера",
          "192.168.77.11" in add_html and "node2" in add_html
          and "кластер lab" in add_html)
    check("для найденного хоста есть кнопка «Выдать код» (имя + последний октет)",
          'name="title" value="pve200-20"' in add_html)

    # --- монитор сам просит привязать найденный хост -----------------------
    list_html = client.get("/hosts/hosts").get_data(as_text=True)
    check("список хостов: плашка «найдены новые хосты»",
          "В сети найдены новые хосты Proxmox" in list_html and "192.168.77.20" in list_html)
    check("плашка: кнопка «Привязать» сразу выдаёт код для pve200-20",
          'action="/hosts/add"' in list_html and 'name="title" value="pve200-20"' in list_html)
    from sections.hosts import notify as host_notify
    lines, disc_state = host_notify.discovered_events({}, {})
    check("уведомление о новом хосте: по строке на каждый найденный",
          len(lines) == 2 and any("192.168.77.20" in ln and "pve200" in ln for ln in lines))
    lines2, _st = host_notify.discovered_events(disc_state, {})
    check("уведомление о новом хосте не повторяется", lines2 == [])
    check("уведомление о новом хосте отключается флажком",
          host_notify.discovered_events({}, {"host_discovered": False})[0] == [])
    response = client.post("/hosts/discovered/hide", data={"ip": "192.168.77.20"})
    check("скрыть найденный хост без CSRF → 400", response.status_code == 400)
    token = get_csrf(client, "/hosts/hosts")
    client.post("/hosts/discovered/hide", data={"csrf_token": token, "ip": "../../etc"})
    check("скрыть: мусор вместо IP не сохраняется",
          not (STATE / "discovered_ignored.json").exists())
    token = get_csrf(client, "/hosts/hosts")
    response = client.post("/hosts/discovered/hide", data={"csrf_token": token, "ip": "192.168.77.20"})
    check("скрыть найденный хост → назад к списку", response.status_code == 302)
    check("после скрытия показано сообщение",
          "скрыт из найденных" in client.get("/hosts/hosts").get_data(as_text=True))
    list_html = client.get("/hosts/hosts").get_data(as_text=True)  # уже без сообщения
    check("скрытый хост пропал из плашки, второй остался",
          "192.168.77.20" not in list_html and "192.168.77.11" in list_html
          and "В сети найден новый хост Proxmox" in list_html)
    check("скрытый хост пропал и со страницы «Добавить»",
          "192.168.77.20" not in client.get("/hosts/add").get_data(as_text=True))
    check("файл скрытых хостов 600",
          stat.S_IMODE((STATE / "discovered_ignored.json").stat().st_mode) == 0o600)
    check("подсказка «Добавить» подставляет название из ссылки",
          'value="pve-199"' in client.get("/hosts/add?title=pve-199").get_data(as_text=True))

    payload = {"schema": 1, "host": "test-host",
               "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "cpu_pct": 1.0, "guests": [], "flags": []}
    check("/api/ingest без токена → 401",
          api.post("/api/ingest", json=payload).status_code == 401)
    check("/api/ingest с чужим токеном → 401",
          api.post("/api/ingest", json=payload,
                   headers={"Authorization": "Bearer wrong-token"}).status_code == 401)
    auth_header = {"Authorization": f"Bearer {host_token}"}
    check("/api/ingest с кривым JSON → 400",
          api.post("/api/ingest", data=b"{", headers=auth_header,
                   content_type="application/json").status_code == 400)
    check("/api/ingest с JSON не по схеме → 400",
          api.post("/api/ingest", json={"schema": 2}, headers=auth_header).status_code == 400)
    response = api.post("/api/ingest", json=payload, headers=auth_header)
    stored = HOSTS_ROOT / host_key / "status.json"
    check("/api/ingest с верным токеном → ok и файл записан",
          response.status_code == 200 and response.get_json() == {"ok": True}
          and stored.exists()
          and json.loads(stored.read_text(encoding="utf-8")).get("host") == "test-host")
    check("/api/ingest больше 1 МБ → 413",
          api.post("/api/ingest", data=b"x" * 1_000_001, headers=auth_header,
                   content_type="application/json").status_code == 413)
    check("/api/ingest с чужого адреса → 403",
          api.post("/api/ingest", json=payload, headers=auth_header,
                   environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403)

    # --- Сигнал «монитор жив»: только https, без данных, только если веб жив ---
    from core import heartbeat
    check("сигнал: http:// и параметры запрещены",
          not heartbeat.valid_url("http://hc-ping.com/abc")
          and not heartbeat.valid_url("https://hc-ping.com/abc?x=1")
          and heartbeat.valid_url("https://hc-ping.com/0f3c2a1e-1111-2222-3333-444455556666"))
    calls = []
    def fake_get(url, ok_health=True):
        calls.append(url)
        if url.startswith("http://127.0.0.1"):
            if not ok_health:
                raise OSError("down")
            return 200
        return 200
    hb_cfg = {"heartbeat_url": "https://hc-ping.com/0f3c2a1e-1111-2222-3333-444455556666"}
    check("сигнал уходит, когда веб жив и данные свежие",
          heartbeat.ping(hb_cfg, True, get=fake_get, port="8090") == "sent" and calls[-1] == hb_cfg["heartbeat_url"])
    calls.clear()
    check("сигнал не уходит, если веб не отвечает",
          heartbeat.ping(hb_cfg, True, get=lambda u: fake_get(u, False), port="8090") == "web_down"
          and hb_cfg["heartbeat_url"] not in calls)
    check("сигнал не уходит без свежих данных",
          heartbeat.ping(hb_cfg, False, get=fake_get, port="8090") == "no_data")

    # --- Снимки: задания только хостам с caps=snapshots, только данные -------
    from sections.hosts import snaptasks
    bad = {**payload, "snapshots": [{"type": "lxc", "id": 101, "guest": "x",
                                     "name": "a; rm -rf /", "ts": None, "by_monitor": False}]}
    check("/api/ingest: имя снимка с ; → 400",
          api.post("/api/ingest", json=bad, headers=auth_header).status_code == 400)
    snap_payload = {**payload, "inventory": [{"type": "lxc", "id": 101, "name": "web", "status": "running"}],
                    "snapshots": [{"type": "lxc", "id": 101, "guest": "web", "name": "manual",
                                   "ts": None, "by_monitor": False},
                                  {"type": "lxc", "id": 101, "guest": "web", "name": "pm-20261128-120000",
                                   "ts": None, "by_monitor": True}]}
    check("снимок без caps хоста → отказ",
          snaptasks.submit(host_key, snap_payload, "create", "lxc", 101) == "disabled")
    snap_payload["caps"] = ["snapshots"]
    check("снимок неизвестного гостя → отказ",
          snaptasks.submit(host_key, snap_payload, "create", "lxc", 999) == "unknown_guest")
    blocked_payload = {**snap_payload, "inventory": [{"type": "lxc", "id": 101, "name": "web", "status": "running",
                                                      "snap": False, "snap_why": "bind"}]}
    check("снимок гостя с папками хоста → отказ до отправки",
          snaptasks.submit(host_key, blocked_payload, "create", "lxc", 101) == "not_supported_bind")
    check("удаление vzdump → отказ",
          snaptasks.submit(host_key, snap_payload, "delete", "lxc", 101, "vzdump") == "protected_snapshot")
    check("удаление снимка, которого нет у гостя → отказ",
          snaptasks.submit(host_key, snap_payload, "delete", "lxc", 101, "pm-20260101-000000") == "no_such_snapshot")
    check("удаление не-pm снимка → отказ (D1)",
          snaptasks.submit(host_key, snap_payload, "delete", "lxc", 101, "other") == "invalid")
    check("удаление с именем-ключом команды → отказ",
          snaptasks.submit(host_key, snap_payload, "delete", "lxc", 101, "-force") == "invalid")
    check("задание создать снимок принято",
          snaptasks.submit(host_key, snap_payload, "create", "lxc", 101) == "")
    reply = api.post("/api/ingest", json=snap_payload, headers=auth_header).get_json() or {}
    tasks = reply.get("tasks") or []
    check("агент получает задание: только task/action/type/vmid",
          len(tasks) == 1 and set(tasks[0]) == {"task", "action", "type", "vmid"}
          and tasks[0]["action"] == "create" and tasks[0]["vmid"] == 101)
    reply = api.post("/api/ingest", json=snap_payload, headers=auth_header).get_json() or {}
    check("задание отдаётся один раз", "tasks" not in reply)
    tok = get_csrf(client, "/hosts/")
    response = client.post("/hosts/snapshot", data={
        "csrf_token": tok, "host": host_key, "sel": f"host:{host_key}", "tab": "snapshots",
        "action": "delete", "type": "lxc", "vmid": "101", "name": "pm-20261128-120000",
        "confirm_name": "pm-2026"}, follow_redirects=True)
    check("удаление без точного имени в поле подтверждения → отказ",
          "Снимок не удалён" in response.get_data(as_text=True)
          and snaptasks.pending_count(host_key) == 0)
    response = client.post("/hosts/snapshot", data={
        "csrf_token": tok, "host": host_key, "sel": f"host:{host_key}", "tab": "snapshots",
        "action": "delete", "type": "lxc", "vmid": "101", "name": "manual",
        "confirm_name": "manual"}, follow_redirects=True)
    reply = api.post("/api/ingest", json=snap_payload, headers=auth_header).get_json() or {}
    tasks = reply.get("tasks") or []
    check("ручной снимок с точным именем → задания нет (из веба удаляются только pm-)", not tasks)
    snaptasks.submit(host_key, snap_payload, "create", "lxc", 101)
    reply = api.post("/api/ingest", json=payload, headers=auth_header).get_json() or {}
    check("хост без caps заданий не получает", "tasks" not in reply)

    # --- «Папки»: обход пути, симлинк наружу, XSS в имени файла ------------
    response = client.get("/nas/folders?s=docs")
    html = response.get_data(as_text=True)
    check("«Папки» открываются", response.status_code == 200)
    check("имя файла <script> экранировано",
          "&lt;script&gt;alert(1)&lt;script&gt;.txt" in html
          and "<script>alert(1)<script>.txt" not in html)
    check("обход пути ../../etc/passwd → 403",
          client.get("/nas/folders?s=docs&p=../../../../etc/passwd").status_code == 403)
    check("выход из шары через .. → 403",
          client.get("/nas/folders?s=docs&p=..").status_code == 403)
    check("симлинк наружу → 403",
          client.get("/nas/folders?s=docs&p=escape/passwd").status_code == 403)

    # --- SMART-запрос: только серийник и тип, 6 часов на диск ---------------
    token = get_csrf(client, "/nas/disks")
    response = client.post("/nas/smart-test", data={
        "csrf_token": token, "disk": "SER123", "test": "short"})
    request_file = nas_data.smart_request_file("SER123")
    check("SMART-запрос записан",
          response.status_code == 302 and request_file is not None
          and request_file.exists())
    request_data = json.loads(request_file.read_text(encoding="utf-8")) if request_file.exists() else {}
    check("файл запроса — только disk и test",
          set(request_data) == {"disk", "test"}
          and request_data == {"disk": "SER123", "test": "short"})
    check("файл запроса 600, серийник не в имени файла",
          stat.S_IMODE(request_file.stat().st_mode) == 0o600
          and "SER123" not in request_file.name)
    before = set(REQUESTS.iterdir())
    response = client.post("/nas/smart-test", data={
        "csrf_token": token, "disk": "../../etc/passwd", "test": "short"},
        follow_redirects=True)
    check("путь вместо серийника отклонён",
          "Неизвестный диск" in response.get_data(as_text=True)
          and set(REQUESTS.iterdir()) == before)
    request_file.unlink()
    response = client.post("/nas/smart-test", data={
        "csrf_token": token, "disk": "SER123", "test": "short"},
        follow_redirects=True)
    check("повтор раньше 6 часов отклонён",
          "6 часов" in response.get_data(as_text=True) and not request_file.exists())

    # --- SMART всех дисков: тот же формат {"disk","test"} на каждый диск ----
    html = client.get("/nas/disks").get_data(as_text=True)
    check("на «Дисках» есть общие кнопки",
          "Короткий тест всех дисков" in html and "Длинный тест всех дисков" in html)
    response = client.post("/nas/smart-test-all", data={"csrf_token": token, "test": "short"},
                           follow_redirects=True)
    check("все диски: 6 часов на диск соблюдаются",
          "Ни один диск" in response.get_data(as_text=True) and not request_file.exists())
    before = set(REQUESTS.iterdir())
    response = client.post("/nas/smart-test-all", data={"csrf_token": token, "test": "rm -rf"},
                           follow_redirects=True)
    check("все диски: чужой тип теста отклонён",
          "Недопустимый тип" in response.get_data(as_text=True) and set(REQUESTS.iterdir()) == before)
    response = client.post("/nas/smart-test-all", data={"test": "long"})
    check("все диски: без CSRF → 400", response.status_code == 400 and set(REQUESTS.iterdir()) == before)
    nas_data._requests_log_path().unlink()
    response = client.post("/nas/smart-test-all", data={"csrf_token": token, "test": "long"})
    request_data = json.loads(request_file.read_text(encoding="utf-8")) if request_file.exists() else {}
    check("все диски: запрос на каждый диск, только disk и test",
          response.status_code == 302 and request_data == {"disk": "SER123", "test": "long"})
    check("временный файл не попадает под smart-* (юнит хоста)",
          not [p for p in REQUESTS.iterdir() if p.name.startswith("smart-") and p.suffix != ".json"])
    request_file.unlink()

    # --- уведомления: в интерфейсе только последние 4 символа -------------
    token = get_csrf(client, "/nas/alerts")
    response = client.post("/nas/alerts", data={
        "csrf_token": token, "channel": "ntfy", "warnings": "1", "security_events": "1",
        "ntfy_server": "https://ntfy.sh"})
    check("настройки уведомлений сохраняются", response.status_code == 302)
    alerts_file = NAS / "alerts.json"
    check("файл уведомлений 600",
          stat.S_IMODE(alerts_file.stat().st_mode) == 0o600)
    html = client.get("/nas/alerts").get_data(as_text=True)
    check("тема ntfy не показывается целиком",
          "supersecrettopic1234" not in html and "…1234" in html)
    check("токен Telegram не показывается целиком",
          "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh" not in html and "…efgh" in html)

    # --- уведомления хостов: тот же файл, свои флажки, CSRF ----------------
    html = client.get("/hosts/notify").get_data(as_text=True)
    check("«Уведомления» хостов: тот же канал, секрет скрыт",
          "supersecrettopic1234" not in html and "…1234" in html and 'name="host_reboot"' in html)
    response = client.post("/hosts/notify", data={"channel": "ntfy"})
    check("уведомления хостов: без CSRF → 400", response.status_code == 400)
    token = get_csrf(client, "/hosts/notify")
    response = client.post("/hosts/notify", data={
        "csrf_token": token, "channel": "ntfy", "warnings": "1", "host_offline": "1",
        "security_events": "1"})
    saved = json.loads(alerts_file.read_text(encoding="utf-8"))
    check("уведомления хостов: флажки событий сохраняются, канал не сбит",
          response.status_code == 302 and saved.get("host_offline") is True
          and saved.get("host_reboot") is False and saved.get("ntfy_topic", "").endswith("1234"))
    token = get_csrf(client, "/nas/alerts")
    client.post("/nas/alerts", data={"csrf_token": token, "channel": "ntfy", "warnings": "1",
                                     "security_events": "1"})
    saved = json.loads(alerts_file.read_text(encoding="utf-8"))
    check("сохранение на странице NAS не трогает флажки хостов",
          saved.get("host_offline") is True and saved.get("host_reboot") is False)

    # --- внешние NAS по SNMP: CSRF, частные адреса, секреты 0600 и скрыты ------
    from sections.nas import snmp as nas_snmp
    snmp_cfg, snmp_sec = nas_snmp.nas_config_path(), nas_snmp.secrets_path()
    html = client.get("/nas/external").get_data(as_text=True)
    check("внешние NAS: страница без inline-скриптов", "<script>" not in html and "onclick=" not in html)
    good = {"key": "syno1", "host": "10.0.0.50", "profile": "synology", "user": "monitor",
            "auth_proto": "SHA-256", "auth_key": "AuthSecret-9876", "priv_proto": "AES",
            "priv_key": "PrivSecret-5432"}
    response = client.post("/nas/external/add", data=good)
    check("внешние NAS: добавление без CSRF → 400", response.status_code == 400 and not snmp_cfg.exists())
    token = get_csrf(client, "/nas/external")
    for name, over in (("публичный адрес", {"host": "8.8.8.8"}), ("имя вместо IP", {"host": "nas.example.com"}),
                       ("ключ с путём", {"key": "../../etc"}), ("неизвестный профиль", {"profile": "x"}),
                       ("пробел в ключе v3", {"priv_key": "Priv Secret 1"}),
                       ("перевод строки в ключе v3", {"auth_key": "AuthSecret\ndefVersion 1"}),
                       ("короткий ключ v3", {"auth_key": "short"}), ("MD5", {"auth_proto": "MD5"})):
        client.post("/nas/external/add", data={**good, **over, "csrf_token": token})
        check(f"внешние NAS: {name} → не добавлен", not nas_snmp.list_nas())
    response = client.post("/nas/external/add", data={**good, "csrf_token": token})
    check("внешние NAS: верный SNMPv3 добавлен", response.status_code == 302 and len(nas_snmp.list_nas()) == 1)
    check("внешние NAS: файл секретов 600", stat.S_IMODE(snmp_sec.stat().st_mode) == 0o600)
    check("внешние NAS: в обычном конфиге нет ключей",
          "AuthSecret" not in snmp_cfg.read_text() and "PrivSecret" not in snmp_cfg.read_text())
    client.post("/nas/external/add", data={**good, "csrf_token": token, "host": "10.0.0.51"})
    check("внешние NAS: повтор ключа отклонён", len(nas_snmp.list_nas()) == 1)
    snmp_dir = nas_snmp.snmp_dir()
    snmp_dir.mkdir(parents=True, exist_ok=True)
    write_json(snmp_dir / "syno1.json", {
        "key": "syno1", "host": "10.0.0.50", "profile": "synology", "reachable": True,
        "collected_at": datetime.now(timezone.utc).isoformat(), "model": "<script>alert(7)</script>",
        "uptime_s": 86400, "disks": [{"slot": "Disk 1", "model": "WD", "status": "fail", "smart": "fail"}],
        "volumes": [{"name": "Volume 1", "status": "ok", "pct": None}], "flags": ["disk-fail"]})
    write_json(snmp_dir / "Evil.json", {"key": "Evil", "reachable": False, "flags": []})
    html = client.get("/nas/external").get_data(as_text=True)
    check("внешние NAS: XSS в модели экранирован", "<script>alert(7)" not in html and "&lt;script&gt;" in html)
    check("внешние NAS: секрет не показан, только …хвост",
          "PrivSecret-5432" not in html and "AuthSecret-9876" not in html and "…" in html)
    check("внешние NAS: файл с неверным ключом не показан", "Evil" not in html)
    check("внешние NAS: том без процента не роняет страницу", "Volume 1" in html)
    check("внешние NAS: отказ диска виден в обзоре NAS",
          "Диск сообщает об отказе" in client.get("/nas/").get_data(as_text=True))
    client.post("/nas/external/delete", data={"csrf_token": token, "key": "syno1", "confirm_key": "syno"})
    check("внешние NAS: неверное подтверждение → не удалён", len(nas_snmp.list_nas()) == 1)
    response = client.post("/nas/external/delete", data={"key": "syno1", "confirm_key": "syno1"})
    check("внешние NAS: удаление без CSRF → 400", response.status_code == 400 and len(nas_snmp.list_nas()) == 1)
    client.post("/nas/external/delete", data={"csrf_token": token, "key": "syno1", "confirm_key": "syno1"})
    check("внешние NAS: удалён вместе с секретом и данными",
          not nas_snmp.list_nas() and "syno1" not in snmp_sec.read_text() and not (snmp_dir / "syno1.json").exists())
    (snmp_dir / "Evil.json").unlink()

    # --- тема: только из списка, next — только свой путь --------------------
    response = client.get("/theme/light?next=//evil.example/x")
    check("тема: чужой next → на /",
          response.status_code == 302 and response.headers["Location"] in ("/", "http://localhost/"))
    check("тема: cookie HttpOnly и SameSite=Strict",
          "theme=light" in response.headers.get("Set-Cookie", "")
          and "HttpOnly" in response.headers.get("Set-Cookie", "")
          and "SameSite=Strict" in response.headers.get("Set-Cookie", ""))
    response = client.get('/theme/"><script>?next=/hosts/')
    check("тема: чужое значение не ставится", "theme=" not in response.headers.get("Set-Cookie", ""))
    client.set_cookie("theme", '"><script>alert(1)</script>')
    html = client.get("/hosts/").get_data(as_text=True)
    check("тема: подложенная cookie не попадает в страницу",
          "<script>alert(1)" not in html and "data-theme" not in html)
    client.set_cookie("theme", "light")
    check("тема: светлая ставит data-theme", 'data-theme="light"' in client.get("/hosts/").get_data(as_text=True))
    client.delete_cookie("theme")

    # --- журнал действий: кто, что, откуда; цепочка хешей; без секретов -----
    html = client.get("/audit").get_data(as_text=True)
    check("журнал: страница открывается и цепочка цела", "Цепочка записей цела" in html)
    check("журнал: в меню есть ссылка", 'href="/audit"' in client.get("/hosts/").get_data(as_text=True))
    entries = audit.read(1000)
    events = [e["event"] for e in entries]
    check("журнал: вход, неверный пароль и блокировка записаны",
          "login" in events and "login_failed" in events and "login_locked" in events)
    check("журнал: у входа есть пользователь и адрес",
          any(e["event"] == "login" and e["user"] == "tester" and e["ip"] for e in entries))
    check("журнал: добавление/удаление внешнего NAS записано",
          "nas_add" in events and "nas_delete" in events)
    check("журнал: настройки уведомлений записаны", "notify_settings" in events)
    check("журнал: отказ (ошибка формы) помечен ok=false",
          any(e["event"] == "nas_add" and e["ok"] is False for e in entries))
    raw = audit.log_path().read_text(encoding="utf-8")
    check("журнал: нет паролей и ключей",
          password not in raw and "AuthSecret" not in raw and "PrivSecret" not in raw
          and "supersecrettopic" not in raw)
    check("журнал: файл 600", stat.S_IMODE(audit.log_path().stat().st_mode) == 0o600)
    check("журнал: без входа недоступен", app.test_client().get("/audit").status_code == 302)
    lines = raw.splitlines()
    tampered = lines[:]
    tampered[1] = re.sub(r'"ip": "[^"]*"', '"ip": "10.6.6.6"', tampered[1], count=1)
    audit.log_path().write_text("\n".join(tampered) + "\n", encoding="utf-8")
    check("журнал: правка строки обнаружена", "цепочка разорвана на строке 2" in client.get("/audit").get_data(as_text=True))
    audit.log_path().write_text("\n".join(lines[:2] + lines[3:]) + "\n", encoding="utf-8")
    check("журнал: удаление строки обнаружено", audit.verify()["ok"] is False)
    audit.log_path().write_text(raw, encoding="utf-8")
    check("журнал: исходный файл снова цел", audit.verify()["ok"] is True)

    # --- уведомления о безопасности ------------------------------------------
    check("уведомление: вход с нового адреса", wait_sent("с нового адреса 127.0.0.1"))
    check("уведомление: блокировка входа", wait_sent("Вход заблокирован"))
    check("уведомление: удалён внешний NAS", wait_sent("Удалён внешний NAS"))
    sent.clear()
    login(app.test_client(), "tester", password)
    import time as _t
    _t.sleep(0.3)
    check("уведомление: повторный вход с известного адреса — без сообщения",
          not any("нового адреса" in s for s in sent))
    token = get_csrf(client, "/hosts/notify")
    client.post("/hosts/notify", data={"csrf_token": token, "channel": "off", "warnings": "1"})
    check("уведомление: выключение канала приходит по СТАРОМУ каналу",
          wait_sent("ntfy|Изменены настройки уведомлений: channel"))
    token = get_csrf(client, "/hosts/notify")
    client.post("/hosts/notify", data={"csrf_token": token, "channel": "ntfy", "warnings": "1",
                                       "security_events": "1"})
    token = get_csrf(client, "/hosts/")
    client.post("/hosts/snapshot", data={"csrf_token": token, "host": "pve", "action": "delete",
                                         "type": "lxc", "vmid": "101", "name": "pm-x", "confirm_name": "pm-y"})
    _t.sleep(0.3)
    check("уведомление: отклонённое удаление снимка — без сообщения", not any("Удаление снимка" in s for s in sent))
    check("журнал: отклонённое удаление снимка записано как отказ",
          any(e["event"] == "snapshot" and e.get("action") == "delete" and e["ok"] is False for e in audit.read(20)))
    html = client.get("/hosts/notify").get_data(as_text=True)
    check("флажок «События безопасности» на странице", 'name="security_events"' in html)

    # --- привязка хоста: готовая команда установщика -------------------------
    token = get_csrf(client, "/hosts/add")
    html = client.post("/hosts/add", data={"csrf_token": token, "title": "Cmd Host"}).get_data(as_text=True)
    check("добавить хост: показана команда install.sh agent", "install.sh agent --web" in html)
    check("без HTTPS: cookie сессии без Secure (локальная разработка)",
          "Secure" not in (client.get("/hosts/").headers.get("Set-Cookie") or ""))

    # --- смена пароля завершает все сессии ---------------------------------
    client2 = app.test_client()
    check("второй вход для проверки сессий",
          login(client2, "tester", password).status_code == 302)
    token = get_csrf(client, "/change-password")
    new_password = "A" * 20
    response = client.post("/change-password", data={
        "csrf_token": token, "old_password": password,
        "new_password": new_password, "confirm_password": new_password})
    check("смена пароля → выход",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/login"))
    check("текущая сессия завершена",
          client.get("/hosts/").status_code == 302)
    response = client2.get("/hosts/")
    check("другая сессия тоже завершена",
          response.status_code == 302
          and response.headers.get("Location", "").endswith("/login"))
    check("вход с новым паролем", login(client, "tester", new_password).status_code == 302)
    check("уведомление: смена пароля", wait_sent("Пароль изменён"))
    check("журнал: смена пароля записана", any(e["event"] == "password_change" for e in audit.read(20)))

    return finish()


if __name__ == "__main__":
    sys.exit(main())
