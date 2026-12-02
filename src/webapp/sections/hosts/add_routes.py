"""
Страница «Хосты → Добавить хост»: выдаёт одноразовый код привязки на 10 минут.

Сам код показывается один раз; в реестре хранится только его хеш. Агент на
хосте обменивает код на токен через POST /api/bind и дальше шлёт status.json
на POST /api/ingest. Веб на хост ничего не отправляет.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from flask import flash, redirect, render_template, request, url_for

from core import config, hostreg, tls
from core.common import _

from . import data
from .blueprint import bp

# install.sh writes the discovery result on the host; it reaches the CT through
# the existing read-only /srv/local-var mount. The web only ever reads it.
DISCOVERED_PATH = Path(os.environ.get("PROXMOX_MONITOR_DISCOVERED")
                       or "/srv/local-var/discovered.json")


def _api_base() -> str:
    return (config.page_url() or request.url_root).rstrip("/")


def load_discovered() -> list[dict]:
    try:
        data = json.loads(DISCOVERED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    hosts = data.get("hosts") if isinstance(data, dict) else None
    if not isinstance(hosts, list):
        return []
    return [h for h in hosts if isinstance(h, dict) and h.get("ip")]


_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def parse_private_ip(raw: str) -> str | None:
    """Строгий частный IPv4 или None. Только ipaddress: никаких регулярок и разбора вручную."""
    try:
        ip = ipaddress.IPv4Address((raw or "").strip())
    except ValueError:
        return None
    return str(ip) if any(ip in net for net in _PRIVATE_NETS) else None


IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def _ignored_path() -> Path:
    return config.state_dir() / "discovered_ignored.json"


def ignored_ips() -> set[str]:
    return {str(ip) for ip in (hostreg._read(_ignored_path()).get("ips") or [])}


def suggest_title(name: str, ip: str) -> str:
    """Название для кода привязки: «pve-199». Имя узла Proxmox часто одно и то же
    («pve») на всех хостах, поэтому добавляем последний октет адреса."""
    base = re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-") or "pve"
    return f"{base}-{ip.rsplit('.', 1)[-1]}" if IP_RE.match(ip) else base


def unconnected_discovered(known: list[dict]) -> list[dict]:
    """Найденные в сети хосты, которых ещё нет в списке подключённых и не скрытые."""
    known_ips = {str(h.get("ip") or "") for h in known}
    known_titles = {str(h.get("title") or "").lower() for h in known}
    hidden = ignored_ips()
    out = []
    for host in load_discovered():
        ip = str(host.get("ip") or "")
        name = str(host.get("name") or "")
        if host.get("connected") or ip in known_ips or ip in hidden \
                or (name and name.lower() in known_titles):
            continue
        out.append({"ip": ip, "ip_ok": parse_private_ip(ip) == ip, "name": name,
                    "title": suggest_title(name, ip),
                    "kind": "cluster" if host.get("kind") == "cluster" else "standalone",
                    "cluster": str(host.get("cluster") or "")})
    return out


@bp.route("/discovered/hide", methods=["POST"])
def discovered_hide():
    ip = request.form.get("ip", "").strip()
    if IP_RE.match(ip):
        with hostreg.file_lock():
            ips = sorted(ignored_ips() | {ip})[-256:]
            hostreg._write(_ignored_path(), {"ips": ips})
        flash(_("Хост {ip} скрыт из найденных.", ip=ip), "info")
    return redirect(url_for("hosts.hosts"))


@bp.route("/add", methods=["GET", "POST"])
def add():
    error = None
    created = None
    if request.method == "POST":
        title = request.form.get("title", "").strip()[:64]
        raw_ip = request.form.get("ip", "").strip()[:64]
        ip = parse_private_ip(raw_ip) if raw_ip else ""
        if raw_ip and not ip:
            error = _("Неверный IP: нужен частный IPv4-адрес (10.x.x.x, 172.16-31.x.x или 192.168.x.x).")
        elif not title and ip:
            found = next((h for h in load_discovered() if str(h.get("ip")) == ip), None)
            if found:
                title = suggest_title(str(found.get("name") or ""), ip)[:64]
        if error:
            pass
        elif not title:
            error = _("Укажите название хоста.")
        else:
            try:
                key = hostreg.make_key(title)
                code, expires = hostreg.create_bind_code(key, title, ip)
                created = {
                    "key": key,
                    "title": title,
                    "ip": ip,
                    "code": code,
                    "expires_at": datetime.fromtimestamp(expires, timezone.utc),
                }
            except hostreg.BindError as exc:
                error = exc.message
    known = data.host_configs()
    host = (request.host or "").rsplit(":", 1)
    return render_template("hosts/add.html", created=created, error=error,
                           prefill=request.args.get("title", "")[:64],
                           hosts=known, pending=[p for p in hostreg.pending_codes() if not hostreg.host_exists(p["key"])], api_base=_api_base(),
                           web_ip=host[0] if re.match(r"^[0-9.]+$", host[0]) else "<IP>",
                           web_port=host[1] if len(host) == 2 and host[1].isdigit() else "8090",
                           tls_fp=tls.fingerprint() if tls.enabled() else "",
                           discovered=unconnected_discovered(known))


@bp.route("/add/cancel", methods=["POST"])
def add_cancel():
    flash(_("Код привязки не сохранён."), "info")
    return redirect(url_for("hosts.hosts"))
