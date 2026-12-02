"""
Страницы раздела «Хосты»: Обзор, Тревоги, События, Хосты.
"""
from __future__ import annotations

import re
import time

from flask import flash, redirect, render_template, request, url_for

from core.common import _, get_lang, now as _now
from core import formatting

from . import backup_events, data, extras, snaptasks
from .blueprint import bp

_SEL_RE = re.compile(r"^(host|guest|ct|cluster|pending):[A-Za-z0-9._-]{1,64}(:[0-9]{1,9})?(:[A-Za-z0-9._/-]{1,128})?$")
DAY = 24 * 3600

HOST_TABS = (("overview", "Обзор"), ("storage", "Хранилища"), ("backups", "Резервные копии"),
             ("snapshots", "Снимки"), ("network", "Сеть"), ("service", "Обслуживание"))
GUEST_TABS = (("overview", "Обзор"), ("snapshots", "Снимки"))
# Подсказки при наведении на вкладки (перевод — в i18n_hosts.py).
TAB_TIPS = {
    "host": {
        "overview": "Главное о хосте: нагрузка, память, что требует внимания, сколько выделено гостям, CPU за сутки.",
        "storage": "Хранилища Proxmox: сколько занято. Жёлтый — от 80%, красный — от 90%.",
        "backups": "Последняя резервная копия (vzdump) каждого гостя. Копия старше 7 дней — «старая».",
        "snapshots": "Снимки гостей: список, создание и удаление снимков, сделанных монитором.",
        "network": "Сетевые порты и bond: есть ли линк и на какой скорости. Здесь же срок сертификата веб-интерфейса.",
        "service": "Режим обслуживания: на время работ тревоги хоста не красят дерево и не уходят в уведомления.",
    },
    "guest": {
        "overview": "Нагрузка гостя сейчас, графики за сутки и последняя резервная копия.",
        "snapshots": "Снимки этого гостя: создать новый или удалить сделанный монитором.",
    },
}
from .flags import FLAG_TAB  # noqa: E402


def _tabs(node: dict | None, x: dict | None) -> list[dict]:
    if not node or not node.get("status") or node["kind"] not in ("host", "guest"):
        return []
    if node["kind"] == "guest":
        n = len((x or {}).get("guest_snaps") or [])
        return [{"id": t, "label": label, "count": n if t == "snapshots" else 0, "sev": "none",
                 "tip": TAB_TIPS["guest"][t]} for t, label in GUEST_TABS]
    counts: dict[str, list[str]] = {}
    for p in (x or {}).get("problems") or []:
        counts.setdefault(FLAG_TAB.get(p["flag"], "overview"), []).append(p["severity"])
    out = []
    for t, label in HOST_TABS:
        sevs = counts.get(t, []) if t != "overview" else []
        out.append({"id": t, "label": label, "count": len(sevs), "tip": TAB_TIPS["host"][t],
                    "sev": "danger" if "danger" in sevs else "warning"})
    return out

SNAP_ERRORS = {
    "disabled": "Снимки на этом хосте выключены. Включить: установщик с флагом --allow-snapshots на хосте.",
    "invalid": "Неверный запрос снимка.",
    "unknown_guest": "Гость не найден на этом хосте.",
    "not_supported_bind": "Proxmox не умеет снимать этого гостя: в нём подключены папки хоста (bind mount).",
    "not_supported_storage": "Proxmox не умеет снимать этого гостя: диск лежит на хранилище без снимков.",
    "protected_snapshot": "Снимок vzdump ставит идущая резервная копия — его удалять нельзя.",
    "no_such_snapshot": "Такого снимка у гостя нет (возможно, уже удалён).",
    "rate_limited": "Не больше 6 действий со снимками в час на хост. Подождите.",
    "queue_full": "Очередь заданий для хоста заполнена: хост ещё не забрал прошлые.",
    "no_request_dir": "Папка запросов на хосте недоступна для записи.",
}


