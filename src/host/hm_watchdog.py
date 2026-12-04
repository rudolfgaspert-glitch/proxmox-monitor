#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host Monitor — сторож (HM2).
Раз в минуту читает status.json и по флагам перезапускает зависшее,
соблюдая предохранители. Python 3.11, только стандартная библиотека.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

DEFAULT_STATUS_PATH = pathlib.Path("/var/lib/host-monitor/status.json")
DEFAULT_RULES_PATH = pathlib.Path("/etc/host-monitor/watchdog.json")
DEFAULT_STATE_PATH = pathlib.Path("/var/lib/host-monitor/watchdog-state.json")
DEFAULT_LOG_PATH = pathlib.Path("/var/log/host-monitor/actions.log")
DEFAULT_PAUSE_PATH = pathlib.Path("/etc/host-monitor/PAUSE")

PCT_BIN = "/usr/sbin/pct"
QM_BIN = "/usr/sbin/qm"

FUSE_PER_2H = 1          # объект не чаще 1 раза в 2 часа
FUSE_PER_DAY = 3         # не больше 3 раз в сутки
HOST_PER_HOUR = 5        # на хост не больше 5 действий в час
BOOT_GRACE_S = 15 * 60   # первые 15 минут после загрузки хоста — тишина
VM_RESET_GRACE_S = 5 * 60  # reboot → если через 5 мин не помогло, reset
CMD_TIMEOUT = 30
NOTIFY_REPEAT_S = 6 * 3600  # одно и то же уведомление не чаще раза в 6 часов
HTTP_TIMEOUT = 15


class ConfigError(Exception):
    """Ошибка конфигурации/входных данных."""


class Runner:
    """Обёртка над subprocess — подменяется в тестах."""

    def run(self, argv: list[str], timeout: int = CMD_TIMEOUT) -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


class Rules:
    """Правила из watchdog.json."""

    def __init__(self, source: dict[str, Any]):
        if not isinstance(source, dict):
            raise ConfigError("watchdog.json must be a JSON object")
        self.source = source
        rules = source.get("rules", {})
        if not isinstance(rules, dict):
            raise ConfigError("'rules' must be an object {object_key: auto|notify|never}")
        for key, val in rules.items():
            if val not in ("auto", "notify", "never"):
                raise ConfigError(f"rule for {key!r} must be auto|notify|never, got {val!r}")
        self.rules: dict[str, str] = rules
        mode = source.get("mode", {})
        self.dry_run: bool = True
        if isinstance(mode, dict):
            self.dry_run = bool(mode.get("dry_run", True))
        ntfy = source.get("ntfy", {})
        self.ntfy: dict[str, Any] = ntfy if isinstance(ntfy, dict) else {}

    def policy_for(self, obj_key: str, is_docker: bool) -> str:
        """auto|notify|never. Точное правило → '*' → встроенный дефолт.

        Встроенный дефолт: docker-контейнер в CT 110 (arr) — auto,
        всё остальное — notify.
        """
        if obj_key in self.rules:
            return self.rules[obj_key]
        if "*" in self.rules:
            return self.rules["*"]
        if is_docker and obj_key.startswith("lxc:110/"):
            return "auto"
        return "notify"

    def ntfy_ready(self) -> bool:
        return bool(self.ntfy.get("server") and self.ntfy.get("topic"))


