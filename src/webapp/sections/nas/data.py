"""
Данные раздела «NAS»: status.json сборщика, состояние SMART-теста,
пулы/диски и список проблем (он же — источник жёлтой/красной точки раздела).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import config
from core.common import _, get_lang
from core.formatting import fmt_age, fmt_duration, fmt_size
from core.timeutil import age_seconds, parse_dt

STATUS_JSON_PATH = config.nas_status_path()
SMART_STATE_PATH = config.nas_smart_state_path()
REQUESTS_DIR = config.nas_requests_dir()
SHARES_ROOT = config.nas_shares_root()
STALE_THRESHOLD_SECONDS = config.nas_stale_seconds()
SMART_TEST_COOLDOWN_SECONDS = 6 * 3600
FOLDER_MAX_ENTRIES = 500
SMART_TESTS = ("short", "long")
_smart_lock = threading.Lock()

SCAN_KIND = {"scrub": "Проверка (scrub)", "resilver": "Восстановление (resilver)"}
SMART_RESULT = {
    "started": "тест запущен",
    "failed": "не удалось запустить тест",
    "cooldown": "отклонено: прошло меньше 6 часов с прошлого теста",
    "scrub_in_progress": "отклонено: идёт scrub пула",
    "resilver_in_progress": "отклонено: идёт resilver пула",
    "pool_error": "ошибка: пул не ответил",
    "unknown_disk": "отклонено: такого диска нет в пулах",
    "invalid": "отклонено: неверный формат запроса",
}


def _load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_status() -> dict[str, Any] | None:
    return _load_json(STATUS_JSON_PATH)


def _serial_digest(serial: str) -> str:
    return hashlib.sha256(serial.encode("utf-8")).hexdigest()[:16]


def smart_request_file(serial: str) -> Path | None:
    """Файл запроса для конкретного диска (имя — только хеш серийника)."""
    if not REQUESTS_DIR or not serial:
        return None
    return REQUESTS_DIR / f"smart-{_serial_digest(serial)}.json"


def smart_request_pending(serial: str) -> bool:
    path = smart_request_file(serial)
    return bool(path and path.exists())


def _requests_log_path() -> Path:
    return config.state_dir() / "smart_requests.json"


def _last_request_ts(serial: str) -> float:
    data = _load_json(_requests_log_path()) or {}
    try:
        return float((data.get("disks") or {}).get(_serial_digest(serial), 0))
    except (TypeError, ValueError):
        return 0.0


def smart_request_cooldown(serial: str) -> int:
    """Сколько секунд осталось до следующего запроса для этого диска."""
    last = _last_request_ts(serial)
    if not last:
        return 0
    return int(max(0, SMART_TEST_COOLDOWN_SECONDS - (time.time() - last)))


def write_smart_request(serial: str, test: str) -> bool:
    """Записать ровно {"disk": serial, "test": "short|long"}. Без путей и команд."""
    path = smart_request_file(serial)
    if path is None or not isinstance(serial, str) or not serial or test not in SMART_TESTS:
        return False
    payload = {"disk": serial, "test": test}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Временное имя начинается с точки: юнит на хосте следит за smart-* и не
        # должен увидеть недописанный файл.
        tmp = path.with_name(f".{path.stem}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        return False
    with _smart_lock:
        data = _load_json(_requests_log_path()) or {}
        disks = data.get("disks") if isinstance(data.get("disks"), dict) else {}
        disks[_serial_digest(serial)] = time.time()
        try:
            _requests_log_path().parent.mkdir(parents=True, exist_ok=True)
            state_tmp = _requests_log_path().with_suffix(".tmp")
            state_tmp.write_text(json.dumps({"disks": disks}), encoding="utf-8")
            os.chmod(state_tmp, 0o600)
            os.replace(state_tmp, _requests_log_path())
        except OSError:
            pass
    return True


def write_smart_request_all(serials: list[str], test: str) -> tuple[list[str], list[str]]:
    """Запросить тест для всех дисков, которым можно: (отправлено, пропущено).

    Каждый диск — свой обычный запрос {"disk","test"}: новый формат для хоста не
    нужен, правило «раз в 6 часов на диск» действует так же.
    """
    sent: list[str] = []
    skipped: list[str] = []
    if test not in SMART_TESTS:
        return sent, skipped
    for serial in serials:
        state = smart_disk_state(serial)
        if state["can_start"] and write_smart_request(serial, test):
            sent.append(serial)
        else:
            skipped.append(serial)
    return sent, skipped


def smart_disk_state(serial: str) -> dict[str, Any]:
    """Состояние кнопок теста для одного диска."""
    if not serial:
        return {"can_start": False, "pending": False, "cooldown": 0, "reason": "no_serial"}
    cooldown = smart_request_cooldown(serial)
    pending = smart_request_pending(serial)
    return {"can_start": not pending and cooldown == 0,
            "pending": pending, "cooldown": cooldown, "reason": ""}


def smart_test_state() -> dict[str, Any]:
    """Общее состояние SMART-тестов: ждёт, идёт, перерыв, свободно."""
    st = _load_json(SMART_STATE_PATH) or {}
    now = time.time()
    started = float(st.get("started_ts") or 0)
    done_at = parse_dt(st.get("expected_done_at"))
    pending = bool(REQUESTS_DIR and list(REQUESTS_DIR.glob("smart-*.json")))
    view: dict[str, Any] = {
        "pending": pending,
        "running": bool(done_at and datetime.now(timezone.utc) < done_at),
        "cooldown": int(max(0, SMART_TEST_COOLDOWN_SECONDS - (now - started))) if started else 0,
        "started_at": st.get("started_at"),
        "expected_done_at": st.get("expected_done_at"),
        "disks": st.get("disks") or [],
        "last_result": st.get("last_request_result"),
        "last_request_at": st.get("last_request_at"),
    }
    view["can_start"] = not view["pending"] and view["cooldown"] == 0
    # Автообновление страницы — пока запрос ждёт или до конца теста осталось
    # меньше 15 минут (длинный тест идёт часами, обновлять всё это время незачем).
    remaining = (done_at - datetime.now(timezone.utc)).total_seconds() if done_at else 0
    view["refresh"] = view["pending"] or (view["running"] and remaining < 900)
    return view


def pools_of(status: dict[str, Any]) -> list[dict[str, Any]]:
    """schema 3: список пулов; schema 2 (старый сборщик): один пул в status["pool"]."""
    if status.get("pools") is not None:
        return status.get("pools") or []
    return [status["pool"]] if status.get("pool") else []


def disk_severity(d: dict[str, Any]) -> str:
    if d.get("error") or d.get("health") == "FAILED":
        return "danger"
    if any(int(v or 0) > 0 for v in (d.get("growth_24h") or {}).values()):
        return "danger"
    for k in ("reallocated_sectors", "pending_sectors", "offline_uncorrectable"):
        if int(d.get(k) or 0) > 0:
            return "warning"
    last = ((d.get("self_test") or {}).get("last") or {})
    if last.get("passed") is False:
        return "danger"
    return "ok"


def pool_view(p: dict[str, Any]) -> dict[str, Any]:
    scan = p.get("scan") or {}
    scan_age = age_seconds(scan.get("finished_at"))
    errors = p.get("errors") or ""
    return {
        "name": p.get("pool", "?"),
        "state": p.get("state", "UNKNOWN"),
        "ok": p.get("state") == "ONLINE",
        "note": p.get("status_note"),
        "errors": errors,
        "errors_ok": errors.startswith("No known data errors"),
        "size": fmt_size(p.get("size_bytes"), get_lang()),
        "allocated": fmt_size(p.get("allocated_bytes"), get_lang()),
        "free": fmt_size(p.get("free_bytes"), get_lang()),
        "capacity_pct": p.get("capacity_used_pct"),
        "fragmentation_pct": p.get("fragmentation_pct"),
        "scan": scan,
        "scan_kind": SCAN_KIND.get(scan.get("kind"), "—"),
        "scan_age": scan_age,
        "scrub_never": scan.get("kind") in (None, "none") and scan.get("state") != "in_progress",
        "vdevs": p.get("vdevs") or [],
        "error": p.get("error"),
    }


def compute_problems(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Что требует внимания. Одна логика для «Обзора» и для уведомлений."""
    out: list[dict[str, Any]] = []

    def add(key, level, text, event=False, **kw):
        out.append({"key": key, "level": level, "text": text, "kw": kw, "event": event})

    lang = get_lang()
    age = age_seconds((status or {}).get("collected_at"))
    if status is None or age is None or age > STALE_THRESHOLD_SECONDS:
        add("stale", "danger", "Сборщик давно не присылал данные ({age}).",
            age=fmt_age(age, lang))
        if status is None:
            return out

    for p in pools_of(status):
        pv = pool_view(p)
        name = pv["name"]
        if pv["error"]:
            add(f"pool_error:{name}", "danger", "Пул {name}: не удалось прочитать состояние ({error}).",
                name=name, error=pv["error"])
            continue
        if not pv["ok"]:
            add(f"pool_state:{name}", "danger", "Пул {name} в состоянии {state}.", name=name, state=pv["state"])
        only_known = bool(p.get("error_files")) and not p.get("error_files_new")
        if pv["errors"] and not pv["errors_ok"]:
            if only_known:
                add(f"pool_errors_known:{name}", "warning",
                    "Пул {name}: только известные старые ошибки ({n} объект.), новых нет.",
                    name=name, n=len(p["error_files"]))
            else:
                add(f"pool_errors:{name}", "danger", "Пул {name}: ошибки данных — {errors}",
                    name=name, errors=pv["errors"])
        scan = pv["scan"]
        if scan.get("errors") and not only_known:
            add(f"scan_errors:{name}", "danger", "Пул {name}: проверка нашла ошибок: {n}.",
                name=name, n=scan["errors"])
        if pv["capacity_pct"] is None:
            pass  # zpool list не отдал ёмкость — тревогу не считаем
        elif pv["capacity_pct"] > 90:
            add(f"capacity:{name}", "danger", "Пул {name} заполнен на {pct}%.", name=name, pct=pv["capacity_pct"])
        elif pv["capacity_pct"] > 80:
            add(f"capacity:{name}", "warning", "Пул {name} заполнен на {pct}%.", name=name, pct=pv["capacity_pct"])
        if pv["scrub_never"]:
            add(f"scrub_never:{name}", "warning", "Пул {name}: scrub (проверка всех данных) ни разу не выполнялся.", name=name)
        elif scan.get("kind") == "scrub" and pv["scan_age"] and pv["scan_age"] > 40 * 86400:
            add(f"scrub_old:{name}", "warning", "Пул {name}: последний scrub был {ago}.", name=name,
                ago=_("{d} назад", d=fmt_duration(pv["scan_age"], lang)))

    for d in status.get("disks") or []:
        sev = disk_severity(d)
        ident = d.get("serial") or d.get("device")
        if sev == "danger":
            growth = {k: v for k, v in (d.get("growth_24h") or {}).items() if v}
            last = (d.get("self_test") or {}).get("last") or {}
            if d.get("error"):
                msg = d["error"]
            elif d.get("health") == "FAILED":
                msg = _("SMART: диск сообщает об отказе (FAILED).")
            elif growth:
                msg = _("за сутки выросли счётчики дефектов: {list}.",
                        list=", ".join(f"{k} +{v}" for k, v in growth.items()))
            elif last.get("passed") is False:
                msg = _("самотест завершился ошибкой: {r}", r=last.get("result") or "?")
            else:
                msg = _("SMART сообщает о проблеме — см. «Диски».")
            add(f"disk:{ident}", "danger", "Диск {dev} ({serial}): {msg}",
                dev=d.get("device"), serial=d.get("serial") or "?", msg=msg)
        elif sev == "warning":
            add(f"disk_warn:{ident}", "warning",
                "Диск {dev}: есть переназначенные/нестабильные сектора — см. «Диски».", dev=d.get("device"))

    samba = status.get("samba")
    if samba and not samba.get("smbd_active"):
        where = _("на хосте") if samba.get("where") == "host" else f"CT {samba.get('ct_id')}"
        add("samba_down", "danger", "Samba (smbd) {where} не работает.", where=where)
    for sh in (samba or {}).get("shares") or []:
        if (sh.get("access") or {}).get("guest_ok"):
            add(f"guest:{sh['name']}", "danger", "Шара {name}: разрешён вход без пароля (guest ok).", name=sh["name"])
    for a in (samba or {}).get("accounts") or []:
        if a.get("new"):
            add(f"new_account:{a['name']}", "danger", "Появился новый аккаунт Samba: {name}.", event=True, name=a["name"])
    for d in (samba or {}).get("devices") or []:
        if d.get("new"):
            add(f"new_device:{d['machine']}", "warning",
                "К Samba впервые подключилось устройство {machine} (пользователь {users}).",
                event=True, machine=d["machine"] + (f" ({d['name']})" if d.get("name") else ""),
                users=", ".join(d.get("users") or []) or "?")
    return out