def _extra_context(node: dict | None) -> dict:
    """Данные для новых блоков карточки хоста или гостя."""
    ctx: dict = {"x": None}
    if not node or not node.get("status"):
        return ctx
    key, s = node["host_key"], node["status"]
    x = {"snap_enabled": snaptasks.enabled(s), "snap_pending": snaptasks.pending_count(key),
         "snap_local": snaptasks.is_local(key),
         "maint_until": extras.maintenance_until(key), "maint_choices": extras.MAINT_CHOICES,
         "flag_tab": FLAG_TAB}
    lang = get_lang()
    if node["kind"] == "host":
        x.update(problems=extras.host_problems(key, s), alloc=extras.allocation_view(s),
                 backups=extras.backup_rows(s),
                 cpu_day=formatting.cpu_svg(extras.series(key, None, "cpu", DAY), lang, window=DAY))
    elif node["kind"] == "guest" and node.get("guest"):
        g = node["guest"]
        gkey = f"{g.get('type')}:{g.get('id')}"
        # Время работы: от запуска главного процесса гостя (поле started сборщика 1.1n+).
        inv = next((i for i in s.get("inventory") or []
                    if i.get("type") == g.get("type") and i.get("id") == g.get("id")), {})
        started = inv.get("started")
        x["guest_uptime_s"] = (max(0, int(time.time() - started))
                               if isinstance(started, (int, float)) and not isinstance(started, bool) else None)
        x.update(
            guest_snap_block=snaptasks.snapshot_blocked(s, g.get("type"), g.get("id")),
            guest_snaps=[sn for sn in s.get("snapshots") or []
                         if sn.get("type") == g.get("type") and sn.get("id") == g.get("id")],
            guest_backup=next((r for r in extras.backup_rows(s) if r["id"] == g.get("id")), None),
            g_cpu=formatting.cpu_svg(extras.series(key, gkey, 0, DAY), lang, window=DAY),
            g_mem=formatting.cpu_svg(extras.series(key, gkey, 1, DAY), lang, window=DAY,
                                     unit="MB", floor=64),
        )
    ctx["x"] = x
    return ctx


@bp.route("/")
def overview():
    now = _now()
    hosts = data.load_all()
    if not any(hosts.values()):
        return render_template("hosts/overview.html", empty=True, tree=[], alerts=[],
                               node=None, svg="", sel="", history_ok=False, tab="overview",
                               detail_tabs=[], x=None)
    tree = data.build_tree(hosts, now)
    alerts = data.compute_alerts(hosts, now)
    sel = request.args.get("sel") or data.select_default(hosts, now)
    node = data.find_node(hosts, sel, now)
    if node is None:
        sel = data.select_default(hosts, now)
        node = data.find_node(hosts, sel, now)
    svg = ""
    if node and node["kind"] not in ("cluster", "pending"):
        rows = data.load_history(node["host_key"])
        svg = formatting.cpu_svg(rows, get_lang())
    ctx = _extra_context(node)
    tabs = _tabs(node, ctx["x"])
    tab = request.args.get("tab") or "overview"
    if tab not in {t["id"] for t in tabs}:
        tab = "overview"
    return render_template("hosts/overview.html", empty=False, tree=tree, alerts=alerts,
                           node=node, sel=sel, svg=svg, history_ok=bool(svg),
                           detail_tabs=tabs, tab=tab, **ctx)


_TAB_IDS = {t for t, _l in HOST_TABS}


def _back(sel: str):
    tab = request.form.get("tab") or ""
    args = {"sel": sel} if sel and _SEL_RE.match(sel) else {}
    if args and tab in _TAB_IDS and tab != "overview":
        args["tab"] = tab
    return redirect(url_for("hosts.overview", **args))


@bp.route("/snapshot", methods=["POST"])
def snapshot():
    """Создать/удалить снимок: только данные из формы, проверка по status.json хоста."""
    key = (request.form.get("host") or "").strip()
    sel = request.form.get("sel") or ""
    action = request.form.get("action") or ""
    gtype = request.form.get("type") or ""
    raw_vmid = request.form.get("vmid") or ""
    guest = request.form.get("guest") or ""
    if guest:  # выбор гостя из списка: «lxc:101»
        gtype, _sep, raw_vmid = guest.partition(":")
    name = (request.form.get("name") or "").strip()
    vmid = int(raw_vmid) if raw_vmid.isdigit() and len(raw_vmid) <= 9 else -1
    if not data.get_host_cfg(key):
        flash(_("Неизвестный хост."), "error")
        return _back(sel)
    if action == "delete" and (request.form.get("confirm_name") or "").strip() != name:
        flash(_("Снимок не удалён: для подтверждения впишите его имя ({name}) в поле рядом с кнопкой.",
                name=name), "error")
        return _back(sel)
    why = snaptasks.submit(key, data.load_status(key) or {}, action, gtype, vmid, name)
    if why:
        flash(_(SNAP_ERRORS.get(why, "Неверный запрос снимка.")), "error")
    elif action == "create":
        flash(_("Задание отправлено: снимок {g} {id}. Хост выполнит его в течение 2 минут, "
                "результат появится в списке снимков.", g="CT" if gtype == "lxc" else "VM", id=vmid), "success")
    else:
        flash(_("Задание отправлено: удалить снимок {name}. Хост выполнит его в течение 2 минут.",
                name=name), "success")
    return _back(sel)