class State:
    """Персистентное состояние: счётчики fuse и ожидающие reset ВМ."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("objects", {})
                raw.setdefault("host_actions", [])
                raw.setdefault("pending_reset", {})
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {"objects": {}, "host_actions": [], "pending_reset": {}}

    def save(self) -> None:
        # находка №5: уникальное имя временного файла (не фиксированный
        # watchdog.tmp) + flock, чтобы параллельные процессы не затёрли
        # друг друга
        import fcntl
        import tempfile

        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".tmp-watchdog-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(self.data, ensure_ascii=False, indent=1))
                os.replace(tmp, self.path)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
        finally:
            os.close(lock_fd)

    # --- счётчики действий по объекту ---
    def object_actions(self, key: str, now: float) -> tuple[int, int]:
        """(за 2 часа, за сутки)."""
        ts = [t for t in self.data["objects"].get(key, []) if now - t < 86400]
        last_2h = sum(1 for t in ts if now - t < 7200)
        return last_2h, len(ts)

    def host_actions_last_hour(self, now: float) -> int:
        return sum(1 for t in self.data["host_actions"] if now - t < 3600)

    def record_action(self, key: str, now: float) -> None:
        bucket = self.data["objects"].setdefault(key, [])
        bucket.append(now)
        # чистим старше суток, чтобы файл не рос
        self.data["objects"][key] = [t for t in bucket if now - t < 86400]
        self.data["host_actions"].append(now)
        self.data["host_actions"] = [t for t in self.data["host_actions"] if now - t < 86400]

    # --- ожидающий reset ВМ ---
    def pending_reset_deadline(self, vm_id: int) -> float | None:
        v = self.data["pending_reset"].get(str(vm_id))
        return float(v) if v is not None else None

    def set_pending_reset(self, vm_id: int, deadline: float) -> None:
        self.data["pending_reset"][str(vm_id)] = deadline

    def clear_pending_reset(self, vm_id: int) -> None:
        self.data["pending_reset"].pop(str(vm_id), None)


class Status:
    """Снимок status.json."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self.data = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"status.json not readable: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid status.json: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError("status.json must be a JSON object")
        return raw

    @property
    def uptime_s(self) -> float:
        try:
            return float(self.data.get("uptime_s", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    @property
    def collected_at(self) -> str:
        return str(self.data.get("collected_at", ""))

    def guests(self) -> list[dict[str, Any]]:
        g = self.data.get("guests", [])
        return [x for x in g if isinstance(x, dict)] if isinstance(g, list) else []


# ---------------------------------------------------------------------------
# Уведомления (ntfy) — код в духе reference-nas-monitor/webapp/alerts.py
# ---------------------------------------------------------------------------

def _http(url: str, data: bytes | None, headers: dict | None, cafile: str | None = None) -> bytes:
    # находка №7: https с закреплённым CA (ntfy.cafile), если задан; http разрешён
    # для LAN-ntfy (как в 1.4.5); остальные схемы отклоняются
    import ssl

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"ntfy server must use http or https, got {parsed.scheme!r}")
    context = ssl.create_default_context(cafile=cafile) if cafile else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT, context=context) as resp:
        return resp.read()


