#!/usr/bin/env python3
"""
Proxmox Monitor — поиск хостов.

Находит ОДНОВРЕМЕННО:
  * узлы кластера (/etc/pve/corosync.conf + `pvecm nodes`);
  * отдельные Proxmox в своих частных подсетях (TCP 8006 + HTTPS-проба без логина).

Только python3 stdlib. Никаких паролей, SSH и записи на чужие хосты:
единственное, что уходит на чужой адрес, — TCP-соединение и один GET.

Тестовые/лабораторные подмены (окружение):
  PM_DISCOVER_NETS        список CIDR через запятую вместо автоопределения
  PM_DISCOVER_PROBE_CMD   команда-проба: вызывается с IP, код 0 = Proxmox
  PM_DISCOVER_MAX_HOSTS   ограничить число проверяемых адресов
  PM_DISCOVER_COROSYNC    путь к corosync.conf (по умолчанию /etc/pve/corosync.conf)
  PM_NO_PVECM=1           не запускать pvecm
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

PRIVATE = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
MAX_PREFIX = 22          # не больше /22 без явного --scan-net
TIMEOUT = 1.0
MAX_SECONDS = 60.0
MAX_WORKERS = 64


def is_private(net: ipaddress.IPv4Network) -> bool:
    return any(net.subnet_of(p) for p in PRIVATE)


def parse_nets(values: list[str], allow_large: bool = False) -> tuple[list, list[str]]:
    """Разобрать список CIDR. Возвращает (годные к скану, отказы)."""
    good, refused = [], []
    for value in values:
        value = value.strip()
        if not value:
            continue
        try:
            net = ipaddress.ip_network(value, strict=False)
        except ValueError:
            refused.append(f"{value}: not a CIDR")
            continue
        if not is_private(net):
            refused.append(f"{value}: not a private range (10/8, 172.16/12, 192.168/16)")
            continue
        if net.prefixlen < MAX_PREFIX and not allow_large:
            refused.append(f"{value}: too large (max /{MAX_PREFIX}); pass --scan-net {value} "
                           "to scan it explicitly")
            continue
        good.append(net)
    return good, refused


def local_nets() -> list[str]:
    """Частные подсети своих интерфейсов."""
    env = os.environ.get("PM_DISCOVER_NETS")
    if env:
        return [x for x in env.split(",") if x.strip()]
    nets: list[str] = []
    try:
        out = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return nets
    for line in out.splitlines():
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if not m:
            continue
        try:
            net = ipaddress.ip_network(f"{m.group(1)}/{m.group(2)}", strict=False)
        except ValueError:
            continue
        if is_private(net):
            nets.append(str(net))
    # Свернуть одинаковые сети
    return sorted(set(nets))


def parse_corosync(path: str) -> tuple[str | None, list[dict]]:
    """Разобрать corosync.conf: (имя кластера, [{'name','ip'}])."""
    cluster = None
    nodes: list[dict] = []
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return cluster, nodes
    name = re.search(r"cluster_name:\s*(\S+)", text)
    if name:
        cluster = name.group(1)
    current: dict = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(name|ring0_addr|nodeid):\s*(\S+)", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if key == "name":
            if current:
                nodes.append(current)
            current = {"name": value, "ip": ""}
        elif key == "ring0_addr" and current:
            current["ip"] = value
    if current:
        nodes.append(current)
    return cluster, [n for n in nodes if n.get("ip")]


def pvecm_nodes() -> list[dict]:
    """Узлы из `pvecm nodes` (может не быть вне кластера)."""
    if os.environ.get("PM_NO_PVECM") == "1":
        return []
    try:
        out = subprocess.run(["pvecm", "nodes"], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    nodes = []
    for line in out.splitlines():
        m = re.match(r"^\s*\d+\s+\d+\s+(\S+)(?:\s+\((\S+)\))?", line)
        if m:
            nodes.append({"name": m.group(1), "ip": ""})
    return nodes


def probe_https(ip: str) -> dict | None:
    """Один GET на https://ip:8006/ без учётных данных.
    Настоящий Proxmox отвечает 200 на / с <title>pve - Proxmox Virtual Environment</title>.
    /api2/json/version отдаёт 401 без строки 'Proxmox Virtual Environment'.
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((ip, 8006), timeout=TIMEOUT) as raw:
            with ctx.wrap_socket(raw, server_hostname=ip) as tls:
                tls.settimeout(TIMEOUT)
                req = (f"GET / HTTP/1.0\r\nHost: {ip}\r\n"
                       "User-Agent: Proxmox-Monitor-Installer\r\n\r\n")
                tls.sendall(req.encode())
                # Read the whole reply. A single recv() can return only the
                # headers when the body arrives in a later TCP segment, and the
                # <title> we look for lives in the body — that made real hosts
                # come back as "not found". Read until EOF / timeout, capped.
                chunks: list[bytes] = []
                total = 0
                while total < 65536:
                    try:
                        part = tls.recv(8192)
                    except (OSError, ssl.SSLError):
                        break
                    if not part:
                        break
                    chunks.append(part)
                    total += len(part)
                body = b"".join(chunks).decode("latin1", "replace")
    except (OSError, ssl.SSLError):
        return None
    # Проверяем наличие "Proxmox Virtual Environment" в теле ответа
    if "Proxmox Virtual Environment" not in body:
        return None
    # Извлекаем имя узла из <title>ИМЯ - Proxmox Virtual Environment</title>
    name = _name_from_title(body)
    return {"name": name}


