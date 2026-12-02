"""
Уведомления по тревогам хостов (тот же канал ntfy/Telegram, что у NAS).

Вызывается таймером `run.py check-alerts` раз в 5 минут. Хосты в режиме
обслуживания не шлют ничего. Та же логика, что у NAS: новое → сообщение,
ушло → «исправлено», красное сутки → напоминание.

Плюс разовые события (каждое включается в настройках):
  host_offline — хост перестал присылать данные (красная тревога до возврата);
  host_reboot  — у хоста уменьшился uptime: он перезагрузился;
  guest_events — гость остановлен, запущен или перезапущен (по статусу и
                 времени запуска главного процесса из сборщика).
"""
from __future__ import annotations

import html
import sys
import time

from core import config
from core.common import _, pop_lang, push_lang
from sections.nas import alerts as channel

from . import backup_events, data, extras
from .flags import FLAG_STATE

# Перезапуск: время запуска сдвинулось больше чем на столько секунд (округление тиков).
START_JITTER = 5
# «Нет данных» — только если хост молчит дольше 15 минут: сборщик бывает занят
# (снимки, тяжёлые замеры), а обычная перезагрузка хоста короче и придёт событием.
OFFLINE_SECONDS = 15 * 60


def config_path():
    return config.nas_alerts_file() or (config.state_dir() / "alerts.json")


def _plain(m) -> str:
    return html.unescape(str(m))


def _guest_label(g: dict) -> str:
    return f"{g.get('id')} {g.get('name') or ''}".strip()


def host_events(hosts: dict, prev: dict, cfg: dict) -> tuple[list[str], dict]:
    """Разовые события между прошлой и текущей проверкой. → (строки, новое состояние).

    prev/новое состояние: {host_key: {"collected_at", "uptime_s", "guests": {"lxc:101":
    {"status", "started"}}}}. Хост без новых данных не меняет запомненное состояние,
    поэтому события не теряются и не повторяются. Режим обслуживания глушит события."""
    lines: list[str] = []
    state: dict = {}
    for cfg_h in data.host_configs():
        key = cfg_h["key"]
        st = hosts.get(key)
        old = prev.get(key) or {}
        if not st or st.get("collected_at") == old.get("collected_at"):
            if old:
                state[key] = old
            continue
        name = data._host_name(key, st)
        cur = {"collected_at": st.get("collected_at"), "uptime_s": st.get("uptime_s"), "guests": {}}
        for g in st.get("inventory") or []:
            cur["guests"][f"{g.get('type')}:{g.get('id')}"] = {
                "status": g.get("status"), "started": g.get("started"), "label": _guest_label(g)}
        state[key] = cur
        if not old or extras.maintenance_until(key) is not None:
            continue  # первый замер — сравнивать не с чем; обслуживание — молчим
        up_old, up_new = old.get("uptime_s"), cur.get("uptime_s")
        rebooted = isinstance(up_old, (int, float)) and isinstance(up_new, (int, float)) and up_new < up_old
        if rebooted and cfg.get("host_reboot", True):
            lines.append("🔄 " + _plain(_("Хост {host} перезагрузился: работает {d}.", host=name, d=_dur(up_new))))
        if not cfg.get("guest_events", True) or rebooted:
            continue  # после перезагрузки хоста все гости запущены заново — не засоряем
        for gk, g in cur["guests"].items():
            o = (old.get("guests") or {}).get(gk)
            if not o:
                continue
            label = f"{g['label']} @{name}"
            if o.get("status") == "running" and g.get("status") != "running":
                lines.append("⏹ " + _plain(_("Гость {g} остановлен.", g=label)))
            elif o.get("status") != "running" and g.get("status") == "running":
                lines.append("▶ " + _plain(_("Гость {g} запущен.", g=label)))
            elif (g.get("status") == "running" and isinstance(o.get("started"), (int, float))
                  and isinstance(g.get("started"), (int, float))
                  and g["started"] - o["started"] > START_JITTER):
                lines.append("🔄 " + _plain(_("Гость {g} перезапущен.", g=label)))
    return lines, state


def discovered_events(prev: dict, cfg: dict) -> tuple[list[str], dict]:
    """Новый хост Proxmox в сети, ещё не привязанный и не скрытый, — одно сообщение
    на адрес. Состояние: {"ips": [...]} — о ком уже сообщили. Хост, который потом
    привязали или скрыли, из состояния уходит, а при повторном появлении — снова новость."""
    from .add_routes import unconnected_discovered
    found = unconnected_discovered(data.host_configs())
    told = set((prev or {}).get("ips") or [])
    lines = []
    if cfg.get("host_discovered", True):
        base = (config.page_url() or "").rstrip("/")
        for d in found:
            if d["ip"] in told:
                continue
            url = f"{base}/hosts/add?title={d['title']}" if base else "Хосты → Добавить"
            lines.append("🆕 " + _plain(_("Найден новый хост Proxmox {name} ({ip}). Привязать: {url}",
                                         name=d["name"] or "—", ip=d["ip"], url=url)))
    return lines, {"ips": sorted(d["ip"] for d in found)}


