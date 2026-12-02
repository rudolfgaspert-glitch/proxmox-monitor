#!/usr/bin/env python3
"""
Дерево хостов: кластеры, parent/has_children, сворачивание (разметка), CSS.

Запуск: python -X utf8 src/webapp/tests/test_tree.py
Данные — временный каталог (как в fixtures.py), реальные файлы не трогаются.
"""
from __future__ import annotations

import copy
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from fixtures import APP, check, finish, login, get_csrf, write_json  # noqa: E402

KEYS = ["solo1", "solo2", "n1", "n2", "n3"]
CLUSTERED = {"n1", "n2", "n3"}


def status(host: str, now: str, cluster: str | None, guests: list, flags: list | None = None,
           collected: str | None = None) -> dict:
    s = {"schema": 1, "host": host, "collected_at": collected or now, "cpu_pct": 5,
         "load": [0.1, 0.2, 0.3], "mem": {"total_mb": 1000, "used_mb": 500},
         "guests": guests, "flags": flags or []}
    if cluster:
        s["cluster"] = {"name": cluster}
    return s


def guest(gid: int, name: str, flags: list | None = None, containers: list | None = None) -> dict:
    return {"id": gid, "type": "lxc", "name": name, "status": "running", "flags": flags or [],
            "responsive": True, "containers": containers or [], "cpu_pct_core": 1.0, "mem_mb": 10, "vcpus": 1}


