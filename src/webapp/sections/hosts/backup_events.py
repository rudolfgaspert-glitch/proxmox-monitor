"""
История сбоев резервного копирования для страницы «События».

Сборщик на хосте показывает сбой vzdump 48 часов и убирает его, как только
по тому же гостю (или по всему заданию) прошёл успешный запуск. Сторож
(actions.log) сбои копий не пишет, поэтому веб ведёт свою историю: при каждой
проверке сравнивает список status.backups.failed с прошлым и записывает

  failed  — новый сбой;
  cleared — сбой исчез раньше срока: следующий запуск успешен;
  expired — сбой исчез по возрасту (≥47 ч), успешного запуска никто не подтвердил.

Состояние — state_dir/backup_events.json (600): {host_key: {"open": {...}, "log": [...]}}.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from core import config, hostreg
from core.timeutil import parse_dt

STATE_FILE = "backup_events.json"
MAX_LOG = 100          # записей на хост
MAX_OPEN = 40
EXPIRE_HOURS = 47      # сборщик держит сбой 48 ч


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fid(f: dict) -> str:
    return f"{f.get('ts', '')}|{f.get('id', '')}"


def track(hosts: dict, now: datetime | None = None) -> None:
    """Сравнить текущие сбои копий с запомненными и дописать события. Безопасно вызывать часто."""
    now = now or datetime.now(timezone.utc)
    path = config.state_dir() / STATE_FILE
    with hostreg.file_lock("backup_events.lock"):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            state = state if isinstance(state, dict) else {}
        except (OSError, json.JSONDecodeError):
            state = {}
        changed = False
        for key, st in hosts.items():
            backups = (st or {}).get("backups") if isinstance(st, dict) else None
            if not isinstance(backups, dict):
                continue
            current = {_fid(f): f for f in backups.get("failed") or [] if isinstance(f, dict)}
            rec = state.setdefault(key, {"open": {}, "log": []})
            opened = rec.setdefault("open", {})
            log = rec.setdefault("log", [])
            for fid, f in current.items():
                if fid not in opened:
                    opened[fid] = {"ts": f.get("ts", ""), "id": f.get("id", ""),
                                   "status": str(f.get("status", ""))[:120]}
                    log.append({"ts": f.get("ts") or _now_iso(), "kind": "failed",
                                "id": f.get("id", ""), "status": str(f.get("status", ""))[:120]})
                    changed = True
            for fid in [x for x in opened if x not in current]:
                old = opened.pop(fid)
                started = parse_dt(old.get("ts") or "")
                aged = started is not None and (now - started).total_seconds() >= EXPIRE_HOURS * 3600
                log.append({"ts": now.isoformat(timespec="seconds"),
                            "kind": "expired" if aged else "cleared",
                            "id": old.get("id", ""), "status": old.get("status", "")})
                changed = True
            if len(opened) > MAX_OPEN:
                for fid in sorted(opened)[:-MAX_OPEN]:
                    opened.pop(fid, None)
            del log[:-MAX_LOG]
        if changed:
            hostreg.atomic_write(path, json.dumps(state, ensure_ascii=False))


def load(key: str) -> list[dict]:
    """События копий одного хоста, новые первыми."""
    try:
        state = json.loads((config.state_dir() / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rec = state.get(key) if isinstance(state, dict) else None
    log = rec.get("log") if isinstance(rec, dict) else None
    return [e for e in reversed(log or []) if isinstance(e, dict)]