def _dur(seconds) -> str:
    from core import formatting
    from core.common import get_lang
    return formatting.fmt_duration(int(seconds or 0), get_lang())


def _hold_stale(hosts: dict, old_state: dict, to_send: list, resolved: list, new_state: dict):
    """Хост с устаревшими данными: его прежние тревоги не «исправлены» и не шлются заново —
    записи состояния остаются как были (кроме «нет данных», она живёт своей жизнью)."""
    held = set()
    for cfg_h in data.host_configs():
        key = cfg_h["key"]
        st = hosts.get(key)
        if st and data.is_stale(st) and extras.maintenance_until(key) is None:
            held.add(key)
    if not held:
        return to_send, resolved, new_state

    def is_held(k: str) -> bool:
        host, _sep, rest = k.partition("|")
        return host in held and rest != "offline"

    old_active = old_state.get("active") or {}
    active = dict(new_state.get("active") or {})
    for k, v in old_active.items():
        if is_held(k):
            active[k] = v
    resolved = [r for r in resolved if not is_held(r["key"])]
    return to_send, resolved, {**new_state, "active": active}


def run_host_alert_check(now: float | None = None, http=None) -> int:
    try:  # история сбоев копий для «События» ведётся и при выключенных уведомлениях
        backup_events.track(data.load_all())
    except OSError as exc:
        print(f"backup events: {exc}", file=sys.stderr)
    cfg = channel.load_config(config_path())
    if cfg.get("channel") == "off":
        return 0
    push_lang(cfg.get("lang") or "ru")
    try:
        hosts = data.load_all()
        items = []
        for a in data.compute_alerts(hosts):
            if a.get("muted") or a.get("stale"):
                continue
            text = f"{_plain(_(FLAG_STATE.get(a['flag'], a['flag'])))}: {a['object']} @{a['host']}"
            ident = a.get("key_object") or a["object"]  # стабильная часть: без меняющихся %, дней, скорости
            items.append({"key": f"{a['host_key']}|{a['flag']}|{ident}",
                          "level": "danger" if a["severity"] == "danger" else "warning",
                          "event": False, "rendered": text})
        if cfg.get("host_offline", True):
            # Хост, который уже присылал данные, а теперь молчит, — красная тревога до возврата.
            for cfg_h in data.host_configs():
                key = cfg_h["key"]
                st = hosts.get(key)
                age = data.age_seconds(st.get("collected_at")) if st else None
                if st and (age is None or age > OFFLINE_SECONDS) and extras.maintenance_until(key) is None:
                    items.append({"key": f"{key}|offline", "level": "danger", "event": False,
                                  "rendered": _plain(_("Нет данных от хоста {host}", host=data._host_name(key, st)))})
        state_path = config.state_dir() / "host_alerts_state.json"
        state = channel.load_json(state_path, {})
        to_send, resolved, new_state = channel.plan(items, state, cfg, now or time.time())
        to_send, resolved, new_state = _hold_stale(hosts, state, to_send, resolved, new_state)
        ev_path = config.state_dir() / "host_events_state.json"
        events, ev_state = host_events(hosts, channel.load_json(ev_path, {}), cfg)
        disc_path = config.state_dir() / "discovered_notified.json"
        disc_lines, disc_state = discovered_events(channel.load_json(disc_path, {}), cfg)
        events.extend(disc_lines)
        if to_send or resolved or events:
            lines = []
            for p in to_send:
                mark = "🔴" if p["level"] == "danger" else "🟡"
                lines.append(f"{mark} {p['rendered']}" + (f" {_plain(_('(напоминание)'))}" if p.get("repeat") else ""))
            lines.extend(events)
            for r in resolved:
                lines.append("✅ " + _plain(_("Исправлено: {text}", text=r["rendered"])))
            if config.page_url():
                lines.append(config.page_url())
            channel.send(cfg, "Proxmox Monitor", "\n".join(lines),
                         any(p["level"] == "danger" for p in to_send), **({"http": http} if http else {}))
        channel.save_json(state_path, new_state)
        channel.save_json(ev_path, ev_state)
        channel.save_json(disc_path, disc_state)
        return 0
    except channel.SendError as exc:
        print(f"host alert send failed: {exc}", file=sys.stderr)
        return 1
    finally:
        pop_lang()