def clean_title(value: object, limit: int = 64) -> str:
    """Имя из чужого ответа: только печатные символы (без ESC/управляющих), до 64 знаков."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(text.split())[:limit]


def _name_from(body: str) -> str:
    m = re.search(r'"release"\s*:\s*"([^"]+)"', body)
    return m.group(1) if m else ""

def _name_from_title(body: str) -> str:
    """Extract hostname from <title>HOSTNAME - Proxmox Virtual Environment</title>"""
    m = re.search(r"<title>\s*([^-]+)\s*-\s*Proxmox Virtual Environment\s*</title>", body, re.IGNORECASE)
    if m:
        return clean_title(m.group(1))
    # Fallback: try to get any title content
    m = re.search(r"<title>\s*([^<]+)\s*</title>", body, re.IGNORECASE)
    return clean_title(m.group(1)) if m else ""


def probe_cmd(ip: str) -> dict | None:
    cmd = os.environ.get("PM_DISCOVER_PROBE_CMD", "")
    parts = cmd.split()
    if not parts:
        return None
    try:
        proc = subprocess.run(parts + [ip], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    name = ""
    try:
        data = json.loads(proc.stdout or "{}")
        name = str(data.get("name") or "")
    except (json.JSONDecodeError, AttributeError):
        name = proc.stdout.strip()[:64]
    return {"name": name}


def probe(ip: str) -> dict | None:
    if os.environ.get("PM_DISCOVER_PROBE_CMD"):
        return probe_cmd(ip)
    return probe_https(ip)


def scan(nets: list, deadline: float) -> list[dict]:
    targets: list[str] = []
    for net in nets:
        targets.extend(str(ip) for ip in net.hosts())
    limit = int(os.environ.get("PM_DISCOVER_MAX_HOSTS") or 0)
    if limit > 0:
        targets = targets[:limit]
    found: list[dict] = []
    lock = threading.Lock()

    def check(ip: str) -> None:
        if time.monotonic() > deadline:
            return
        info = probe(ip)
        if info is None:
            return
        with lock:
            found.append({"ip": ip, "name": clean_title(info.get("name", ""))})

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        list(pool.map(check, targets))
    return found


def local_ips() -> set[str]:
    """IP-адреса этого хоста. PM_LOCAL_IP может содержать несколько адресов
    через пробел/запятую — установщик передаёт сюда весь вывод `hostname -I`,
    чтобы свой узел был помечен независимо от порядка интерфейсов."""
    env = os.environ.get("PM_LOCAL_IP", "")
    return {part for part in re.split(r"[\s,]+", env) if part}


def build(nets: list, deadline: float, scan_enabled: bool) -> dict:
    cluster_name, coro_nodes = parse_corosync(
        os.environ.get("PM_DISCOVER_COROSYNC", "/etc/pve/corosync.conf"))
    pve_nodes = pvecm_nodes()

    cluster_ips = {n["ip"]: n["name"] for n in coro_nodes if n.get("ip")}
    # pvecm без адресов: подтянуть адреса из corosync по имени
    for node in pve_nodes:
        if not node.get("ip") and node["name"] in {n["name"] for n in coro_nodes}:
            match = next(n for n in coro_nodes if n["name"] == node["name"])
            node["ip"] = match["ip"]
    for node in pve_nodes:
        if node.get("ip"):
            cluster_ips.setdefault(node["ip"], node["name"])

    scanned = scan(nets, deadline) if scan_enabled else []
    hosts: list[dict] = []
    seen: set[str] = set()

    for ip, node_name in cluster_ips.items():
        hosts.append({"ip": ip, "name": clean_title(node_name), "kind": "cluster",
                      "cluster": cluster_name or "cluster", "connected": False})
        seen.add(ip)
    for item in scanned:
        if item["ip"] in seen:
            continue
        hosts.append({"ip": item["ip"], "name": clean_title(item.get("name", "")),
                      "kind": "standalone", "cluster": None, "connected": False})
        seen.add(item["ip"])

    mine = local_ips()
    for host in hosts:
        if host["ip"] in mine:
            host["connected"] = True

    hosts.sort(key=lambda h: ipaddress.ip_address(h["ip"]))
    return {"version": 1, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "cluster": cluster_name, "hosts": hosts}


def render(report: dict, web_ip: str, code_hint: str) -> None:
    hosts = report["hosts"]
    print("")
    print("Найдены хосты Proxmox (сеть + кластер):")
    if not hosts:
        print("  (ничего не найдено)")
        return
    print(f"  {'адрес':16} {'имя':18} {'тип':18} подключён")
    for h in hosts:
        kind = f"кластер {h['cluster']}" if h["kind"] == "cluster" else "отдельный"
        connected_str = "да (этот хост)" if h["connected"] else "нет"
        print(f"  {h['ip']:16} {(clean_title(h['name']) or '—'):18} {kind:18} {connected_str}")
    # Only hosts that are not this one get the "connect with install.sh agent"
    # command; the local host is already installed.
    missing = [h for h in hosts if not h["connected"]]
    if missing:
        print("")
        print(f"Подключить остальные: {code_hint}")
        for h in missing:
            print(f"  {h['ip']}: install.sh agent --web {web_ip} --code <код из Хосты → Добавить>")


def main() -> int:
    ap = argparse.ArgumentParser(description="Proxmox Monitor discovery")
    ap.add_argument("--scan-net", action="append", default=[], help="CIDR to scan (repeatable)")
    ap.add_argument("--no-scan", action="store_true", help="cluster only, no network scan")
    ap.add_argument("--out", help="write JSON here (0644)")
    ap.add_argument("--web-ip", default="", help="web container IP for the agent command")
    ap.add_argument("--allow-non-private", action="store_true",
                    help="test/lab: accept non-private CIDRs")
    ap.add_argument("--timeout", type=float, default=MAX_SECONDS)
    args = ap.parse_args()

    requested = args.scan_net or local_nets()
    if args.allow_non_private:
        nets, refused = [], []
        for value in requested:
            try:
                nets.append(ipaddress.ip_network(value, strict=False))
            except ValueError:
                refused.append(f"{value}: not a CIDR")
    else:
        # An explicit --scan-net is the owner's decision: it overrides the /22
        # safety limit but the range still has to be private.
        nets, refused = parse_nets(requested, allow_large=bool(args.scan_net))

    for msg in refused:
        print(f"discovery: skipped network {msg}", file=sys.stderr)

    deadline = time.monotonic() + args.timeout
    report = build(nets, deadline, scan_enabled=not args.no_scan)
    report["scanned_networks"] = [str(n) for n in nets]
    report["skipped_networks"] = refused

    if args.out:
        path = args.out
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)

    render(report, args.web_ip or "<IP веба>",
           "Хосты → Добавить (веб) выдаёт одноразовый код")
    return 0 if nets or report["hosts"] else 2


if __name__ == "__main__":
    sys.exit(main())