@bp.route("/maintenance", methods=["POST"])
def maintenance():
    """Режим обслуживания: тревоги хоста не красят дерево и не уходят в уведомления."""
    key = (request.form.get("host") or "").strip()
    sel = request.form.get("sel") or ""
    if not data.get_host_cfg(key):
        flash(_("Неизвестный хост."), "error")
        return _back(sel)
    raw = request.form.get("hours") or "0"
    hours = int(raw) if raw.isdigit() and int(raw) in extras.MAINT_CHOICES else 0
    extras.set_maintenance(key, hours or None)
    flash(_("Режим обслуживания включён на {h} ч: тревоги хоста не отправляются.", h=hours)
          if hours else _("Режим обслуживания выключен."), "success")
    return _back(sel)


@bp.route("/alerts")
def alerts():
    now = _now()
    hosts = data.load_all()
    return render_template("hosts/alerts.html", alerts=data.compute_alerts(hosts, now))


@bp.app_template_global("snap_deletable")
def _snap_deletable(name):
    return snaptasks.deletable(name)


def _backup_event_text(e: dict) -> str:
    what = f"ID {e['id']}" if e.get("id") else "vzdump"
    if e.get("kind") == "cleared":
        return str(_("сбой копии {what} снят: следующий запуск успешен", what=what))
    if e.get("kind") == "expired":
        return str(_("сбой копии {what} больше не показывается: прошло 48 часов", what=what))
    return str(_("сбой копии {what}: {status}", what=what, status=e.get("status") or "—"))


def _backup_events(hosts: dict) -> list[dict]:
    """Сбои резервных копий и их снятие: история ведётся веб-приложением (backup_events.py)."""
    backup_events.track(hosts)
    out = []
    for cfg in data.host_configs():
        name = data._host_name(cfg["key"], hosts.get(cfg["key"]))
        for e in backup_events.load(cfg["key"]):
            out.append({"host": name, "host_key": cfg["key"], "host_ip": cfg["ip"],
                        "ts": e.get("ts", ""), "text": _backup_event_text(e),
                        "dry_run": False, "backup": True})
    return out


@bp.route("/events")
def events():
    now = _now()
    hosts = data.load_all()
    events = []
    for cfg in data.host_configs():
        name = data._host_name(cfg["key"], hosts.get(cfg["key"]))
        for entry in data.load_actions(cfg["key"]):
            events.append({"host": name, "host_key": cfg["key"], "host_ip": cfg["ip"],
                           "ts": entry["ts"], "text": entry["text"], "dry_run": entry["dry_run"]})
    events.extend(_backup_events(hosts))
    return render_template("hosts/events.html", events=events)


@bp.route("/hosts")
def hosts():
    now = _now()
    hosts_data = data.load_all()
    rows = []
    for cfg in data.host_configs():
        key = cfg["key"]
        st = hosts_data.get(key)
        age = data.age_seconds((st or {}).get("collected_at"), now)
        stale = data.is_stale(st, now)
        rows.append({
            "key": key, "name": data._host_name(key, st), "ip": cfg["ip"],
            "status": st, "age": age, "stale": stale,
            "color": "gray" if stale else ("red" if st and st.get("flags") else "green"),
            "flags": list((st or {}).get("flags") or []),
            "guests": len((st or {}).get("guests") or []),
        })
    from .add_routes import unconnected_discovered
    return render_template("hosts/hosts.html", rows=rows,
                           discovered=unconnected_discovered(data.host_configs()))


@bp.route("/network")
def hosts_network():
    now_ts = int(_now().timestamp())
    hosts_data = data.load_all()
    rows = []
    for cfg in data.host_configs():
        key = cfg["key"]
        st = hosts_data.get(key)
        host_name = data._host_name(key, st)
        for nr in extras.net_rows(key, st, now_ts):
            rows.append({
                "host_key": key,
                "host_name": host_name,
                "host_ip": cfg["ip"],
                "name": nr["name"],
                "kind": nr["kind"],
                "up": nr["up"],
                "speed": nr["speed"],
                "mtu": nr["mtu"],
                "ipv4": nr["ipv4"],
                "max_speed_7d": nr["max_speed_7d"],
                "link_changes_24h": nr["link_changes_24h"],
                "errors_1h": nr["errors_1h"],
                "drops_1h": nr["drops_1h"],
                "color": nr["color"],
                "was_up_7d": nr["was_up_7d"],
            })
    return render_template("hosts/network.html", rows=rows)


# Уведомления: общий канал с NAS (core/notify_page.py) + события хостов.
@bp.route("/notify", methods=["GET", "POST"])
def notify_page():
    from core import notify_page as page
    return page.page("hosts")


@bp.route("/notify/test", methods=["POST"])
def notify_test():
    from core import notify_page as page
    return page.test("hosts")


@bp.route("/notify/telegram-find", methods=["POST"])
def notify_tg_find():
    from core import notify_page as page
    return page.tg_find("hosts")
