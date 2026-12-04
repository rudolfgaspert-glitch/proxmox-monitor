#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Снимки CT/ВМ по заданию из веба: создать или удалить. Выполняется на хосте от root.

Включается только владельцем: установщик с флагом --allow-snapshots создаёт метку
/etc/proxmox-monitor/allow-snapshots (root, 0600). Без метки любое задание
отклоняется.

Задание — только данные, команду собирает этот файл:
    {"task": "<16 hex>", "action": "create"|"delete",
     "type": "lxc"|"qemu", "vmid": <int>, "name": "pm-YYYYMMDD-HHMMSS"}
  * create: имя снимка задаёт хост (pm-<время>), поле name игнорируется;
  * delete: только снимки с именем pm-YYYYMMDD-HHMMSS (PM_SNAP_RE), и только если
    они есть в конфиге гостя; любое другое имя отклоняется и пишется в журнал;
  * гость должен существовать на этом хосте (конфиг в /etc/pve);
  * не больше MAX_PER_HOUR заданий в час, одно задание — одна команда, без shell.

Откуда приходят задания:
  * агент (хосты, привязанные к вебу): ответ /api/ingest → run_tasks();
  * хост с вебом: файлы snap-<16 hex>.json в папке запросов → --requests-dir.
Итог каждого задания пишется в snap-results.json (его отдаёт сборщик) и в журнал.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess  # nosec B404 — только фиксированные argv без shell
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALLOW_MARK = "/etc/proxmox-monitor/allow-snapshots"
RESULTS_PATH = "/var/lib/proxmox-monitor/snap-results.json"
STATE_PATH = "/var/lib/proxmox-monitor/snap-state.json"
ACTIONS_LOG = "/var/log/proxmox-monitor/actions.log"
MAX_PER_HOUR = 6
MAX_TASKS_AT_ONCE = 2
CMD_TIMEOUT = 900
MAX_REQUEST_BYTES = 512

TASK_RE = re.compile(r"^[0-9a-f]{16}$")
PM_SNAP_RE = re.compile(r"^pm-\d{8}-\d{6}$")
# Имя снимка Proxmox (pve-configid): буква, затем буквы/цифры/_/-, до 40 символов.
# Ни пробелов, ни ведущего «-»: в argv оно не превратится в ключ команды.
SNAP_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,39}$")
PROTECTED_SNAPS = {"vzdump", "current"}
REQ_FILE_RE = re.compile(r"^snap-([0-9a-f]{16})\.json$")
KEYS = {"task", "action", "type", "vmid", "name"}


def allowed(mark: str = ALLOW_MARK) -> bool:
    """Метка есть, принадлежит root и не доступна на запись другим."""
    try:
        st = os.lstat(mark)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (st.st_mode & 0o022)


def _conf_path(gtype: str, vmid: int) -> str:
    return f"/etc/pve/lxc/{vmid}.conf" if gtype == "lxc" else f"/etc/pve/qemu-server/{vmid}.conf"


def _snap_names(conf_text: str) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^\[([^\]]+)\]\s*$", conf_text, re.M)}


def _is_locked(conf_text: str) -> bool:
    """В основной части конфига есть «lock:» (backup, snapshot, migrate…)."""
    for line in conf_text.splitlines():
        line = line.strip()
        if line.startswith("["):
            return False
        if line.startswith("lock:"):
            return True
    return False


def validate(task: Any, read=None) -> tuple[dict | None, str]:
    """→ (проверенное задание, '') или (None, причина)."""
    read = read or (lambda p: Path(p).read_text(encoding="utf-8"))
    if not isinstance(task, dict) or set(task) - KEYS or not {"task", "action", "type", "vmid"} <= set(task):
        return None, "invalid"
    tid, action, gtype, vmid = task["task"], task["action"], task["type"], task["vmid"]
    if not isinstance(tid, str) or not TASK_RE.match(tid):
        return None, "invalid"
    if action not in ("create", "delete") or gtype not in ("lxc", "qemu"):
        return None, "invalid"
    if isinstance(vmid, bool) or not isinstance(vmid, int) or not 100 <= vmid <= 999999999:
        return None, "invalid"
    try:
        conf = read(_conf_path(gtype, vmid))
    except (OSError, UnicodeError):
        return None, "unknown_guest"
    if _is_locked(conf):
        return None, "locked"  # идёт копия/снимок/миграция — не мешаем Proxmox
    clean = {"task": tid, "action": action, "type": gtype, "vmid": vmid}
    if action == "delete":
        name = task.get("name")
        if not isinstance(name, str) or not SNAP_NAME_RE.match(name):
            return None, "invalid"
        if name in PROTECTED_SNAPS:
            return None, "protected_snapshot"
        if not PM_SNAP_RE.match(name):
            return None, "not_pm_snapshot"  # чужие/ручные снимки веб удалять не может
        if name not in _snap_names(conf):
            return None, "no_such_snapshot"
        clean["name"] = name
    else:
        clean["name"] = "pm-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    return clean, ""


def build_cmd(task: dict) -> list[str]:
    tool = "pct" if task["type"] == "lxc" else "qm"
    if task["action"] == "create":
        return [tool, "snapshot", str(task["vmid"]), task["name"],
                "--description", "Proxmox Monitor"]
    return [tool, "delsnapshot", str(task["vmid"]), task["name"]]


