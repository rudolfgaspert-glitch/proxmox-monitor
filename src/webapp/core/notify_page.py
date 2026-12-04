"""
Страница «Уведомления» — общая для разделов «Хосты» и «NAS»: канал (ntfy/Telegram),
жёлтые предупреждения и сигнал «монитор жив» одни на весь монитор. В разделе
«Хосты» есть ещё флажки событий хостов (пропал, перезагрузился, гость перезапущен).

Файл настроек — тот же, что у NAS (alerts.json, права 600); если раздела NAS нет,
он лежит в каталоге состояния монитора.
"""
from __future__ import annotations

import re

from flask import flash, redirect, render_template, request, url_for

from . import config, heartbeat, security
from .common import _, get_lang

TG_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,50}$")
HOST_EVENT_KEYS = ("host_offline", "host_reboot", "guest_events")
ENDPOINTS = {
    "hosts": ("hosts.notify_page", "hosts.notify_test", "hosts.notify_tg_find"),
    "nas": ("nas.alerts_page", "nas.alerts_test", "nas.alerts_tg_find"),
}


def cfg_path():
    return config.nas_alerts_file() or (config.state_dir() / "alerts.json")


def _channel():
    from sections.nas import alerts
    return alerts


def _back(section: str):
    return redirect(url_for(ENDPOINTS[section][0]))


def _problems_now(section: str) -> int:
    if section == "nas":
        from sections.nas import data
        return len(data.compute_problems(data.load_status()))
    from sections.hosts import data
    return sum(1 for a in data.compute_alerts(data.load_all()) if not a.get("muted") and not a.get("stale"))


def _tell_settings_changed(old: dict, new: dict) -> None:
    """Сообщить об изменении по СТАРОМУ каналу: выключение уведомлений тоже должно дойти."""
    from . import secnotify
    from .common import client_key
    keys = ("channel", "warnings", "security_events", "ntfy_server", "ntfy_topic", "tg_token", "tg_chat",
            "heartbeat_url", *HOST_EVENT_KEYS)
    changed = [k for k in keys if old.get(k) != new.get(k)]
    if not changed:
        return
    text = str(_("Изменены настройки уведомлений: {what}, адрес {ip}.", what=", ".join(changed), ip=client_key()))
    sent = False
    if old.get("channel") not in (None, "", "off") and old.get("security_events", True):
        sent = secnotify.notify("notify_settings", text, cfg=old)
    if not sent:
        secnotify.notify("notify_settings", text, cfg=new)


def page(section: str):
    alerts = _channel()
    path = cfg_path()
    cfg = alerts.load_config(path)
    if request.method == "POST":
        old_cfg = dict(cfg)
        cfg["security_events"] = request.form.get("security_events") == "1"
        channel = request.form.get("channel", "off")
        cfg["channel"] = channel if channel in ("off", "ntfy", "telegram") else "off"
        cfg["warnings"] = request.form.get("warnings") == "1"
        cfg["lang"] = get_lang()
        if section == "hosts":
            for k in HOST_EVENT_KEYS:
                cfg[k] = request.form.get(k) == "1"
        server = request.form.get("ntfy_server", "").strip().rstrip("/")
        if server:
            # Только https: текст ошибки и README обещают https, http уводил бы
            # тексты тревог открытым текстом (находка аудита 4).
            if not re.match(r"^https://[A-Za-z0-9.\-:]+(/[\w.\-/]*)?$", server):
                flash(_("Адрес сервера ntfy должен начинаться с https://"), "error")
                return _back(section)
            if security.outbound_blocked(server):
                flash(_("Этот адрес сервера ntfy недопустим (loopback, link-local или сам CT)."), "error")
                return _back(section)
            cfg["ntfy_server"] = server
        if request.form.get("new_topic") == "1":
            cfg["ntfy_topic"] = alerts.new_topic()
        token = request.form.get("tg_token", "").strip()
        if token:
            if not TG_TOKEN_RE.match(token):
                flash(_("Это не похоже на токен бота. Он выглядит так: 123456789:AA…, "
                        "его выдаёт @BotFather."), "error")
                return _back(section)
            if token != cfg.get("tg_token"):
                cfg.update(tg_token=token, tg_chat="", tg_chat_name="")
        hb_url = request.form.get("heartbeat_url", "").strip()
        if request.form.get("heartbeat_clear") == "1":
            cfg["heartbeat_url"] = ""
        elif hb_url:
            if not heartbeat.valid_url(hb_url):
                flash(_("Адрес сигнала должен быть https://… без пробелов и параметров "
                        "(например, https://hc-ping.com/<uuid>)."), "error")
                return _back(section)
            cfg["heartbeat_url"] = hb_url
        alerts.save_json(path, cfg)
        _tell_settings_changed(old_cfg, cfg)
        # Сброс памяти о разосланном: после смены настроек текущие проблемы придут заново.
        alerts.save_json(config.state_dir() / "alerts_state.json", {})
        alerts.save_json(config.state_dir() / "host_alerts_state.json", {})
        flash(_("Настройки сохранены."), "success")
        return _back(section)
    topic = cfg.get("ntfy_topic") or ""
    token = cfg.get("tg_token") or ""
    form_ep, test_ep, find_ep = ENDPOINTS[section]
    return render_template("notify.html", cfg=cfg, section=section,
                           form_url=url_for(form_ep), test_url=url_for(test_ep), find_url=url_for(find_ep),
                           ntfy_hint=("…" + topic[-4:]) if topic else "",
                           token_hint=("…" + token[-4:]) if token else "",
                           hb_hint=heartbeat.hint(cfg.get("heartbeat_url") or ""),
                           problems_now=_problems_now(section))


def test(section: str):
    alerts = _channel()
    cfg = alerts.load_config(cfg_path())
    try:
        if section == "nas":
            from sections.nas import data
            title = str(_("NAS Monitor: {host}", host=(data.load_status() or {}).get("host") or "NAS"))
        else:
            title = "Proxmox Monitor"
        alerts.send(cfg, title, str(_("✅ Тестовое сообщение: уведомления работают."))
                    + (f"\n{config.page_url()}" if config.page_url() else ""))
        flash(_("Тестовое сообщение отправлено — проверьте телефон."), "success")
    except alerts.SendError as exc:
        flash(_("Не удалось отправить: {error}", error=str(exc)), "error")
    return _back(section)


def tg_find(section: str):
    alerts = _channel()
    path = cfg_path()
    cfg = alerts.load_config(path)
    if not cfg.get("tg_token"):
        flash(_("Сначала вставьте токен бота и сохраните."), "error")
        return _back(section)
    try:
        found = alerts.telegram_find_chat(cfg["tg_token"])
    except (alerts.SendError, ValueError) as exc:
        flash(_("Не удалось отправить: {error}", error=str(exc)), "error")
        return _back(section)
    if not found:
        flash(_("Бот пока не получил ни одного сообщения. Откройте его в Telegram, "
                "нажмите «Старт» и попробуйте снова."), "warning")
    else:
        cfg["tg_chat"], cfg["tg_chat_name"] = found
        alerts.save_json(path, cfg)
        flash(_("Чат найден: {name}. Теперь нажмите «Отправить тест».", name=found[1]), "success")
    return _back(section)
