"""
Страницы раздела «NAS»: Обзор, Диски (+ SMART-тест), Снимки, Папки, Сеть.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from flask import abort, flash, redirect, render_template, request, url_for

from core import formatting, i18n
from core.common import _, get_lang
from core.timeutil import age_seconds

from . import data, snmp
from .blueprint import bp


def _no_data(template: str):
    msg = ("Нет данных от сборщика: файл status.json не найден или повреждён. "
           "Проверьте на хосте: systemctl status nas-monitor-collector.timer")
    return render_template(template, error=_(msg))


@bp.route("/")
def overview():
    status = data.load_status()
    if not status and not snmp.has_external_nas():
        return _no_data("nas/overview.html")
    disks = status.get("disks") or []
    for d in disks:
        d["severity"] = data.disk_severity(d)
    snaps = (status.get("snapshots") or {}).get("summary") or {}
    newest = snaps.get("newest") or {}
    return render_template(
        "nas/overview.html", error=None, pools=[data.pool_view(p) for p in data.pools_of(status)],
        disks=disks, problems=data.compute_problems(status) + snmp.snmp_problems(),
        samba=status.get("samba") if status else None,
        snapshots={"count": snaps.get("total_count", 0),
                   "used": formatting.fmt_size(snaps.get("total_used_bytes"), get_lang()),
                   "newest": newest.get("name"), "newest_at": newest.get("created_at"),
                   "newest_age": age_seconds(newest.get("created_at"))},
        smart=data.smart_test_state(),
    )


@bp.route("/external")
def external():
    """Вкладка «Внешние NAS»: карточки по файлам snmp/<key>.json + форма добавления."""
    items = []
    for item in snmp.load_all_snmp():
        cfg = snmp.get_nas(item.get("key") or "") or {}
        items.append({
            "key": item.get("key"),
            "host": item.get("host") or cfg.get("host") or "",
            "profile": item.get("profile") or cfg.get("profile") or "",
            "collected_at": item.get("collected_at"),
            "age": age_seconds(item.get("collected_at")),
            "reachable": bool(item.get("reachable")),
            "model": item.get("model"),
            "firmware": item.get("firmware"),
            "uptime_s": item.get("uptime_s"),
            "temps_c": item.get("temps_c") or {},
            "fans": item.get("fans") or [],
            "disks": item.get("disks") or [],
            "volumes": item.get("volumes") or [],
            "ifaces": item.get("ifaces") or [],
            "flags": item.get("flags") or [],
            "secret_hint": snmp.secret_hint(item.get("key") or ""),
            "in_config": bool(cfg),
        })
    configured = [n["key"] for n in snmp.list_nas()]
    return render_template(
        "nas/external.html", error=None, items=items, configured=configured,
        profiles=snmp.PROFILES, flag_severity=snmp.SNMP_FLAG_SEVERITY,
        flag_state=snmp.SNMP_FLAG_STATE,
    )


@bp.route("/external/add", methods=["POST"])
def external_add():
    ok, message, _entry = snmp.add_nas(request.form)
    flash(_(message), "success" if ok else "error")
    return redirect(url_for("nas.external"))


@bp.route("/external/delete", methods=["POST"])
def external_delete():
    key = (request.form.get("key") or "").strip().lower()
    ok, message = snmp.remove_nas(key, request.form.get("confirm_key") or "")
    flash(_(message), "success" if ok else "error")
    return redirect(url_for("nas.external"))


@bp.route("/disks")
def disks():
    status = data.load_status()
    if not status:
        return _no_data("nas/disks.html")
    disks_list = status.get("disks") or []
    for d in disks_list:
        d["severity"] = data.disk_severity(d)
        d["smart_action"] = data.smart_disk_state(d.get("serial") or "")
    multi_pool = len({d.get("pool") for d in disks_list}) > 1
    return render_template("nas/disks.html", error=None, disks=disks_list,
                           smart=data.smart_test_state(), smart_result_text=data.SMART_RESULT,
                           multi_pool=multi_pool)


@bp.route("/smart-test", methods=["POST"])
def smart_test():
    """Запрос только по серийнику из status.json: без путей, команд и аргументов."""
    serial = (request.form.get("disk") or "").strip()
    test = (request.form.get("test") or "").strip()
    status = data.load_status()
    known = {str(d.get("serial")) for d in (status or {}).get("disks") or []
             if d.get("serial")}
    if not serial or serial not in known:
        flash(_("Неизвестный диск: тест не отправлен."), "error")
        return redirect(url_for("nas.disks"))
    if test not in data.SMART_TESTS:
        flash(_("Недопустимый тип теста."), "error")
        return redirect(url_for("nas.disks"))
    state = data.smart_disk_state(serial)
    if state["pending"]:
        flash(_("Запрос для этого диска уже отправлен, хост его ещё не обработал."), "info")
    elif state["cooldown"] > 0:
        flash(_("Тест для этого диска можно запускать не чаще раза в 6 часов. Подождите {d}.",
                d=formatting.fmt_duration(state["cooldown"], get_lang())), "warning")
    elif data.write_smart_request(serial, test):
        flash(_("Запрос отправлен: {test} SMART-тест диска {disk}. Результат появится "
                "на этой странице после обработки на NAS.",
                test=test, disk=serial), "success")
    else:
        flash(_("Не удалось отправить запрос: папка запросов недоступна для записи."), "error")
    return redirect(url_for("nas.disks"))


@bp.route("/smart-test-all", methods=["POST"])
def smart_test_all():
    """Тест всех дисков: по запросу на каждый диск из status.json, только тип из формы."""
    test = (request.form.get("test") or "").strip()
    if test not in data.SMART_TESTS:
        flash(_("Недопустимый тип теста."), "error")
        return redirect(url_for("nas.disks"))
    status = data.load_status()
    serials = sorted({str(d.get("serial")) for d in (status or {}).get("disks") or []
                      if d.get("serial")})
    if not serials:
        flash(_("Диски не найдены: тест не отправлен."), "error")
        return redirect(url_for("nas.disks"))
    sent, skipped = data.write_smart_request_all(serials, test)
    if sent:
        msg = _("Запрос отправлен: {test} SMART-тест для дисков: {n}.", test=test, n=len(sent))
        if skipped:
            msg += " " + _("Пропущено (запрос уже ждёт или не прошло 6 часов): {n}.", n=len(skipped))
        flash(msg, "success")
    else:
        flash(_("Ни один диск сейчас нельзя тестировать: запрос уже ждёт или не прошло 6 часов."),
              "warning")
    return redirect(url_for("nas.disks"))


@bp.route("/snapshots")
def snapshots():
    status = data.load_status()
    if not status:
        return _no_data("nas/snapshots.html")
    lang = get_lang()
    block = status.get("snapshots") or {}
    rows = [{"name": s.get("name"), "dataset": s.get("dataset"),
             "used": formatting.fmt_size(s.get("used_bytes"), lang),
             "refer": formatting.fmt_size(s.get("refer_bytes"), lang),
             "created": formatting.fmt_datetime(s.get("created_at"), lang)}
            for s in reversed(block.get("items") or [])]
    by_ds = [{"dataset": d.get("dataset"), "count": d.get("count"),
              "used": formatting.fmt_size(d.get("used_bytes"), lang),
              "oldest": formatting.fmt_datetime(d.get("oldest"), lang),
              "newest": formatting.fmt_datetime(d.get("newest"), lang)}
             for d in (block.get("summary") or {}).get("by_dataset") or []]
    datasets = [{"name": d.get("name"), "used": formatting.fmt_size(d.get("used_bytes"), lang),
                 "avail": formatting.fmt_size(d.get("avail_bytes"), lang),
                 "mountpoint": d.get("mountpoint")}
                for d in status.get("datasets") or []]
    return render_template("nas/snapshots.html", error=None, snapshots=rows,
                           by_dataset=by_ds, datasets=datasets)


class PathEscape(Exception):
    """Путь после realpath оказался вне корня шары."""


def _shares_root() -> Path | None:
    root = data.SHARES_ROOT
    if root is None:
        return None
    try:
        return root.resolve(strict=True)
    except OSError:
        return None


def list_shares() -> list[str]:
    """Только настоящие каталоги внутри корня; симлинки наружу не показываем."""
    root = _shares_root()
    if root is None:
        return []
    out: list[str] = []
    try:
        for entry in root.iterdir():
            if entry.is_symlink() or not entry.is_dir():
                continue
            try:
                real = entry.resolve(strict=True)
            except OSError:
                continue
            if real == root or root in real.parents:
                out.append(entry.name)
    except OSError:
        return []
    return sorted(out)


def safe_join(share: str, rel: str) -> tuple[Path, str] | None:
    """Путь внутри шары после realpath.

    None — такой шары нет. PathEscape — попытка выйти за корень (в том числе
    через симлинк): вызывающий код отвечает 403.
    """
    root_shares = _shares_root()
    if root_shares is None or share not in list_shares():
        return None
    try:
        root = (root_shares / share).resolve(strict=True)
        if root == root_shares or root_shares not in root.parents:
            raise PathEscape
        target = (root / str(rel)).resolve(strict=False)
        if target != root and root not in target.parents:
            raise PathEscape
    except (OSError, ValueError, RuntimeError) as exc:
        raise PathEscape from exc
    return target, ("" if target == root else str(target.relative_to(root)).replace("\\", "/"))


@bp.route("/folders")
def folders():
    shares = list_shares()
    share = request.args.get("s") or (shares[0] if shares else "")
    ctx: dict[str, Any] = {"shares": shares, "share": share, "rel": "", "crumbs": [],
                           "entries": [], "truncated": False, "error": None, "denied": False}
    if not shares:
        ctx["error"] = _("Папка {path} недоступна (не подключена в контейнер?).",
                         path=str(data.SHARES_ROOT or ""))
        return render_template("nas/folders.html", **ctx)
    try:
        found = safe_join(share, request.args.get("p", ""))
    except PathEscape:
        abort(403)
    if found is None:
        abort(404)
    target, rel = found
    ctx["rel"] = rel
    acc = []
    for part in [p for p in rel.split("/") if p]:
        acc.append(part)
        ctx["crumbs"].append({"name": part, "p": "/".join(acc)})
    try:
        children = sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError:
        ctx["denied"] = True
        return render_template("nas/folders.html", **ctx)
    except OSError:
        abort(404)
    ctx["truncated"] = len(children) > data.FOLDER_MAX_ENTRIES
    date_fmt = i18n.UNITS[get_lang()]["date"]
    for e in children[:data.FOLDER_MAX_ENTRIES]:
        try:
            st = e.lstat()
            is_dir = e.is_dir() and not e.is_symlink()
        except OSError:
            continue
        ctx["entries"].append({"name": e.name, "is_dir": is_dir,
                               "p": f"{rel}/{e.name}".lstrip("/"),
                               "size": None if is_dir else formatting.fmt_size(st.st_size, get_lang()),
                               "mtime": datetime.fromtimestamp(st.st_mtime).strftime(date_fmt)})
    return render_template("nas/folders.html", **ctx)


@bp.route("/network")
def network():
    status = data.load_status()
    if not status:
        return _no_data("nas/network.html")
    return render_template("nas/network.html", error=None, samba=status.get("samba"))
