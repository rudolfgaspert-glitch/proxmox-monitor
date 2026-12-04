"""
Сигнал «монитор жив» (dead man's switch) во внешнюю службу:
healthchecks.io, Uptime Kuma (push), Cronitor и похожие.

Таймер check-alerts раз в 5 минут:
  1) проверяет, что веб отвечает на http://127.0.0.1:<порт>/health;
  2) проверяет, что хоть один хост прислал свежие данные;
  3) только тогда делает GET на адрес сигнала.
Если веб, CT или основной хост упали — сигнала нет, и внешняя служба сама
присылает тревогу. Наружу уходит только пустой GET, никаких данных лаборатории.
"""
from __future__ import annotations

import os
import re
import ssl
import urllib.error
import urllib.request

from . import security

URL_RE = re.compile(r"^https://[A-Za-z0-9.\-]+(:\d{1,5})?/[A-Za-z0-9._~/\-]{1,200}$")
TIMEOUT = 10


def valid_url(url: str) -> bool:
    """URL должен быть https и без сегментов «..»/«.» в пути (находка аудита 6):
    '.' и '/' разрешены регуляркой, и https://x/a/../b проходил бы как «чистый путь».
    """
    url = url or ""
    if not URL_RE.match(url):
        return False
    path = url.split("/", 3)
    tail = path[3] if len(path) > 3 else ""
    if any(seg in ("..", ".") for seg in tail.split("/")):
        return False
    return True


def hint(url: str) -> str:
    """Показываем только хост и последние 4 символа: адрес — это секрет."""
    if not url:
        return ""
    host = url.split("/")[2] if url.count("/") >= 3 else ""
    return f"{host}/…{url[-4:]}"


def _get(url: str) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "proxmox-monitor-heartbeat/1"})
    ctx = None
    if url.startswith("https://127.0.0.1:"):
        # Свой же веб на loopback: сертификат самоподписанный, проверяем только «жив».
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    with security.open_outbound(req, TIMEOUT, ctx) as r:  # https по URL_RE или свой loopback; без перенаправлений
        r.read(512)
        return r.status


def web_alive(port: str | None = None, get=_get) -> bool:
    port = port or os.environ.get("PROXMOX_MONITOR_PORT") or "8090"
    if not port.isdigit():
        return False
    scheme = "https" if os.environ.get("PROXMOX_MONITOR_TLS") == "1" else "http"
    try:
        return 200 <= get(f"{scheme}://127.0.0.1:{port}/health") < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def ping(cfg: dict, data_fresh: bool, get=_get, port: str | None = None) -> str:
    """→ 'off' | 'sent' | 'web_down' | 'no_data' | 'error: …'."""
    url = cfg.get("heartbeat_url") or ""
    if not url or not valid_url(url):
        return "off"
    if not web_alive(port, get):
        return "web_down"
    if not data_fresh:
        return "no_data"
    if security.outbound_blocked(url):
        return "error: address not allowed"
    try:
        code = get(url)
        return "sent" if 200 <= code < 300 else f"error: HTTP {code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return f"error: {getattr(exc, 'reason', exc)}"
