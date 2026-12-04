#!/usr/bin/env python3
"""
NAS Monitor — автоопределение: какие пулы смотреть, где Samba и какие у неё шары.

  python3 nas_discover.py          — показать найденное (JSON)
  python3 nas_discover.py --shell  — то же в виде переменных для install.sh

Правила:
  * пулы — все импортированные, кроме системного rpool (его берём, только если других нет);
  * Samba — на самом хосте, если там работает smbd, иначе первый запущенный CT с активным smbd;
  * шары — из `testparm -s`; путь внутри CT переводится в путь на хосте по точкам монтирования mpN.

Любое правило можно переопределить в /etc/nas-monitor/host.env:
  NAS_POOLS="tank backup"   NAS_SMB_CT=300 | host | none
Только чтение: zpool list, pct list/config/exec testparm|systemctl is-active.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

SKIP_SHARES = {"global", "printers", "print$", "homes", "ipc$"}


def run_ok(cmd: list[str], timeout: int = 20) -> str | None:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return p.stdout if p.returncode == 0 else None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


# --------------------------------------------------------------------------
# Пулы
# --------------------------------------------------------------------------

def choose_pools(names: list[str]) -> list[str]:
    data = [n for n in names if n != "rpool"]
    return data or names


def discover_pools() -> list[str]:
    env = os.environ.get("NAS_POOLS", "").split()
    if env:
        return env
    out = run_ok(["zpool", "list", "-H", "-o", "name"]) or ""
    return choose_pools([l.strip() for l in out.splitlines() if l.strip()])


# --------------------------------------------------------------------------
# Samba
# --------------------------------------------------------------------------

def _yes(v: str) -> bool:
    return v.strip().lower() in ("yes", "true", "1")


def _users(v: str | None) -> list[str]:
    return [u for u in re.split(r"[\s,]+", v or "") if u]


def share_access(params: dict[str, str]) -> dict:
    """Кто и как может зайти на шару (по параметрам smb.conf; testparm -s не печатает значения по умолчанию)."""
    read_only = True  # по умолчанию в Samba шара только для чтения
    if "read only" in params:
        read_only = _yes(params["read only"])
    for k in ("writeable", "writable", "write ok"):
        if k in params:
            read_only = not _yes(params[k])
    return {
        "valid_users": _users(params.get("valid users")),      # пусто — любой аккаунт Samba
        "invalid_users": _users(params.get("invalid users")),
        "write_list": _users(params.get("write list")),
        "read_list": _users(params.get("read list")),
        "read_only": read_only,
        "guest_ok": _yes(params.get("guest ok", params.get("public", "no"))),
        "force_user": params.get("force user") or None,
    }


def parse_testparm(text: str) -> list[dict]:
    """[имя] + path и права из вывода `testparm -s`."""
    shares, current = [], None
    for line in text.splitlines():
        s = line.strip()
        m = re.fullmatch(r"\[(.+)\]", s)
        if m:
            current = None
            if m.group(1).lower() not in SKIP_SHARES:
                current = {"name": m.group(1), "params": {}}
                shares.append(current)
            continue
        m = re.match(r"([\w :$]+?)\s*=\s*(.*)$", s)
        if m and current is not None:
            current["params"][m.group(1).strip().lower()] = m.group(2).strip()
    out = []
    for sh in shares:
        if sh["params"].get("path"):
            out.append({"name": sh["name"], "path": sh["params"]["path"], "access": share_access(sh["params"])})
    return out


def parse_ct_mounts(config_text: str) -> list[tuple[str, str]]:
    """mpN: /host/path,mp=/ct/path,... → [(host, ct)], только bind-монтирования каталогов хоста."""
    res = []
    for line in config_text.splitlines():
        m = re.match(r"^mp\d+:\s*([^,]+),(.*)$", line.strip())
        if not m or not m.group(1).startswith("/"):
            continue
        opts = dict(o.split("=", 1) for o in m.group(2).split(",") if "=" in o)
        if opts.get("mp"):
            res.append((m.group(1), opts["mp"].rstrip("/") or "/"))
    return res


def ct_path_to_host(path: str, mounts: list[tuple[str, str]]) -> str | None:
    """Самая длинная подходящая точка монтирования."""
    best = None
    for host, ct in mounts:
        if path == ct or path.startswith(ct.rstrip("/") + "/"):
            if best is None or len(ct) > len(best[1]):
                best = (host, ct)
    if best is None:
        return None
    # находка №9: путь из CT может содержать «..» (владелец шары в smb.conf) —
    # нормализуем и проверяем, что результат остался внутри смонтированного
    # каталога хоста, иначе считаем путь непрозрачным (None)
    host_root = best[0].rstrip("/")
    result = os.path.normpath(host_root + path[len(best[1]):])
    if result != host_root and not result.startswith(host_root + os.sep):
        return None
    return result


def running_cts() -> list[str]:
    out = run_ok(["pct", "list"]) or ""
    ids = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "running":
            ids.append(parts[0])
    return ids


def smbd_active(ct: str | None) -> bool:
    cmd = ["systemctl", "is-active", "smbd"]
    if ct:
        cmd = ["pct", "exec", ct, "--"] + cmd
    return (run_ok(cmd, timeout=10) or "").strip() == "active"


def discover_samba() -> dict | None:
    env = os.environ.get("NAS_SMB_CT", "").strip()
    if env.lower() == "none":
        return None
    if env.lower() == "host":
        where: str | None = "host"
    elif env:
        where = env
    elif smbd_active(None):
        where = "host"
    else:
        where = next((ct for ct in running_cts() if smbd_active(ct)), None)
    if where is None:
        return None

    if where == "host":
        tp = run_ok(["testparm", "-s"]) or ""
        mounts = None
    else:
        tp = run_ok(["pct", "exec", where, "--", "testparm", "-s"], timeout=30) or ""
        mounts = parse_ct_mounts(run_ok(["pct", "config", where]) or "")
    shares = []
    for s in parse_testparm(tp):
        host_path = s["path"] if mounts is None else ct_path_to_host(s["path"], mounts)
        shares.append({"name": s["name"], "path": s["path"], "host_path": host_path,
                       "exists": bool(host_path) and Path(host_path).is_dir(), "access": s["access"]})
    return {"where": where, "ct": None if where == "host" else where, "shares": shares}


def discover() -> dict:
    return {"pools": discover_pools(), "samba": discover_samba()}


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "share"


def main(argv: list[str]) -> int:
    d = discover()
    if "--shell" in argv:
        smb = d["samba"] or {}
        print(f"POOLS={shlex.quote(' '.join(d['pools']))}")
        print(f"SMB_WHERE={shlex.quote(smb.get('where') or '')}")
        lines = [f"{safe_name(s['name'])}={s['host_path']}" for s in smb.get("shares", []) if s["exists"]]
        print(f"SHARES={shlex.quote(chr(10).join(lines))}")
        return 0
    json.dump(d, sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
