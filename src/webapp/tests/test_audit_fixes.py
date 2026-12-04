#!/usr/bin/env python3
"""
Проверки исправлений аудита RUD-140 (отчёт /paperclip/shared/pm-review/audit/REPORT-webapp.md).

Каждое исправление имеет здесь проверку, которая на эталоне (release 1.4.5,
/paperclip/shared/pm-review/base/) ПАДАЕТ, а на исправленной копии проходит:

  1. статус без cpu_pct/mem не роняет /hosts/ и /hosts/hosts (нормализация load_status);
  2. очередь заданий снимков: межпроцессная блокировка + атомарная запись с уникальным temp-именем;
  3. /api/ingest отклоняет управляющие символы в строках и cert.file с «..»;
  4. ntfy: только https://;
  5. login_attempts.json: записи старше окна блокировки удаляются;
  6. heartbeat: URL с сегментами «..»/«.» недействителен.

Запуск: python3 tests/test_audit_fixes.py
Данные — временный каталог, реальные файлы не трогаются.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from fixtures import APP, check, finish, get_csrf, login, write_json  # noqa: E402

FAILED: list[str] = []


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main() -> int:
    now = _now_iso()
    root = Path(tempfile.mkdtemp(prefix="pm-audit-fixes-"))
    hosts_root = root / "hosts"
    nas = root / "nas"
    nas.mkdir(parents=True, exist_ok=True)
    cfg = root / "config.json"
    base_status = {"schema": 1, "host": "pve", "collected_at": now, "cpu_pct": 5,
                   "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
                   "guests": [], "flags": []}
    write_json(hosts_root / "pve" / "status.json", base_status)
    write_json(nas / "status.json", {"schema": 3, "host": "nas", "collected_at": now})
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

    from core import auth, heartbeat, hostreg
    from core.app import app
    from sections.hosts import data, snaptasks

    app.config["TESTING"] = True

    # первый вход (как в test_tree.py): код настройки → учётка → сессия
    setup_client = app.test_client()
    pw = "audit-fixes-" + "x" * 12
    token = get_csrf(setup_client, "/setup")
    setup_client.post("/setup", data={"csrf_token": token, "setup_code": auth.ensure_setup_code(),
                                      "username": "tester", "password": pw, "confirm": pw})
    client = app.test_client()
    login(client, "tester", pw)
    api = app.test_client()

    # --- 1. Минимальный status.json не роняет страницы «Хосты» --------------
    # На эталоне: load_status отдаёт JSON как есть, шаблон Overview обращается
    # к s.cpu_pct/s.mem без защиты → 500 на /hosts/ и /hosts/hosts.
    def status_200(url: str, name: str) -> None:
        # На эталоне страницы падают с 500 (UndefinedError в шаблоне) — проверяем,
        # что ответ получен и это не 500; тест обязан дойти до остальных находок.
        try:
            code = client.get(url).status_code
        except Exception as exc:  # noqa: BLE001
            code = f"исключение {type(exc).__name__}"
        check(name, isinstance(code, int) and code < 500, f"{url} → {code}")

    minimal = {"schema": 1, "host": "pve", "collected_at": _now_iso()}
    write_json(hosts_root / "pve" / "status.json", minimal)
    st = data.load_status("pve")
    check("A1: load_status дополняет статус полями шаблонов",
          isinstance(st, dict) and "cpu_pct" in st and isinstance(st.get("mem"), dict)
          and "guests" in st,
          f"keys={sorted(st or {})}")
    status_200("/hosts/", "A1: /hosts/ на минимальном status.json не 500")
    status_200("/hosts/hosts", "A1: /hosts/hosts на минимальном status.json не 500")
    # частичный набор (mem без sub-полей) — тоже не роняет
    write_json(hosts_root / "pve" / "status.json",
               {**base_status, "mem": {"total_mb": 1000, "used_mb": "x"}})
    status_200("/hosts/?sel=host:pve", "A1: /hosts/?sel=host:pve на частичном mem не 500")
    # None остаётся None («нет данных», в шаблонах «—»), а не 0
    ns = data.normalize_status({"schema": 1, "host": "pve", "collected_at": _now_iso(),
                               "cpu_pct": None, "cores": None, "uptime_s": None})
    check("A1: None в cpu_pct/cores/uptime_s остаётся None",
          ns["cpu_pct"] is None and ns["cores"] is None and ns["uptime_s"] is None, repr(ns))
    ns = data.normalize_status(minimal)
    check("A1: отсутствующие cpu_pct/cores/uptime_s -> None, mem без данных пуст",
          ns["cpu_pct"] is None and ns["cores"] is None and ns["uptime_s"] is None
          and not ns["mem"], repr(ns))
    ns = data.normalize_status({**minimal, "cpu_pct": "x", "cores": True, "uptime_s": [],
                               "mem": {"total_mb": 1000, "used_mb": "x"}})
    check("A1: не число (строка, bool, список) -> None",
          ns["cpu_pct"] is None and ns["cores"] is None and ns["uptime_s"] is None
          and ns["mem"] == {"total_mb": 1000, "used_mb": None}, repr(ns))
    ns = data.normalize_status({**minimal, "cpu_pct": 0, "cores": 8, "uptime_s": 5.5})
    check("A1: присланные числа (в т.ч. 0) не меняются",
          ns["cpu_pct"] == 0 and ns["cores"] == 8 and ns["uptime_s"] == 5.5)
    from core.formatting import fmt_pct
    check("A1: фильтр pct(None) -> «—»", fmt_pct(None) == "—")
    write_json(hosts_root / "pve" / "status.json", {**minimal, "cpu_pct": None})
    r = client.get("/hosts/hosts")
    check("A1: /hosts/hosts с cpu_pct=null -> 200 и «—»",
          r.status_code == 200 and "—" in r.get_data(as_text=True))
    r = client.get("/hosts/")
    check("A1: /hosts/ с cpu_pct=null -> 200", r.status_code == 200)
    write_json(hosts_root / "pve" / "status.json", base_status)

    # --- 2. Очередь снимков: межпроцессная блокировка и атомарная запись -----
    # На эталоне: submit/take_for_agent под threading.Lock (только потоки),
    # _save пишет в фиксированный «.name.tmp».
    import inspect

    import sections.hosts.snaptasks as st_mod

    src = inspect.getsource(st_mod)
    check("A2: очередь снимков защищена hostreg.file_lock (не только threading.Lock)",
          "file_lock" in src, "в исходниках snaptasks нет file_lock")
    src_save = inspect.getsource(st_mod._save)
    check("A2: запись очереди атомарная с уникальным temp-именем",
          ("atomic_write" in src_save or "mkstemp" in src_save)
          and ".tmp\"" not in src_save.replace(".tmp'", ""),
          f"_save: {src_save!r}")

    def _take_worker(key: str, status: dict, barrier, queue) -> None:
        barrier.wait()
        try:
            queue.put(st_mod.take_for_agent(key, status))
        except Exception as exc:  # noqa: BLE001
            queue.put(("error", str(exc)))

    snap_status = {"caps": ["snapshots"],
                   "inventory": [{"type": "lxc", "id": 101, "name": "g", "status": "running"}]}
    for i in range(snaptasks.MAX_PER_HOUR):  # заполняем очередь заданиями
        if st_mod.submit("agent1", snap_status, "create", "lxc", 101):
            break
    n_pending = snaptasks.pending_count("agent1")
    check("A2: задания добавлены в очередь", n_pending > 0, f"pending={n_pending}")
    barrier = multiprocessing.Barrier(2)
    queue = multiprocessing.Queue()
    procs = [multiprocessing.Process(target=_take_worker, args=("agent1", snap_status, barrier, queue))
             for _ in range(2)]
    for p in procs:
        p.start()
    got = [queue.get(timeout=30) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    tasks = [t for g in got for t in (g if isinstance(g, list) else [])]
    ids = [t.get("task") for t in tasks if isinstance(t, dict)]
    check("A2: два процесса-воркера не выдают одну задачу дважды",
          len(ids) == len(set(ids)) and len(ids) <= 2 * snaptasks.DELIVER_AT_ONCE,
          f"tasks={ids}")

    # --- 3. /api/ingest: управляющие символы и cert.file с «..» --------------
    # На эталоне: _str проверяет только тип и длину, cert.file — как обычная строка.
    from core import ingest

    bad_status = {**base_status, "host": "evil\u001b[2Jhost\nfake log line"}
    check("A3: validate_status отклоняет управляющие символы в host",
          ingest.validate_status(bad_status) is not None)
    check("A3: validate_status отклоняет \\r и \\x00 в строках",
          ingest.validate_status({**base_status, "ip": "1.2.3.4\r\n"}) is not None
          and ingest.validate_status({**base_status, "cpu_model": "x\x00"}) is not None)
    check("A3: validate_status отклоняет cert.file с «..» и абсолютный путь",
          ingest.validate_status({**base_status, "cert": {"file": "../../etc/shadow"}}) is not None
          and ingest.validate_status({**base_status, "cert": {"file": "/etc/passwd"}}) is not None)
    check("A3: обычный cert.file принимается",
          ingest.validate_status({**base_status,
                                  "cert": {"file": "/etc/ssl/pve.pem".lstrip("/"), "days_left": 10}}) is None)

    # --- привязка хоста: токен для /api/ingest ------------------------------
    from sections.hosts import add_routes  # noqa: F401  (реестр должен быть инициализирован)

    token = get_csrf(client, "/hosts/add")
    response = client.post("/hosts/add", data={"csrf_token": token, "title": "Audit Host"},
                           follow_redirects=True)
    import re as _re
    match = _re.search(r'font-size:1\.25rem"><b>([^<]+)</b>', response.get_data(as_text=True))
    bind_code = match.group(1) if match else ""
    record = api.post("/api/bind", json={"code": bind_code}).get_json() or {}
    host_token = record.get("token", "")
    host_key = record.get("host_key", "")
    check("A3: хост привязан, токен выдан", bool(host_token) and bool(host_key))
    auth_header = {"Authorization": f"Bearer {host_token}"}
    r = api.post("/api/ingest", json={"schema": 1, "host": "evil\u001b[2Jhost",
                                      "collected_at": _now_iso()}, headers=auth_header)
    stored_new = hosts_root / host_key / "status.json"
    check("A3: /api/ingest с ANSI-escape → 400, файл не записан",
          r.status_code == 400 and not stored_new.exists(), f"status={r.status_code}")
    r = api.post("/api/ingest", json={"schema": 1, "host": "audit-host",
                                      "collected_at": _now_iso(),
                                      "cert": {"file": "../../etc/shadow", "days_left": 5}},
                 headers=auth_header)
    check("A3: /api/ingest с cert.file «..» → 400", r.status_code == 400, f"status={r.status_code}")

    # --- 4. ntfy: только https:// --------------------------------------------
    # На эталоне: регулярка ^https?:// — http-адрес сохранялся, вопреки сообщению.
    alerts_file = nas / "alerts.json"
    token = get_csrf(client, "/hosts/notify")
    response = client.post("/hosts/notify", data={
        "csrf_token": token, "channel": "ntfy", "warnings": "1",
        "ntfy_server": "http://192.168.1.5:8080"}, follow_redirects=True)
    saved = json.loads(alerts_file.read_text(encoding="utf-8")) if alerts_file.exists() else {}
    check("A4: http-сервер ntfy отклонён и не сохранён",
          saved.get("ntfy_server") != "http://192.168.1.5:8080"
          and "должен начинаться с https://" in response.get_data(as_text=True))
    token = get_csrf(client, "/hosts/notify")
    response = client.post("/hosts/notify", data={
        "csrf_token": token, "channel": "ntfy", "warnings": "1",
        "ntfy_server": "https://ntfy.example.com"})
    saved = json.loads(alerts_file.read_text(encoding="utf-8"))
    check("A4: https-сервер ntfy принимается",
          response.status_code == 302 and saved.get("ntfy_server") == "https://ntfy.example.com")

    # --- 5. login_attempts.json: старые записи удаляются ---------------------
    # На эталоне: register_failure не чистит per-IP записи — файл только растёт.
    attempts_file = fixtures.STATE / "login_attempts.json"
    stale = {f"10.6.{i // 250 + 1}.{i % 250 + 1}": {"failures": 1, "locked_until": 0}
             for i in range(200)}
    stale["__global__"] = {"ts": [time.time()], "locked_until": 0}
    attempts_file.parent.mkdir(parents=True, exist_ok=True)
    write_json(attempts_file, stale)
    auth.configure(fixtures.AUTH_FILE, fixtures.STATE)
    auth.register_failure("10.6.1.1", "x")
    data_after = json.loads(attempts_file.read_text(encoding="utf-8"))
    per_ip = [k for k in data_after if k != "__global__"]
    check("A5: записи старше окна блокировки удалены при register_failure",
          len(per_ip) == 1 and per_ip[0] == "10.6.1.1", f"keys={per_ip}")
    # активная блокировка не сбрасывается чисткой
    auth.register_failure("10.6.1.1", "x")
    auth.register_failure("10.6.1.1", "x")
    check("A5: свежая блокировка сохраняется после чистки",
          auth.lockout_remaining("10.6.1.1") > 0)
    attempts_file.unlink(missing_ok=True)

    # --- 6. heartbeat: сегменты «..» в URL -----------------------------------
    # На эталоне: URL_RE допускает '.' и '/', и https://x/a/../b проходил бы.
    check("A6: heartbeat отклоняет URL с сегментом «..»",
          not heartbeat.valid_url("https://example.com/a/../b"))
    check("A6: heartbeat отклоняет сегмент «.» и «../»",
          not heartbeat.valid_url("https://example.com/a/./b")
          and not heartbeat.valid_url("https://example.com/../../x"))
    check("A6: обычный heartbeat-URL принимается",
          heartbeat.valid_url("https://hc-ping.com/0f3c2a1e-1111-2222-3333-444455556666"))
    check("A6: http и параметры по-прежнему отклоняются",
          not heartbeat.valid_url("http://hc-ping.com/abc")
          and not heartbeat.valid_url("https://hc-ping.com/abc?x=1"))

    attempts_file.unlink(missing_ok=True)
    return finish()


if __name__ == "__main__":
    raise SystemExit(main())