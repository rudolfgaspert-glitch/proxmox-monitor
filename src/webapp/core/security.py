"""
Заголовки безопасности, допуск только из частных сетей и лимит ingest.

Веб — только витрина: он не хранит ключей к хостам и ничего на них не
запускает. Слушать порт в интернет нельзя; по умолчанию приложение отвечает
только адресам из app.allowed_networks (частные диапазоны + loopback).
"""
from __future__ import annotations

import ipaddress
import socket
import urllib.request
from urllib.parse import urlsplit

from flask import request

from . import config, tls

MAX_INGEST_BYTES = 1_000_000

CSP = (
    "default-src 'self'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors 'none'; object-src 'none'; "
    "img-src 'self' data:; font-src 'self'; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'"
)


# Если allowed_networks пуст или в нём нет ни одной верной сети — только эти: никогда «разрешить всё».
DEFAULT_NETWORKS = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12",
                    "192.168.0.0/16", "fc00::/7", "fe80::/10")


def _networks():
    out = []
    for item in config.allowed_networks():
        try:
            out.append(ipaddress.ip_network(str(item), strict=False))
        except ValueError:
            continue
    if not out:
        out = [ipaddress.ip_network(n) for n in DEFAULT_NETWORKS]
    return out


def client_allowed(addr: str | None) -> bool:
    """True, если адрес соединения входит в разрешённые сети."""
    networks = _networks()
    try:
        ip = ipaddress.ip_address(str(addr or ""))
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return any(ip in net for net in networks)


def apply_headers(resp):
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if tls.enabled():
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# --- исходящие запросы (ntfy, сигнал «монитор жив») -------------------------
# ntfy владельца стоит в локальной сети, поэтому частные адреса разрешены.
# Закрыты: loopback, link-local (169.254/16 — метаданные облака, fe80::/10),
# 0.0.0.0/8 и собственные адреса этого CT.

def _own_addresses() -> set[str]:
    out: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.add(info[4][0].split("%")[0])
    except OSError:
        pass
    try:  # основной адрес исходящего интерфейса (пакеты не отправляются)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            out.add(sock.getsockname()[0])
    except OSError:
        pass
    return out


def _bad_address(ip: ipaddress._BaseAddress, own: set[str]) -> bool:
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_link_local or ip.is_unspecified
            or (ip.version == 4 and ip in ipaddress.ip_network("0.0.0.0/8"))
            or str(ip) in own)


def outbound_blocked(url: str) -> str | None:
    """None — адрес можно вызывать; иначе короткая причина (без содержимого ответа).
    Имя узла разрешается и проверяются все его адреса; имя, которое не разрешилось,
    пропускается (запрос всё равно не дойдёт)."""
    try:
        host = urlsplit(str(url)).hostname
    except ValueError:
        return "bad url"
    if not host:
        return "bad url"
    own = _own_addresses()
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addrs = [ipaddress.ip_address(i[4][0].split("%")[0])
                     for i in socket.getaddrinfo(host, None)]
        except (OSError, ValueError):
            return None
    for ip in addrs:
        if _bad_address(ip, own):
            return "address not allowed"
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Перенаправление не выполняется: проверенный адрес не подменить ответом сервера."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def open_outbound(req, timeout: float, context=None):
    """urlopen без перенаправлений. Вызывающий сам проверил адрес outbound_blocked()."""
    handlers = [_NoRedirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)  # nosec B310