def _load(path: str, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path: str, data) -> None:
    # находка №5: сериализация записи через flock — параллельные процессы
    # (path-юнит и agent_sender) не затирают счётчики друг друга
    import fcntl

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lock_path = p.with_name(p.name + ".lock")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-snap-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    finally:
        os.close(lock_fd)


def _record(result: dict, results_path: str, log_path: str) -> None:
    items = _load(results_path, [])
    items = [r for r in items if isinstance(r, dict)][-19:] + [result]
    _save(results_path, items)
    try:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{result['ts']} snapshot {result['action']} {result['type']} "
                     f"{result['vmid']} {result.get('name', '')}: "
                     f"{'ok' if result['ok'] else result['msg']}\n")
    except OSError:
        pass


def run_tasks(tasks: Any, *, runner=None, read=None, now: float | None = None,
              mark: str = ALLOW_MARK, results_path: str = RESULTS_PATH,
              state_path: str = STATE_PATH, log_path: str = ACTIONS_LOG) -> list[dict]:
    """Выполнить задания (уже разобранный JSON). Возвращает записанные итоги."""
    if not isinstance(tasks, list) or not tasks:
        return []
    now = now or time.time()
    ts = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
    done: list[dict] = []
    if not allowed(mark):
        return done  # снимки на этом хосте выключены: задания молча игнорируются
    runner = runner or (lambda argv: subprocess.run(  # nosec B603
        argv, capture_output=True, text=True, timeout=CMD_TIMEOUT))
    state = _load(state_path, {})
    recent = [t for t in (state.get("recent") or []) if isinstance(t, (int, float)) and now - t < 3600]
    seen = [t for t in (state.get("seen") or []) if isinstance(t, str)][-200:]
    for raw in tasks[:MAX_TASKS_AT_ONCE]:
        task, why = validate(raw, read)
        tid = raw.get("task") if isinstance(raw, dict) and isinstance(raw.get("task"), str) and TASK_RE.match(raw["task"]) else ""
        if tid and tid in seen:
            continue  # повтор того же задания не выполняем
        base = {"task": tid, "ts": ts,
                "action": raw.get("action") if isinstance(raw, dict) and raw.get("action") in ("create", "delete") else "?",
                "type": raw.get("type") if isinstance(raw, dict) and raw.get("type") in ("lxc", "qemu") else "?",
                "vmid": raw.get("vmid") if isinstance(raw, dict) and isinstance(raw.get("vmid"), int) and not isinstance(raw.get("vmid"), bool) else 0}
        if task is None:
            result = {**base, "ok": False, "msg": why}
        elif len(recent) >= MAX_PER_HOUR:
            result = {**base, "name": task["name"], "ok": False, "msg": "rate_limited"}
        else:
            recent.append(now)
            try:
                res = runner(build_cmd(task))
                ok = res.returncode == 0
                msg = "" if ok else "".join(ch for ch in (res.stderr or res.stdout or "error").strip()
                                            if ch.isprintable())[:200]
            except subprocess.TimeoutExpired:
                ok, msg = False, "timeout"
            except OSError as exc:
                # находка №12: тот же фильтр печатаемых символов, что и выше,
                # иначе str(exc) с \n подделывает вторую строку actions.log
                ok, msg = False, "".join(ch for ch in str(exc) if ch.isprintable())[:200]
            result = {**base, "name": task["name"], "ok": ok, "msg": msg}
        if tid:
            seen.append(tid)
        _record(result, results_path, log_path)
        done.append(result)
    _save(state_path, {"recent": recent, "seen": seen[-200:]})
    return done


def _log_skip(msg: str, log_path: str = ACTIONS_LOG) -> None:
    try:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} snapshot request skipped: {msg}\n")
    except OSError:
        pass


def _discard(path: str) -> None:
    """Убрать запись из папки запросов, чтобы path-юнит не срабатывал снова."""
    try:
        os.unlink(path)
        return
    except OSError:
        pass
    try:  # каталог (в т.ч. непустой): переименовать так, чтобы snap-* его не видел
        os.rename(path, os.path.join(os.path.dirname(path), f".rejected-{os.path.basename(path)}-{int(time.time())}"))
    except OSError:
        pass


def read_request_dir(directory: str) -> list[Any]:
    """Забрать snap-*.json из папки запросов (хост с вебом). Файлы удаляются всегда."""
    tasks: list[Any] = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return tasks
    for name in names:
        if not name.startswith("snap-"):
            continue
        path = os.path.join(directory, name)
        m = REQ_FILE_RE.match(name)
        try:
            if m:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        _log_skip(f"{name}: not a regular file")
                    elif st.st_nlink != 1:
                        # находка №6: hardlink = второй экземпляр того же запроса;
                        # O_NOFOLLOW проверяет только последний компонент пути
                        _log_skip(f"{name}: hard link (nlink={st.st_nlink})")
                    elif st.st_size <= MAX_REQUEST_BYTES:
                        data = json.loads(os.read(fd, MAX_REQUEST_BYTES + 1).decode("utf-8"))
                        if isinstance(data, dict) and data.get("task") == m.group(1):
                            tasks.append(data)
                finally:
                    os.close(fd)
        except (OSError, ValueError, UnicodeError):
            pass
        finally:
            _discard(path)
    return tasks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Proxmox Monitor: снимки по заданию из веба")
    ap.add_argument("--requests-dir", required=True)
    args = ap.parse_args(argv)
    tasks = read_request_dir(args.requests_dir)
    for r in run_tasks(tasks):
        print(f"snapshot {r['action']} {r['type']} {r['vmid']}: {'ok' if r['ok'] else r['msg']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
