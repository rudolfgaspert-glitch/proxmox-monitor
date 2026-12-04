#!/usr/bin/env python3
"""
Proxmox Monitor / NAS — обработчик запросов SMART-тестов (на хосте, root).

Запускается юнитом proxmox-monitor-smart.path, когда в $NAS_MONITOR_REQUESTS
появляется файл smart-*. Веб (непривилегированный CT) может только положить
туда файл; всё решает этот обработчик.

Принимаются два вида запросов:
  * smart-<16 hex>.json — {"disk": "<серийник>", "test": "short"|"long"},
    ровно эти два ключа; имя файла = первые 16 символов sha256(серийник);
  * smart-test-all      — старый формат: короткий тест всех дисков пулов
    (содержимое не читается).

Безопасность (SECURITY.md п.1):
  * файл читается без перехода по симлинкам, только обычный файл до 512 байт;
  * серийник ищется среди дисков самих пулов (zpool status + smartctl -i);
    путь к устройству и команду строит обработчик, из файла берутся только
    серийник и слово short/long;
  * выполняется только `smartctl -t short|long <диск>` — данные не меняются;
  * не чаще раза в 6 часов на диск и не во время scrub/resilver;
  * каждый smart-* файл удаляется после обработки, всё непонятное — в журнал.

Результат пишется в $NAS_MONITOR_DATA/smart_test.json (его показывает веб).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nas_collector as col  # noqa: E402
import nas_discover as disc  # noqa: E402

REQUESTS = Path(os.environ.get("NAS_MONITOR_REQUESTS", "/var/lib/nas-monitor-requests"))
LEGACY_ALL = "smart-test-all"
STATE_PATH = col.DATA_DIR / "smart_test.json"
COLLECTOR_UNIT = os.environ.get("NAS_MONITOR_COLLECTOR_UNIT", "proxmox-monitor-nas.service")
COOLDOWN = 6 * 3600
MAX_MINUTES = 10080   # неделя: разумный верх для smartctl -t (защита от OverflowError)
MAX_REQUEST_BYTES = 512
TESTS = ("short", "long")
NAME_RE = re.compile(r"^smart-([0-9a-f]{16})\.json$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).astimezone().isoformat(timespec="seconds")


def digest(serial: str) -> str:
    return hashlib.sha256(serial.encode("utf-8")).hexdigest()[:16]


def read_request(path: Path) -> dict[str, Any] | None:
    """Прочитать запрос без симлинков и спецфайлов. None — запрос плохой."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        log(f"{path.name}: cannot open ({exc.strerror})")
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_REQUEST_BYTES:
            log(f"{path.name}: not a small regular file, ignored")
            return None
        if st.st_nlink != 1:
            # hardlink = второй запрос от того же файла; принимаем один раз
            log(f"{path.name}: hard link (nlink={st.st_nlink}), ignored")
            return None
        raw = os.read(fd, MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        log(f"{path.name}: not JSON, ignored")
        return None
    if not isinstance(data, dict) or set(data) != {"disk", "test"}:
        log(f"{path.name}: keys must be exactly disk,test — ignored")
        return None
    serial, test = data["disk"], data["test"]
    if not isinstance(serial, str) or not SERIAL_RE.match(serial) or test not in TESTS:
        log(f"{path.name}: bad disk or test value, ignored")
        return None
    m = NAME_RE.match(path.name)
    if not m or m.group(1) != digest(serial):
        log(f"{path.name}: file name does not match the serial, ignored")
        return None
    return {"serial": serial, "test": test}


def remove(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()  # только пустой
            except OSError:
                # непустой каталог smart-*.json иначе зациклит path-юнит
                # (находка №8): переименовываем, как _discard() в hm_snapshot
                rejected = path.with_name(f".rejected-{path.name}-{int(time.time())}")
                path.rename(rejected)
                log(f"{path.name}: renamed to {rejected.name}")
        else:
            path.unlink()
    except OSError as exc:
        log(f"{path.name}: cannot remove ({exc.strerror})")


def take_requests() -> tuple[list[dict[str, Any]], bool, int]:
    """Забрать все smart-* из папки: (запросы по дискам, был ли «все диски», плохих)."""
    wanted: list[dict[str, Any]] = []
    legacy_all = False
    bad = 0
    try:
        entries = sorted(REQUESTS.iterdir())
    except OSError as exc:
        log(f"requests dir: {exc}")
        return [], False, 0
    for path in entries:
        name = path.name
        if not name.startswith("smart-"):
            continue  # чужие и временные (.smart-*.tmp) файлы не трогаем
        if name == LEGACY_ALL:
            legacy_all = True
        else:
            req = read_request(path)
            if req:
                wanted.append(req)
            else:
                bad += 1
        remove(path)
    return wanted, legacy_all, bad


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def pool_disks_with_serials(pools: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """{серийник: диск} только для дисков пулов; серийник — от самого smartctl."""
    out: dict[str, dict[str, str]] = {}
    for d in col.all_pool_disks(pools):
        code, text, _err = col.run(["smartctl", "-j", "-i", d["by_id"]], timeout=30)
        try:
            serial = (json.loads(text or "{}").get("serial_number") or "").strip()
        except json.JSONDecodeError:
            serial = ""
        if serial:
            out[serial] = d
    return out


def start_test(disk: dict[str, str], test: str) -> tuple[bool, str, int]:
    code, out, err = col.run(["smartctl", "-t", test, disk["by_id"]], timeout=60)
    ok = (code & 0b11) == 0 and "Testing has begun" in out
    minutes = 2 if test == "short" else 0
    for line in out.splitlines():
        if "Please wait" in line and "minutes" in line:
            try:
                # ограничиваем сверху, иначе now + minutes*60 переполнит time_t
                minutes = max(0, min(int(line.split("Please wait")[1].split()[0]), MAX_MINUTES))
            except (ValueError, IndexError):
                pass
    msg = "started" if ok else ((err or out).strip().splitlines() or ["error"])[-1][:200]
    return ok, msg, minutes


def main(argv: list[str]) -> int:
    wanted, legacy_all, bad = take_requests()
    if not wanted and not legacy_all:
        if bad:
            state = load_state()
            state.update({"last_request_at": iso(time.time()), "last_request_result": "invalid"})
            col.atomic_write(STATE_PATH, state)
        return 0

    now = time.time()
    state = load_state()
    state["last_request_at"] = iso(now)
    per_disk: dict[str, float] = state.get("per_disk") if isinstance(state.get("per_disk"), dict) else {}

    def finish(result: str, results: list[dict[str, Any]] | None = None) -> int:
        state["last_request_result"] = result
        if results is not None:
            state["disks"] = results
        state["per_disk"] = per_disk
        col.atomic_write(STATE_PATH, state)
        log(f"result: {result}")
        return 0

    pools = []
    for name in disc.discover_pools():
        p = col.collect_pool(name)
        if p.get("error"):
            return finish("pool_error")
        scan = p.get("scan") or {}
        if scan.get("state") == "in_progress":
            return finish(f"{scan.get('kind') or 'scrub'}_in_progress")
        pools.append(p)

    disks = pool_disks_with_serials(pools)
    if legacy_all:
        wanted.extend({"serial": s, "test": "short"} for s in disks)

    results: list[dict[str, Any]] = []
    done: set[str] = set()
    max_minutes = 0
    for req in wanted:
        serial, test = req["serial"], req["test"]
        if serial in done:
            continue
        done.add(serial)
        disk = disks.get(serial)
        if disk is None:
            log("unknown disk serial (not in any pool), ignored")
            results.append({"device": "?", "serial": serial, "test": test, "ok": False, "message": "unknown_disk"})
            continue
        last = float(per_disk.get(digest(serial)) or 0)
        if now - last < COOLDOWN:
            results.append({"device": disk["device"], "serial": serial, "test": test, "ok": False, "message": "cooldown"})
            continue
        ok, msg, minutes = start_test(disk, test)
        results.append({"device": disk["device"], "serial": serial, "pool": disk.get("pool"),
                        "test": test, "ok": ok, "message": msg})
        if ok:
            per_disk[digest(serial)] = now
            max_minutes = max(max_minutes, minutes)

    if any(r["ok"] for r in results):
        state.update({"started_ts": now, "started_at": iso(now)})
        # per_disk/кулдаун должны быть записаны ДО вычисления expected_done_at:
        # падение форматирования не должно обнулять состояние (находка №2)
        result = "started"
    elif results and all(r["message"] == "cooldown" for r in results):
        result = "cooldown"
    elif results and all(r["message"] == "unknown_disk" for r in results):
        result = "unknown_disk"
    else:
        result = "failed"
    try:
        if result == "started":
            state["expected_done_at"] = iso(now + min(max_minutes, MAX_MINUTES) * 60 + 30)
    except (OverflowError, OSError, ValueError) as exc:
        log(f"expected_done_at: cannot compute ({exc})")
    finish(result, results)

    if result == "started":
        # Обновить страницу сразу (покажет «идёт») и после окончания теста.
        subprocess.run(["systemctl", "start", "--no-block", COLLECTOR_UNIT], check=False)
        subprocess.run(["systemd-run", "--quiet", f"--on-active={min(max_minutes, MAX_MINUTES) * 60 + 45}",
                        "--unit", f"proxmox-monitor-smart-refresh-{int(now)}",
                        "systemctl", "start", COLLECTOR_UNIT], check=False)
    log("SMART: " + ", ".join(f"{r['device']}:{r['test']}={r['message']}" for r in results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