class Notifier:
    """Шлёт в ntfy. transport подменяется в тестах."""

    def __init__(self, cfg: dict[str, Any], transport: Callable[..., bytes] = _http):
        self.cfg = cfg
        self.transport = transport

    def send(self, title: str, text: str, urgent: bool = False) -> None:
        server = (self.cfg.get("server") or "").rstrip("/")
        topic = self.cfg.get("topic") or ""
        if not server or not topic:
            return
        scheme = urllib.parse.urlsplit(server).scheme
        if scheme not in ("https", "http"):
            # находка №7: прочие схемы (file:, ftp:, пустая) отклоняем
            print(f"ntfy: refusing server scheme {scheme!r}", file=sys.stderr)
            return
        # находка №7: cafile используется только для https
        cafile = self.cfg.get("cafile")
        cafile = cafile if scheme == "https" and isinstance(cafile, str) and cafile else None
        query = urllib.parse.urlencode(
            {"title": title, "priority": "high" if urgent else "default",
             "tags": "rotating_light" if urgent else "floppy_disk"}
        )
        url = f"{server}/{urllib.parse.quote(topic)}?{query}"
        self.transport(url, text.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8"}, cafile)


# ---------------------------------------------------------------------------
# Действия
# ---------------------------------------------------------------------------

ACTION_LABELS = {
    "docker": "docker_restart",
    "lxc": "pct_reboot",
    "vm_reboot": "qm_reboot",
    "vm_reset": "qm_reset",
    "notify": "notify",
}


class Candidate:
    """Кандидат на действие: объект с флагом(ами)."""

    def __init__(self, key: str, kind: str, guest: dict[str, Any],
                 container: dict[str, Any] | None, flags: list[str]):
        self.key = key
        self.kind = kind          # docker | lxc | vm
        self.guest = guest
        self.container = container
        self.flags = flags

    @property
    def is_docker(self) -> bool:
        return self.kind == "docker"

    def argv(self) -> list[str] | None:
        if self.kind == "docker":
            return [PCT_BIN, "exec", str(self.guest["id"]), "--", "docker", "restart", self.container["name"]]
        if self.kind == "lxc":
            return [PCT_BIN, "reboot", str(self.guest["id"])]
        if self.kind == "vm_reboot":
            return [QM_BIN, "reboot", str(self.guest["id"])]
        if self.kind == "vm_reset":
            return [QM_BIN, "reset", str(self.guest["id"])]
        return None


def iter_candidates(status: Status) -> list[Candidate]:
    """Объект — кандидат, если у него (гостя или контейнера) есть флаги."""
    out: list[Candidate] = []
    for guest in status.guests():
        gtype = guest.get("type")
        gid = guest.get("id")
        if gtype not in ("lxc", "qemu") or gid is None:
            continue
        # находка №3: нечисловой/подозрительный id не должен ни ронять проход
        # сторожа (int(gid)), ни уходить в argv root-команды
        if not re.match(r"^[0-9]{1,10}$", str(gid)):
            print(f"guest id {gid!r} is not a plain number, skipping {gtype}:{gid}")
            continue
        gflags = [str(f) for f in guest.get("flags") or []]
        if gtype == "qemu":
            if gflags:
                out.append(Candidate(f"qemu:{gid}", "vm_reboot", guest, None, gflags))
            continue
        # lxc
        if gflags:
            out.append(Candidate(f"lxc:{gid}", "lxc", guest, None, gflags))
        for ct in guest.get("containers") or []:
            if not isinstance(ct, dict):
                continue
            cflags = [str(f) for f in ct.get("flags") or []]
            if cflags and ct.get("name"):
                out.append(Candidate(f"lxc:{gid}/{ct['name']}", "docker", guest, ct, cflags))
    return out


class Watchdog:
    """Главная логика: решение + запись в лог + действие."""

    def __init__(
        self,
        status_path: pathlib.Path,
        rules_path: pathlib.Path,
        state_path: pathlib.Path,
        log_path: pathlib.Path,
        pause_path: pathlib.Path = DEFAULT_PAUSE_PATH,
        runner: Runner | None = None,
        notifier: Notifier | None = None,
        now_fn: Callable[[], float] | None = None,
    ):
        self.rules = self._load_rules(rules_path)
        self.status = Status(status_path)
        self.state = State(state_path)
        self.log_path = log_path
        self.pause_path = pause_path
        self.runner = runner or Runner()
        self.now_fn = now_fn or time.time
        self.notifier = notifier or Notifier(self.rules.ntfy)

    @staticmethod
    def _load_rules(path: pathlib.Path) -> Rules:
        # находка №7: как read_token() агента — конфиг root-only, без bits 0o077
        try:
            st = path.lstat()
            import stat as _stat

            if _stat.S_ISLNK(st.st_mode) or not _stat.S_ISREG(st.st_mode) \
                    or st.st_uid != 0 or _stat.S_IMODE(st.st_mode) & 0o077:
                raise ConfigError(f"{path} must be a regular file owned by root, mode 0600")
        except OSError as exc:
            raise ConfigError(f"watchdog.json not readable: {exc}") from exc
        try:
            source = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"watchdog.json not readable: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid watchdog.json: {exc}") from exc
        return Rules(source)

    # --- журнал ---
    def log(self, *, now: float, key: str, flags: list[str], rule: str,
            action: str, result: str, duration_ms: int) -> None:
        line = json.dumps(
            {
                "time": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                "object": key,
                "flag": ",".join(flags),
                "rule": rule,
                "action": action,
                "result": result,
                "duration_ms": duration_ms,
            },
            ensure_ascii=False,
        )
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    # --- главный проход ---
    def evaluate(self, now: float | None = None) -> list[dict[str, Any]]:
        now = float(now) if now is not None else float(self.now_fn())
        if self.status.uptime_s < BOOT_GRACE_S:
            print(f"boot grace: uptime={self.status.uptime_s:.0f}s < {BOOT_GRACE_S}s")
            return []
        if self.pause_path.exists():
            print(f"paused: {self.pause_path} exists")
            return []

        results: list[dict[str, Any]] = []
        host_count = self.state.host_actions_last_hour(now)

        for cand in iter_candidates(self.status):
            rule = self.rules.policy_for(cand.key, cand.is_docker)

            if rule == "never":
                self.log(now=now, key=cand.key, flags=cand.flags, rule=rule,
                         action="none", result="NEVER", duration_ms=0)
                results.append({"object": cand.key, "rule": rule, "result": "NEVER"})
                continue

            if rule == "notify":
                self._notify(cand, urgent=False)
                self.log(now=now, key=cand.key, flags=cand.flags, rule=rule,
                         action="notify", result="NOTIFY_ONLY", duration_ms=0)
                results.append({"object": cand.key, "rule": rule, "result": "NOTIFY_ONLY"})
                continue

            # rule == auto: предохранители
            action = cand.kind
            reset_due = False
            if cand.kind == "vm_reboot":
                deadline = self.state.pending_reset_deadline(int(cand.guest["id"]))
                if deadline is not None and now < deadline:
                    results.append({"object": cand.key, "rule": rule, "result": "PENDING"})
                    continue
                if deadline is not None and now >= deadline:
                    # reboot не помог — reset как продолжение того же события,
                    # fuse объекта не перепроверяем
                    action = "vm_reset"
                    reset_due = True

            if not reset_due:
                ok, reason = self._object_fuse_ok(cand.key, now)
                if not ok:
                    self._notify(cand, urgent=False, suffix=f" (fuse: {reason})")
                    self.log(now=now, key=cand.key, flags=cand.flags, rule=rule,
                             action="notify", result=reason, duration_ms=0)
                    results.append({"object": cand.key, "rule": rule, "result": reason})
                    continue

            if host_count >= HOST_PER_HOUR:
                self._notify(cand, urgent=True, suffix=" (host fuse: 5/hour)")
                self.log(now=now, key=cand.key, flags=cand.flags, rule=rule,
                         action="notify", result="HOST_FUSE", duration_ms=0)
                results.append({"object": cand.key, "rule": rule, "result": "HOST_FUSE"})
                continue

            started = time.time()
            if self.rules.dry_run:
                result = "DRY_RUN"
                argv = None
            else:
                argv = self._action_argv(cand, action)
                result = self._execute(argv)
                if cand.kind == "docker" and result == "OK":
                    deps = self._restart_net_dependents(cand)
                    if deps:
                        result += " +deps: " + deps
                # fuse/host считаем только для реально выполненных действий
                self.state.record_action(cand.key, now)
                host_count += 1
                if cand.kind == "vm_reboot" and action == "vm_reboot" and result == "OK":
                    self.state.set_pending_reset(int(cand.guest["id"]), now + VM_RESET_GRACE_S)
                elif action == "vm_reset":
                    self.state.clear_pending_reset(int(cand.guest["id"]))
                self.state.save()
            duration_ms = int((time.time() - started) * 1000)

            self.log(now=now, key=cand.key, flags=cand.flags, rule=rule,
                     action=ACTION_LABELS.get(action, action), result=result,
                     duration_ms=duration_ms)
            results.append({"object": cand.key, "rule": rule, "action": action,
                            "result": result, "argv": argv})
            if self.rules.dry_run:
                print(f"DRY-RUN would {ACTION_LABELS.get(action, action)} {cand.key}")
            else:
                self._notify(cand, urgent=not result.startswith("OK"),
                             suffix=f" -> {ACTION_LABELS.get(action, action)}: {result}", dedupe=False)

        return results

    def _object_fuse_ok(self, key: str, now: float) -> tuple[bool, str]:
        n_2h, n_day = self.state.object_actions(key, now)
        if n_2h >= FUSE_PER_2H:
            return False, "FUSE_2H"
        if n_day >= FUSE_PER_DAY:
            return False, "FUSE_DAY"
        return True, ""

    def _action_argv(self, cand: Candidate, action: str) -> list[str]:
        if action == "vm_reset":
            return [QM_BIN, "reset", str(cand.guest["id"])]
        argv = cand.argv()
        if argv is None:
            raise ConfigError(f"no command for {cand.key}")
        return argv

    # Контейнеры с network_mode: container:<X> (qbittorrent за gluetun) после
    # перезапуска X остаются в мёртвом сетевом пространстве — их тоже надо
    # перезапустить. Имя передаётся аргументом, а не вклеивается в скрипт.
    DEPS_SCRIPT = (
        'id=$(docker inspect -f "{{.Id}}" "$1") || exit 0; '
        'for c in $(docker ps -aq); do '
        'm=$(docker inspect -f "{{.HostConfig.NetworkMode}}" "$c"); '
        'case "$m" in "container:$id"|"container:$1") '
        'n=$(docker inspect -f "{{.Name}}" "$c"); '
        'if docker restart "$c" >/dev/null; then echo "${n#/}"; else echo "${n#/}:FAIL"; fi;; '
        'esac; done'
    )

    def _restart_net_dependents(self, cand: Candidate) -> str:
        argv = [PCT_BIN, "exec", str(cand.guest["id"]), "--", "sh", "-c",
                self.DEPS_SCRIPT, "sh", str(cand.container["name"])]
        try:
            proc = self.runner.run(argv, timeout=120)
        except Exception as exc:  # noqa: BLE001
            return f"FAIL: {exc}"
        names = [x.strip() for x in (proc.stdout or "").splitlines() if x.strip()]
        if proc.returncode != 0 and not names:
            return "FAIL: exit %d" % proc.returncode
        return ",".join(names)

    def _execute(self, argv: list[str]) -> str:
        try:
            proc = self.runner.run(argv)
        except Exception as exc:  # noqa: BLE001 - любая ошибка запуска → FAIL
            return f"FAIL: {exc}"
        if proc.returncode == 0:
            return "OK"
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        return "FAIL: " + (err[-1] if err else f"exit {proc.returncode}")

    def _notify(self, cand: Candidate, urgent: bool, suffix: str = "", dedupe: bool = True) -> None:
        # в dry-run наружу не шлём — только лог
        if self.rules.dry_run or not self.rules.ntfy_ready():
            return
        if dedupe:
            k = cand.key + "|" + ",".join(sorted(cand.flags)) + "|" + suffix
            sent = self.state.data.setdefault("notified", {})
            now = time.time()
            if now - float(sent.get(k, 0)) < NOTIFY_REPEAT_S:
                return
            sent[k] = now
            for kk in [x for x, t in sent.items() if now - float(t) > 86400]:
                sent.pop(kk, None)
            self.state.save()
        title = f"{os.uname().nodename}: {cand.key} {cand.guest.get('name', '')}".strip()
        text = f"Флаги: {', '.join(cand.flags)}{suffix}"
        try:
            self.notifier.send(title, text, urgent=urgent)
        except Exception:  # noqa: BLE001 - уведомление не должно ронять сторож
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Host Monitor — сторож (HM2)")
    parser.add_argument("--status", default=str(DEFAULT_STATUS_PATH))
    parser.add_argument("--rules", default=str(DEFAULT_RULES_PATH))
    parser.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    parser.add_argument("--log", default=str(DEFAULT_LOG_PATH))
    parser.add_argument("--pause", default=str(DEFAULT_PAUSE_PATH))
    parser.add_argument("--dry-run", action="store_true",
                        help="принудительный dry-run поверх конфига")
    opts = parser.parse_args(argv)

    try:
        wd = Watchdog(
            status_path=pathlib.Path(opts.status),
            rules_path=pathlib.Path(opts.rules),
            state_path=pathlib.Path(opts.state),
            log_path=pathlib.Path(opts.log),
            pause_path=pathlib.Path(opts.pause),
        )
        if opts.dry_run:
            wd.rules.dry_run = True
        wd.evaluate()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        # находка №3: один сбойный гость/непредвиденная ошибка не должна
        # превращать юнит в failed с traceback — логируем и выходим с кодом 1
        print(f"watchdog: unexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