def main() -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    root = Path(tempfile.mkdtemp(prefix="pm-tree-"))
    hosts_root = root / "hosts"
    # setup_fixture() не используем: он делает симлинк (на Windows нельзя).
    cfg = fixtures.ROOT / "config.json"
    nas = fixtures.NAS
    nas.mkdir(parents=True, exist_ok=True)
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

    from core import auth
    from core.app import app
    from sections.hosts import data

    ct = {"name": "web", "state": "running", "health": "healthy", "flags": [], "cpu_pct_core": 0.5, "mem_mb": 5}
    layout = {
        "solo1": [guest(101, "a", containers=[ct])],
        "solo2": [],
        "n1": [guest(201, "b", flags=[])],
        "n2": [guest(202, "c", containers=[ct]), guest(203, "d")],
        "n3": [],
    }

    def write_all(clustered: bool, n3_flags: list | None = None, n3_collected: str | None = None) -> None:
        for k in KEYS:
            write_json(hosts_root / k / "status.json",
                       status(k, now, "lab" if clustered and k in CLUSTERED else None, layout[k],
                              n3_flags if k == "n3" else None,
                              n3_collected if k == "n3" else None))

    app.config["TESTING"] = True

    # --- без кластеров: эталон ---------------------------------------------
    write_all(False)
    base = data.build_tree(data.load_all())
    base_sels = {n["sel"] for n in base}
    check("без кластеров: порядок и глубины прежние",
          [n["depth"] for n in base if n["kind"] == "host"] == [0] * 5
          and all(n["kind"] != "cluster" for n in base))

    # --- с кластером ---------------------------------------------------------
    write_all(True)
    tree = data.build_tree(data.load_all())
    by = {n["sel"]: n for n in tree}
    clus = [n for n in tree if n["kind"] == "cluster"]
    check("один узел кластера lab на глубине 0",
          len(clus) == 1 and clus[0]["sel"] == "cluster:lab" and clus[0]["depth"] == 0
          and clus[0]["parent"] == "" and clus[0]["has_children"] is True)
    check("кластеры идут первыми", tree[0]["kind"] == "cluster")
    check("три узла кластера на глубине 1 с parent=cluster:lab",
          [n["depth"] for n in tree if n["kind"] == "host" and n["host_key"] in CLUSTERED] == [1, 1, 1]
          and all(by[f"host:{k}"]["parent"] == "cluster:lab" for k in CLUSTERED))
    check("одиночные хосты на глубине 0 без parent",
          all(by[f"host:{k}"]["depth"] == 0 and by[f"host:{k}"]["parent"] == "" for k in ("solo1", "solo2")))
    check("гости на глубине 2 (в кластере) и 1 (одиночные)",
          by["guest:n2:202"]["depth"] == 2 and by["guest:solo1:101"]["depth"] == 1)
    check("контейнеры на глубине 3 (в кластере) и 2 (одиночные)",
          by["ct:n2:202:web"]["depth"] == 3 and by["ct:solo1:101:web"]["depth"] == 2)
    check("parent гостя = хост, parent контейнера = гость",
          by["guest:n2:202"]["parent"] == "host:n2" and by["ct:n2:202:web"]["parent"] == "guest:n2:202"
          and by["ct:solo1:101:web"]["parent"] == "guest:solo1:101")
    check("has_children: хост с гостями true, без гостей false",
          by["host:n2"]["has_children"] is True and by["host:n3"]["has_children"] is False
          and by["host:solo2"]["has_children"] is False and by["host:solo1"]["has_children"] is True)
    check("sel хостов, гостей и контейнеров те же, что без кластера",
          {n["sel"] for n in tree if n["kind"] != "cluster"} == base_sels)
    write_all(False, n3_flags=["cpu_high"])
    base_alerts = [(a["sel"], a["flag"]) for a in data.compute_alerts(data.load_all())]
    write_all(True, n3_flags=["cpu_high"])
    check("sel тревог те же, что без кластера",
          base_alerts and base_alerts == [(a["sel"], a["flag"]) for a in data.compute_alerts(data.load_all())],
          str(base_alerts))

    # --- цвет кластера: красный > жёлтый > серый > зелёный -------------------
    write_all(True)
    check("кластер зелёный, если все зелёные", by["cluster:lab"]["color"] == "green")
    t_red = {n["sel"]: n for n in data.build_tree(
        (write_all(True, n3_flags=["cpu_high"]), data.load_all())[1])}
    sev_color = t_red["host:n3"]["color"]
    check("худший цвет узла поднимается в кластер",
          sev_color in ("yellow", "red") and t_red["cluster:lab"]["color"] == sev_color, sev_color)
    old = "2020-01-01T00:00:00+00:00"
    t_gray = {n["sel"]: n for n in data.build_tree(
        (write_all(True, n3_collected=old), data.load_all())[1])}
    check("серый хуже зелёного", t_gray["host:n3"]["color"] == "gray"
          and t_gray["cluster:lab"]["color"] == "gray")
    check("_worst: red > yellow > gray > green",
          data._worst(["green", "gray", "yellow", "red"]) == "red"
          and data._worst(["green", "gray", "yellow"]) == "yellow"
          and data._worst(["green", "gray"]) == "gray")

    # --- имя кластера проверяется -------------------------------------------
    write_all(True)
    for bad in ("a:b", "a b", "a/b"):
        s = status("n1", now, None, layout["n1"])
        s["cluster"] = {"name": bad}
        write_json(hosts_root / "n1" / "status.json", s)
        tr = data.build_tree(data.load_all())
        check(f"имя кластера {bad!r} не группирует",
              not any(n["sel"] == f"cluster:{bad}" for n in tr))
    write_all(True)

    # --- страницы ------------------------------------------------------------
    client = app.test_client()
    token = get_csrf(client, "/setup")
    code = auth.ensure_setup_code()
    pw = "correct horse battery staple"  # nosec B105
    client.post("/setup", data={"csrf_token": token, "setup_code": code, "username": "tester",
                                "password": pw, "confirm": pw})
    login(client, "tester", pw)

    r = client.get("/hosts/?sel=cluster:lab")
    html = r.get_data(as_text=True)
    check("GET ?sel=cluster:lab → 200", r.status_code == 200, str(r.status_code))
    card = html.split('class="detail panel"', 1)[-1]
    check("карточка кластера перечисляет 3 узла",
          len(re.findall(r'<a href="[^"]*sel=host%3An[123]"', card)) == 3
          or len(re.findall(r'<a href="[^"]*sel=host:n[123]"', card)) == 3)
    check("кластер не показывается как LXC", "LXC" not in card.split("Узлы кластера")[0])

    html = client.get("/hosts/?sel=guest:n2:202").get_data(as_text=True)
    tree_html = html.split('class="tree panel"', 1)[-1].split("</aside>", 1)[0]
    check("в дереве есть button.tree-toggle с aria-expanded",
          'class="tree-toggle"' in tree_html and "aria-expanded" in tree_html)
    check("дочерние строки имеют data-parent", 'data-parent="host:n2"' in tree_html
          and 'data-parent="cluster:lab"' in tree_html)
    check("у хоста без гостей нет кнопки",
          not re.search(r'data-sel="host:n3"[^>]*>\s*<button', tree_html))
    check("у корневых строк нет data-parent",
          re.search(r'data-sel="cluster:lab" data-kind="cluster">', tree_html) is not None)

    css = (APP / "static" / "css" / "style.css").read_text(encoding="utf-8")
    check("style.css содержит .depth-3", ".depth-3 " in css)
    js = (APP / "static" / "js" / "main.js").read_text(encoding="utf-8")
    check("main.js хранит состояние в pm.tree.collapsed", "pm.tree.collapsed" in js)

    rc = finish()
    import shutil
    shutil.rmtree(root, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
