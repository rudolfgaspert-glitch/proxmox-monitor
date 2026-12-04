#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host Monitor Collector (HM1) — сборщик состояния хостов Proxmox.

Раз в минуту от root читает состояние хоста, LXC/Docker и QEMU и пишет
/var/lib/host-monitor/status.json + history.json строго по SCHEMA.md.

Только стандартная библиотека Python 3.11. Внешние команды — с таймаутом 10 с.
Режим --fake <папка> подменяет вывод команд и чтение файлов фикстурами,
чтобы проверять всё без Proxmox.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# --- Пути и пороги -----------------------------------------------------------

STATUS_PATH = "/var/lib/host-monitor/status.json"
HISTORY_PATH = "/var/lib/host-monitor/history.json"
HISTORY_MAX = 60                # храним 60 последних замеров
CMD_TIMEOUT = 10                # секунд на внешнюю команду

SAMPLE_INTERVAL_MIN = 2         # замер раз в 2 мин (installer/lib/03-host.sh)


def _samples(minutes):
    """Число замеров, покрывающих заданное время при замере раз в SAMPLE_INTERVAL_MIN мин (+1 граница)."""
    return math.ceil(minutes / SAMPLE_INTERVAL_MIN) + 1


LOOP_MIN_SAMPLES = _samples(30)  # >= 30 мин непрерывно, замер раз в 2 мин
LOOP_CPU_PCT = 90.0             # >= 90% одного ядра
LOOP_DISK_MAX_KBS = 50.0        # диск < 50 КБ/с
UNHEALTHY_SAMPLES = _samples(5)  # healthy=unhealthy >= 5 мин, замер раз в 2 мин
CRASHLOOP_WINDOW = _samples(30)  # окно 30 мин, замер раз в 2 мин
CRASHLOOP_RESTARTS = 3          # рост restart_count на >= 3
CT_HUNG_SAMPLES = 3             # 3 замера подряд не отвечает
VM_HUNG_SAMPLES = _samples(10)  # 10 мин подряд agent_ok=false, замер раз в 2 мин
VM_SPIN_SAMPLES = _samples(30)  # >= 30 мин на >= 95% всех vCPU, замер раз в 2 мин
VM_SPIN_PCT = 95.0
TEMP_HIGH_C = 70.0              # процессор >= 70 °C ...
TEMP_HIGH_MINUTES = 30          # ... непрерывно 30 минут и дольше -> temp-high

WORKDIR = "/var/lib/host-monitor"

TEMP_MIN_C = -20.0              # всё вне этого диапазона — сбой датчика
TEMP_MAX_C = 150.0
CPU_SENSORS = {"coretemp", "k10temp", "zenpower", "cpu_thermal"}
BACKUP_CACHE_SECONDS = 1800     # список копий (pvesm list) обновляем раз в 30 мин
ALLOW_SNAPSHOTS_MARK = "/etc/proxmox-monitor/allow-snapshots"
SNAP_RESULTS_PATH = "/var/lib/proxmox-monitor/snap-results.json"
COROSYNC_PATH = "/etc/pve/corosync.conf"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SNAP_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")


# --- Структуры данных (для читаемости и unit-тестов) -------------------------

class DockerContainer:
    def __init__(self) -> None:
        self.state: str = "unknown"
        self.health: str = "none"
        self.restart_count: int = 0
        self.cpu_pct_core: float = 0.0
        self.mem_mb: int = 0
        self.disk_io_kbs: float = 0.0
        self.started_at: Optional[str] = None


class LXCContainer:
    def __init__(self) -> None:
        self.name: str = ""
        self.id: int = 0
        self.status: str = "running"
        self.cpu_pct_core: float = 0.0
        self.mem_mb: int = 0
        self.disk_io_kbs: float = 0.0
        self.net_kbs: float = 0.0
        self.responsive: bool = False
        self.containers: list[DockerContainer] = []
        self.flags: list[str] = []


class QEMUVM:
    def __init__(self) -> None:
        self.name: str = ""
        self.id: int = 0
        self.status: str = "running"
        self.cpu_pct_core: float = 0.0
        self.vcpus: int = 1
        self.mem_mb: int = 0
        self.agent_ok: Optional[bool] = None
        self.flags: list[str] = []


# --- Окружение: реальное и фиктивное -----------------------------------------

class RealEnv:
    """Реальный хост: команды через subprocess, файлы через open()."""

    def run(self, cmd: list[str]) -> tuple[bool, str, str]:
        """Выполнить команду с таймаутом. Никогда не бросает наружу."""
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT
            )
            return True, res.stdout, res.stderr
        except subprocess.TimeoutExpired:
            return False, "", f"timeout after {CMD_TIMEOUT}s"
        except FileNotFoundError:
            return False, "", f"not found: {cmd[0]}"
        except Exception as exc:  # noqa: BLE001 - сборщик не должен падать
            return False, "", str(exc)

    def run_rc(self, cmd: list[str]) -> tuple[int, str, str]:
        """Как run(), но с кодом возврата: таймаут -> 124, не найдено -> 127, прочее -> 1."""
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT
            )
            return res.returncode, res.stdout, res.stderr
        except subprocess.TimeoutExpired:
            return 124, "", f"timeout after {CMD_TIMEOUT}s"
        except FileNotFoundError:
            return 127, "", f"not found: {cmd[0]}"
        except Exception as exc:  # noqa: BLE001 - сборщик не должен падать
            return 1, "", str(exc)

    def read(self, path: str) -> tuple[bool, str]:
        """Прочитать файл. Отсутствие/ошибка -> (False, '')."""
        try:
            return True, Path(path).read_text()
        except (OSError, UnicodeError):
            return False, ""

    def glob(self, pattern: str) -> list[str]:
        """Список путей по glob-шаблону."""
        try:
            return [str(p) for p in Path("/").glob(pattern.lstrip("/"))]
        except OSError:
            return []


class FakeEnv:
    """Фиктивное окружение: ответы команд и файлы берутся из манифеста.

    Ожидаемая структура папки:
        manifest.json  -> {"commands": {"<argv через пробел>": "<stdout>"},
                            "files":    {"/abs/path": "<содержимое>"}}
    Отсутствующая команда/файл считаются неуспешными — как реальный отказ.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.commands: dict[str, str] = {}
        self.files: dict[str, str] = {}
        self.rcs: dict[str, int] = {}  # необязательные коды возврата по команде (для тестов)
        manifest = self.root / "manifest.json"
        if manifest.exists():
            data = json.loads(manifest.read_text())
            self.commands = dict(data.get("commands", {}))
            self.files = dict(data.get("files", {}))

    def run(self, cmd: list[str]) -> tuple[bool, str, str]:
        key = " ".join(cmd)
        if key in self.commands:
            return True, self.commands[key], ""
        return False, "", f"fixture missing: {key}"

    def run_rc(self, cmd: list[str]) -> tuple[int, str, str]:
        key = " ".join(cmd)
        if key in self.commands:
            return self.rcs.get(key, 0), self.commands[key], ""
        return 1, "", f"fixture missing: {key}"

    def read(self, path: str) -> tuple[bool, str]:
        path = str(path)
        if path in self.files:
            return True, self.files[path]
        # допускаем хранение файлов в подпапке files/ по относительному имени
        alt = self.root / "files" / path.lstrip("/")
        if alt.exists():
            return True, alt.read_text()
        return False, ""

    def glob(self, pattern: str) -> list[str]:
        # В фикстурах список файлов известен из манифеста; матчим по wildcard
        pat = "/" + pattern.lstrip("/")
        return sorted(p for p in self.files if fnmatch.fnmatch(p, pat))


# --- Сборщик ----------------------------------------------------------------

class Collector:
    """Собирает один замер. Все источники — через переданное окружение."""

    def __init__(self, env: Any):
        self.env = env
        # (тип, id, имя, статус) всех гостей, включая остановленные
        self.inventory: list[tuple[str, int, str, str]] = []

    # ---- хост ----
    def host_identity(self) -> tuple[str, Optional[str]]:
        ok, out, _ = self.env.run(["hostname"])
        host = out.strip() if ok and out.strip() else "unknown"
        ip = None
        # 1) hostname -I даёт основной IPv4 (работает и в фикстурах)
        ok_ip, out_ip, _ = self.env.run(["hostname", "-I"])
        if ok_ip and out_ip.strip():
            for candidate in out_ip.split():
                if re.match(r"^\d+\.\d+\.\d+\.\d+$", candidate) and not candidate.startswith("127."):
                    ip = candidate
                    break
        # 2) fallback — резолв имени
        if ip is None:
            try:
                resolved = socket.gethostbyname(host.split(".")[0])
                if not resolved.startswith("127."):
                    ip = resolved
            except OSError:
                ip = None
        return host, ip

    def uptime_s(self) -> int:
        ok, out = self.env.read("/proc/uptime")
        if ok and out.strip():
            try:
                return int(float(out.split()[0]))
            except (ValueError, IndexError):
                pass
        return 0

    def cpu_cores(self) -> int:
        ok, out, _ = self.env.run(["nproc"])
        if ok and out.strip().isdigit():
            return int(out.strip())
        # fallback: /proc/cpuinfo
        ok, out = self.env.read("/proc/cpuinfo")
        if ok:
            return sum(1 for line in out.splitlines() if line.startswith("processor"))
        return 0

    def cpu_model(self) -> str:
        """Модель процессора из /proc/cpuinfo (x86: «model name», ARM: «Model»/«Hardware»)."""
        ok, out = self.env.read("/proc/cpuinfo")
        if not ok:
            return ""
        found = {}
        for line in out.splitlines():
            k, sep, v = line.partition(":")
            if sep:
                found.setdefault(k.strip().lower(), v.strip())
        model = found.get("model name") or found.get("model") or found.get("hardware") or ""
        if model.isdigit():  # на x86 «model» — номер, а не название
            model = ""
        model = " ".join(model.split())
        return "".join(ch for ch in model if ch.isprintable())[:128]

    def loadavg(self) -> list[float]:
        ok, out = self.env.read("/proc/loadavg")
        if ok and out.strip():
            try:
                return [round(float(x), 2) for x in out.split()[:3]]
            except ValueError:
                pass
        return [0.0, 0.0, 0.0]

    def cpu_pct(self, prev_raw: Optional[dict[str, Any]] = None,
                raw_out: Optional[dict[str, Any]] = None) -> float:
        ok, out = self.env.read("/proc/stat")
        if not ok or not out.strip():
            return 0.0
        for line in out.splitlines():
            if line.startswith("cpu "):
                parts = line.split()
                try:
                    vals = [float(x) for x in parts[1:8]]
                except ValueError:
                    return 0.0
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0.0)  # idle+iowait
                total = sum(vals)
                if total <= 0:
                    return 0.0
                if raw_out is not None:
                    raw_out["host_cpu"] = [total, idle]
                prev = (prev_raw or {}).get("host_cpu")
                if isinstance(prev, (list, tuple)) and len(prev) == 2:
                    try:
                        d_total = total - float(prev[0])
                        d_idle = idle - float(prev[1])
                    except (TypeError, ValueError):
                        d_total = 0.0
                        d_idle = 0.0
                    if d_total > 0:
                        return round(max(0.0, min(100.0, (d_total - d_idle) / d_total * 100.0)), 1)
                return round((total - idle) / total * 100.0, 1)
        return 0.0

    def mem(self) -> dict[str, int]:
        ok, out = self.env.read("/proc/meminfo")
        info: dict[str, int] = {}
        if ok:
            for line in out.splitlines():
                if ":" in line:
                    key, val = line.split(":", 1)
                    info[key.strip()] = val.strip()
        total_mb = _kb_to_mb(info.get("MemTotal", "0 kB"))
        avail_mb = _kb_to_mb(info.get("MemAvailable", info.get("MemFree", "0 kB")))
        return {"total_mb": total_mb, "used_mb": max(0, total_mb - avail_mb)}

    def temps(self) -> dict[str, Optional[float]]:
        ok, out, _ = self.env.run(["sensors", "-j"])
        cpu = None
        if ok and out.strip():
            try:
                data = json.loads(out)
                cpu = _extract_cpu_temp(data)
            except json.JSONDecodeError:
                cpu = None
        if cpu is not None and not TEMP_MIN_C <= cpu <= TEMP_MAX_C:
            cpu = None
        if cpu is None:
            # Сначала датчик процессора (coretemp/k10temp/zenpower), потом остальные.
            # acpitz и подобные часто отдают мусор (например −263 °C) — такие
            # значения отбрасываются.
            found: list[tuple[int, float]] = []
            for path in self.env.glob("/sys/class/hwmon/*/temp1_input"):
                ok, val = self.env.read(path)
                if not ok or not val.strip():
                    continue
                try:
                    t = round(float(val.strip()) / 1000.0, 1)
                except ValueError:
                    continue
                if not TEMP_MIN_C <= t <= TEMP_MAX_C:
                    continue
                _ok, name = self.env.read(path.rsplit("/", 1)[0] + "/name")
                prio = 0 if name.strip() in CPU_SENSORS else (2 if name.strip() == "acpitz" else 1)
                found.append((prio, t))
            if found:
                cpu = sorted(found, key=lambda x: x[0])[0][1]
        return {"cpu": cpu}

    def ecc(self) -> list[dict[str, Any]]:
        dimms: list[dict[str, Any]] = []
        # 1) EDAC sysfs
        for path in self.env.glob("/sys/devices/system/edac/mc/mc*/dimm*/serial"):
            base = path.rsplit("/serial", 1)[0]
            ok_s, serial = self.env.read(path)
            ok_c, ce = self.env.read(base + "/ce_count")
            ok_u, ue = self.env.read(base + "/ue_count")
            if not ok_s:
                continue
            m = re.search(r"/dimm(\d+)", base)
            slot = f"D{m.group(1)}" if m else base.rstrip("/").split("/")[-1]
            dimms.append({
                "slot": slot,
                "serial": serial.strip(),
                "ce": _int(ce) if ok_c else 0,
                "ue": _int(ue) if ok_u else 0,
            })
        if dimms:
            return dimms
        # 2) fallback: dmidecode -t 17
        ok, out, _ = self.env.run(["dmidecode", "-t", "17"])
        if ok and out.strip():
            return _parse_dmidecode_17(out)
        return []

    def failed_units(self) -> list[str]:
        ok, out, _ = self.env.run(
            ["systemctl", "--failed", "--plain", "--no-legend"]
        )
        if not ok or not out.strip():
            return []
        units = []
        for line in out.splitlines():
            line = line.strip()
            if line:
                units.append(line.split()[0])
        return units

    def kernel_events(self) -> dict[str, int]:
        ok, out, _ = self.env.run(
            ["journalctl", "-k", "--since", "-10min", "--no-pager"]
        )
        low = out.lower() if ok else ""
        return {
            "oom": low.count("out of memory") + low.count("oom-kill"),
            "mce": low.count("machine check") + low.count("mce:"),
            "hung_task": low.count("hung_task") + low.count("blocked for more than"),
        }


    # ---- LXC ----
    def collect_lxc(self, prev_raw: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Вернуть (guests, new_raw_counters) для LXC."""
        ok, out, _ = self.env.run(["pct", "list"])
        guests: list[dict[str, Any]] = []
        raw: dict[str, Any] = {}
        if not ok or not out.strip():
            return guests, raw

        for line in out.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 3:
                continue
            # pct list: VMID Status [Lock] Name. Имя — всё после третьей колонки,
            # иначе имена с пробелами обрезаются до последнего слова (находка №10)
            ctid, status = cols[0], cols[1]
            name = " ".join(cols[3:]) if len(cols) >= 4 else cols[2]
            if ctid.isdigit():
                self.inventory.append(("lxc", int(ctid), name, status))
            if status != "running":
                continue
            guest: dict[str, Any] = {
                "type": "lxc",
                "id": int(ctid),
                "name": name,
                "status": "running",
                "cpu_pct_core": 0.0,
                "mem_mb": 0,
                "disk_io_kbs": 0.0,
                "net_kbs": 0.0,
                "responsive": self._lxc_responsive(ctid),
                "containers": [],
                "flags": [],
            }
            # cgroup v2: cpu.stat / io.stat, разница с прошлым замером
            cpu_pct, disk_kbs, raw_cur = self._cgroup_rates(
                f"/sys/fs/cgroup/lxc/{ctid}", prev_raw.get(f"lxc:{ctid}")
            )
            guest["cpu_pct_core"] = cpu_pct
            guest["disk_io_kbs"] = disk_kbs
            guest["mem_mb"] = self._cgroup_mem_mb(f"/sys/fs/cgroup/lxc/{ctid}")
            ok_c, conf = self.env.read(f"/etc/pve/lxc/{ctid}.conf")
            guest["mem_alloc_mb"] = _first_int(_conf_main(conf).get("memory")) or 512 if ok_c else 0
            raw[f"lxc:{ctid}"] = raw_cur
            guest["containers"] = self._docker_containers(ctid, prev_raw, raw)
            guests.append(guest)
        return guests, raw

    def _cgroup_mem_mb(self, base: str) -> int:
        """memory.current минус неактивный файловый кэш (как считает docker stats)."""
        ok, cur = self.env.read(base + "/memory.current")
        if not ok or not cur.strip().isdigit():
            return 0
        used = int(cur.strip())
        ok, stat = self.env.read(base + "/memory.stat")
        if ok:
            for line in stat.splitlines():
                if line.startswith("inactive_file "):
                    used -= _first_int(line.split()[1])
                    break
        return max(0, used // 1048576)

    def _lxc_responsive(self, ctid: str) -> bool:
        """pct exec <id> -- true: ответил ли контейнер (код возврата 0)."""
        rc, _out, _err = self.env.run_rc(["pct", "exec", ctid, "--", "true"])
        return rc == 0

    def _cgroup_rates(self, base: str, prev: Optional[dict[str, float]]) -> tuple[float, float, dict[str, float]]:
        """Считает CPU% одного ядра и КБ/с диска по cgroup v2 из прошлого замера."""
        usage_usec = None
        ok, out = self.env.read(base + "/cpu.stat")
        if ok:
            for line in out.splitlines():
                if line.startswith("usage_usec"):
                    try:
                        usage_usec = float(line.split()[1])
                    except (ValueError, IndexError):
                        usage_usec = None
        io_bytes = 0.0
        ok, out = self.env.read(base + "/io.stat")
        if ok:
            for line in out.splitlines():
                for token in line.split():
                    if token.startswith("rbytes=") or token.startswith("wbytes="):
                        try:
                            io_bytes += float(token.split("=")[1])
                        except (ValueError, IndexError):
                            pass
        now = time.time()
        cpu_pct = 0.0
        disk_kbs = 0.0
        prev_usage = prev.get("usage_usec") if prev else None
        prev_io = prev.get("io_bytes") if prev else None
        prev_ts = prev.get("ts") if prev else None
        dt = (now - prev_ts) if prev_ts else 0.0
        if usage_usec is not None and prev_usage is not None and dt > 0:
            cpu_pct = round((usage_usec - prev_usage) / 1e6 / dt * 100.0, 1)
            cpu_pct = max(0.0, min(cpu_pct, 100.0 * (os.cpu_count() or 1)))
        if prev_io is not None and dt > 0:
            disk_kbs = max(0.0, round((io_bytes - prev_io) / 1024.0 / dt, 1))
        raw_cur = {
            "usage_usec": usage_usec if usage_usec is not None else 0.0,
            "io_bytes": io_bytes,
            "ts": now,
        }
        return cpu_pct, disk_kbs, raw_cur

    def _docker_containers(self, ctid: str, prev_raw: dict[str, Any],
                           raw_out: dict[str, Any]) -> list[dict[str, Any]]:
        ok, out, _ = self.env.run(
            ["pct", "exec", ctid, "--", "docker", "ps", "-a", "--format", "json"]
        )
        if not ok or not out.strip():
            return []
        stats = self._docker_stats(ctid)
        containers = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ps = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = _first_name(ps)
            if not name:
                continue
            state = (ps.get("State") or "").lower() or _state_from_status(ps.get("Status", ""))
            # находка №11: без ключа ID имя контейнера (данные из контейнера,
            # могут выглядеть как флаг) не уходит в argv docker inspect
            cid = ps.get("ID") or ""
            insp = self._docker_inspect(ctid, cid) if cid else None
            health = _health_from(insp, ps)
            restart_count = _restart_from(insp)
            started_at = _started_from(insp)
            st = stats.get(name) or stats.get(cid[:12]) or {}
            cpu = float(st.get("cpu", 0.0))
            mem_mb = int(st.get("mem_mb", 0))
            # диска в docker stats нет как скорости — считаем через BlockIO-дельту
            disk_kbs = self._docker_disk_rate(ctid, name, st.get("blockio_bytes"), prev_raw, raw_out)
            containers.append({
                "name": name,
                "state": state or "unknown",
                "health": health,
                "restart_count": restart_count,
                "cpu_pct_core": round(cpu, 1),
                "mem_mb": mem_mb,
                "disk_io_kbs": disk_kbs,
                "started_at": started_at,
                "flags": [],
            })
        return containers

    def _docker_stats(self, ctid: str) -> dict[str, dict[str, Any]]:
        ok, out, _ = self.env.run(
            ["pct", "exec", ctid, "--", "docker", "stats", "--no-stream", "--format", "json"]
        )
        result: dict[str, dict[str, Any]] = {}
        if not ok or not out.strip():
            return result
        text = out.strip()
        records: list[dict[str, Any]] = []
        if text.startswith("["):
            try:
                records = json.loads(text)
            except json.JSONDecodeError:
                records = []
        else:
            for line in text.splitlines():
                line = line.strip()
                if line:
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        for rec in records:
            name = (rec.get("Name") or "").lstrip("/")
            cid = rec.get("ID") or rec.get("Container") or ""
            cpu = _parse_pct(rec.get("CPUPerc", rec.get("CpuPercent", "0")))
            mem_mb = _parse_mem_mb(rec.get("MemUsage", "0"))
            bio = rec.get("BlockIO", "0B / 0B")
            blockio = _parse_pair_bytes(bio)
            info = {"cpu": cpu, "mem_mb": mem_mb, "blockio_bytes": blockio}
            if name:
                result[name] = info
            if cid:
                result[cid[:12]] = info
        return result

    def _docker_disk_rate(self, ctid: str, name: str, blockio: Optional[float],
                          prev_raw: dict[str, Any], raw_out: dict[str, Any]) -> float:
        if blockio is None:
            return 0.0
        key = f"docker:{ctid}:{name}"
        prev = prev_raw.get(key)
        now = time.time()
        rate = 0.0
        if prev and prev.get("ts") and now - prev["ts"] > 0:
            dt = now - prev["ts"]
            rate = max(0.0, (blockio - prev.get("blockio", blockio)) / 1024.0 / dt)
        raw_out[key] = {"blockio": blockio, "ts": now}
        return round(rate, 1)

    def _docker_inspect(self, ctid: str, cid: str) -> Optional[dict[str, Any]]:
        ok, out, _ = self.env.run(
            ["pct", "exec", ctid, "--", "docker", "inspect", cid]
        )
        if not ok or not out.strip():
            return None
        try:
            data = json.loads(out)
            if isinstance(data, list) and data:
                return data[0]
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            return None
        return None

    # ---- QEMU ----
    def collect_qemu(self, prev_raw: Optional[dict[str, Any]] = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        prev_raw = prev_raw if prev_raw is not None else {}
        ok, out, _ = self.env.run(["qm", "list"])
        guests: list[dict[str, Any]] = []
        raw: dict[str, Any] = {}
        if not ok or not out.strip():
            return guests, raw
        for line in out.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 3:
                continue
            # qm list: VMID Name Status MEM(MB) BOOTDISK(GB) PID
            vmid, name, status = cols[0], cols[1], cols[2]
            if vmid.isdigit():
                self.inventory.append(("qemu", int(vmid), name, status))
            if status != "running":
                continue
            vm: dict[str, Any] = {
                "type": "qemu",
                "id": int(vmid),
                "name": name,
                "status": "running",
                "cpu_pct_core": 0.0,
                "vcpus": 1,
                "mem_mb": 0,
                "agent_ok": self._vm_agent(vmid),
                "flags": [],
            }
            ok_c, conf = self.env.read(f"/etc/pve/qemu-server/{vmid}.conf")
            if ok_c:
                parsed = _parse_qm_conf(conf)
                vm["vcpus"] = parsed.get("cores", 1)
                vm["mem_mb"] = parsed.get("memory", 0)
            # Proxmox 8/9: qemu.slice/<id>.scope; старые версии — qemu-<id>.scope
            cg = f"/sys/fs/cgroup/qemu.slice/{vmid}.scope"
            if not self.env.read(cg + "/cpu.stat")[0]:
                cg = f"/sys/fs/cgroup/qemu.slice/qemu-{vmid}.scope"
            cpu_pct, _disk, qraw = self._cgroup_rates(cg, prev_raw.get(f"qemu:{vmid}"))
            vm["cpu_pct_core"] = cpu_pct
            # mem_mb — что ВМ реально держит на хосте; mem_alloc_mb — из конфига
            vm["mem_alloc_mb"] = vm["mem_mb"]
            used = self._cgroup_mem_mb(cg)
            if used:
                vm["mem_mb"] = used
            raw[f"qemu:{vmid}"] = qraw
            guests.append(vm)
        return guests, raw

    def _vm_agent(self, vmid: str) -> Optional[bool]:
        rc, out, err = self.env.run_rc(["qm", "agent", vmid, "ping"])
        text = (out + err).lower()
        if "return" in text and "true" in text:
            return True
        if ("not configured" in text or "not enabled" in text or "no agent" in text
                or "no qemu guest agent" in text):
            return None
        if "not running" in text:  # агент не установлен/не запущен в гостевой ОС — не зависание
            return None
        if rc != 0:
            return False
        if '"return":false' in (out + err).replace(" ", "") or "return\": false" in text:
            return False
        return None

    # ---- хранилища, гости целиком, снимки, копии, сеть, сертификат ----
    def storages(self) -> list[dict[str, Any]]:
        """pvesm status: имя, тип, активно, объём и занятость (КиБ -> ГБ)."""
        ok, out, _ = self.env.run(["pvesm", "status"])
        result: list[dict[str, Any]] = []
        if not ok:
            return result
        for line in out.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 6 or not _SAFE_NAME.match(cols[0]):
                continue
            try:
                total, used = int(cols[3]), int(cols[4])
            except ValueError:
                total = used = 0
            result.append({
                "name": cols[0], "type": cols[1][:32], "active": cols[2] == "active",
                "total_gb": round(total / 1048576, 1), "used_gb": round(used / 1048576, 1),
                "pct": round(used / total * 100, 1) if total > 0 else 0.0,
            })
        return result[:64]

    def guest_started(self, gtype: str, gid: int) -> Optional[int]:
        """Время запуска гостя (epoch, с точностью до секунды) — по его главному процессу:
        ВМ — pid из /var/run/qemu-server/<id>.pid, LXC — init контейнера. Нужно, чтобы
        веб замечал перезапуск гостя между замерами. Нет данных — None."""
        if gtype == "qemu":
            ok, pid = self.env.read(f"/var/run/qemu-server/{gid}.pid")
        else:
            ok, pid = self.env.read(f"/sys/fs/cgroup/lxc/{gid}/ns/init.scope/cgroup.procs")
            if not ok:
                ok, pid = self.env.read(f"/sys/fs/cgroup/lxc/{gid}/ns/cgroup.procs")
        pid = (pid or "").split()[0] if ok and (pid or "").split() else ""
        if not pid.isdigit():
            return None
        ok_s, stat = self.env.read(f"/proc/{pid}/stat")
        ok_b, pstat = self.env.read("/proc/stat")
        if not (ok_s and ok_b):
            return None
        try:
            # поле 22 (starttime) — после закрывающей скобки имени процесса
            ticks = int(stat.rsplit(")", 1)[1].split()[19])
            btime = next(int(ln.split()[1]) for ln in pstat.splitlines() if ln.startswith("btime "))
        except (IndexError, ValueError, StopIteration):
            return None
        hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        return btime + ticks // (hz or 100)

    def guest_configs(self) -> dict[tuple[str, int], str]:
        """Текст конфигов всех гостей (включая остановленные)."""
        confs: dict[tuple[str, int], str] = {}
        for gtype, gid, _name, _st in self.inventory:
            path = (f"/etc/pve/lxc/{gid}.conf" if gtype == "lxc"
                    else f"/etc/pve/qemu-server/{gid}.conf")
            ok, text = self.env.read(path)
            if ok:
                confs[(gtype, gid)] = text
        return confs

    def allocation(self, confs: dict[tuple[str, int], str], host_cores: int,
                   host_mem_mb: int) -> dict[str, Any]:
        """Сколько vCPU и памяти раздано гостям: всем и только запущенным."""
        res = {"vcpus_running": 0, "vcpus_all": 0, "mem_mb_running": 0, "mem_mb_all": 0,
               "guests_running": 0, "guests_stopped": 0,
               "host_threads": host_cores, "host_mem_mb": host_mem_mb}
        for gtype, gid, _name, status in self.inventory:
            main = _conf_main(confs.get((gtype, gid), ""))
            cores = _first_int(main.get("cores")) or (host_cores if gtype == "lxc" else 1)
            if gtype == "qemu":
                cores *= _first_int(main.get("sockets")) or 1
            mem = _first_int(main.get("memory")) or (512 if gtype == "lxc" else 0)
            running = status == "running"
            res["vcpus_all"] += cores
            res["mem_mb_all"] += mem
            if running:
                res["vcpus_running"] += cores
                res["mem_mb_running"] += mem
                res["guests_running"] += 1
            else:
                res["guests_stopped"] += 1
        return res

    def snapshots(self, confs: dict[tuple[str, int], str]) -> list[dict[str, Any]]:
        """Снимки из секций [имя] конфигов гостей (без вызова pct/qm)."""
        names = {(t, i): n for t, i, n, _s in self.inventory}
        out: list[dict[str, Any]] = []
        for (gtype, gid), text in confs.items():
            for snap, fields in _conf_sections(text).items():
                if not _SNAP_NAME.match(snap):
                    continue
                ts = _first_int(fields.get("snaptime"))
                out.append({
                    "type": gtype, "id": gid, "guest": names.get((gtype, gid), "")[:128],
                    "name": snap,
                    "ts": datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None,
                    "by_monitor": snap.startswith("pm-"),
                })
        out.sort(key=lambda s: (s["ts"] or ""), reverse=True)
        return out[:512]

    def backups(self, prev_raw: dict[str, Any], raw_out: dict[str, Any]) -> dict[str, Any]:
        """Последняя копия по каждому гостю (pvesm list, кеш 30 мин) и сбои vzdump за 48 ч."""
        cache = prev_raw.get("backups_cache") or {}
        now = time.time()
        if cache.get("ts") and now - float(cache["ts"]) < BACKUP_CACHE_SECONDS:
            last = cache.get("last") or {}
        else:
            last = {}
            failed_any = False
            ok, out, _ = self.env.run(["pvesm", "status", "--content", "backup"])
            stores = []
            if not ok:
                failed_any = True
            if ok:
                for line in out.splitlines()[1:]:
                    cols = line.split()
                    if len(cols) >= 3 and cols[2] == "active" and _SAFE_NAME.match(cols[0]):
                        stores.append(cols[0])
            for st in stores[:16]:
                ok, out, _ = self.env.run(["pvesm", "list", st, "--content", "backup"])
                if not ok:
                    failed_any = True
                    continue
                for line in out.splitlines()[1:]:
                    vmid, when = _backup_from_volid(line.split()[0] if line.split() else "")
                    if vmid is None:
                        continue
                    key = str(vmid)
                    if when and (key not in last or when > last[key]["ts"]):
                        last[key] = {"ts": when, "storage": st}
            if failed_any:
                # неполный список: старые записи сохраняем, ts не двигаем — следующий запуск повторит
                old_last = cache.get("last") or {}
                for k, v in old_last.items():
                    if k not in last:
                        last[k] = v
                cache = {"ts": cache.get("ts") or 0, "last": last}
            else:
                cache = {"ts": now, "last": last}
        raw_out["backups_cache"] = cache
        out = {"last": last, "failed": self._vzdump_failures(now)}
        excluded = self._backup_excluded()
        if excluded is not None:
            out["excluded"] = excluded
        return out

    def _backup_excluded(self) -> Optional[list[int]]:
        """Гости, которых не берёт ни одно включённое задание vzdump (владелец исключил).
        None — заданий нет вообще (тогда это не «исключение», а отсутствие копий)."""
        ok, text = self.env.read("/etc/pve/jobs.cfg")
        if not ok:
            return None
        jobs, cur = [], None
        for line in text.splitlines():
            if re.match(r"^vzdump:\s*\S+", line):
                cur = {}
                jobs.append(cur)
            elif cur is not None and line[:1] in (" ", "\t") and line.strip():
                k, _, v = line.strip().partition(" ")
                cur[k] = v.strip()
            elif not line.strip():
                cur = None
        jobs = [j for j in jobs if j.get("enabled", "1") != "0"]
        if not jobs:
            return None
        ids = [gid for _t, gid, _n, _s in self.inventory]
        covered: set[int] = set()
        for j in jobs:
            if j.get("all") == "1":
                skip = {int(x) for x in re.findall(r"\d+", j.get("exclude", ""))}
                covered |= {i for i in ids if i not in skip}
            covered |= {int(x) for x in re.findall(r"\d+", j.get("vmid", ""))}
        return sorted(i for i in ids if i not in covered)[:512]

    def _vzdump_failures(self, now: float) -> list[dict[str, Any]]:
        ok, text = self.env.read("/var/log/pve/tasks/index")
        failed: list[dict[str, Any]] = []
        if not ok:
            return failed
        entries: list[tuple[int, str, str, bool]] = []
        for line in text.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or ":vzdump:" not in parts[0]:
                continue
            fields = parts[0].split(":")
            try:
                start = int(fields[4], 16)
            except (IndexError, ValueError):
                continue
            gid = fields[6] if len(fields) > 6 and fields[6].isdigit() else ""
            entries.append((start, gid, parts[2], parts[2].strip() == "OK" or parts[2].strip().startswith("WARNINGS")))
        # latest successful start per guest id ("" = whole job)
        ok_after: dict[str, int] = {}
        for start, gid, _, ok in entries:
            if ok and start > ok_after.get(gid, -1):
                ok_after[gid] = start
        for start, gid, status, ok in entries:
            if ok or now - start > 48 * 3600:
                continue
            if ok_after.get(gid, -1) > start or ok_after.get("", -1) > start:
                continue
            failed.append({"ts": datetime.fromtimestamp(start, timezone.utc).isoformat(timespec="seconds"),
                           "id": gid,
                           "status": "".join(ch for ch in status.strip() if ch.isprintable())[:120]})
        return failed[-20:]

    def network(self) -> list[dict[str, Any]]:
        """Физические порты, bond и мосты: состояние линка, скорость, счётчики, участники bond, IPv4 мостов."""
        nics: list[dict[str, Any]] = []
        ok, masters = self.env.read("/sys/class/net/bonding_masters")
        bonds = [b for b in masters.split() if _SAFE_NAME.match(b)] if ok else []
        names = sorted({p.rstrip("/").split("/")[-2] for p in self.env.glob("/sys/class/net/*/device")})

        # Читаем счётчики и параметры для NIC/bond
        for name in names + bonds:
            if not _SAFE_NAME.match(name):
                continue
            _ok, state = self.env.read(f"/sys/class/net/{name}/operstate")
            _ok, speed = self.env.read(f"/sys/class/net/{name}/speed")
            speed_int = _first_int(speed)
            item: dict[str, Any] = {"name": name, "kind": "bond" if name in bonds else "nic",
                                    "up": state.strip() == "up",
                                    "speed_mbps": speed_int if speed_int is not None and speed_int > 0 else None}

            # Счётчики ошибок и дропов
            for counter in ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped"):
                ok_c, val = self.env.read(f"/sys/class/net/{name}/statistics/{counter}")
                if ok_c:
                    iv = _first_int(val)
                    if iv is not None and iv >= 0:
                        item[counter] = iv

            # carrier_changes
            ok_c, val = self.env.read(f"/sys/class/net/{name}/carrier_changes")
            if ok_c:
                iv = _first_int(val)
                if iv is not None and iv >= 0:
                    item["carrier_changes"] = iv

            # mtu
            ok_c, val = self.env.read(f"/sys/class/net/{name}/mtu")
            if ok_c:
                iv = _first_int(val)
                if iv is not None and iv > 0:
                    item["mtu"] = iv

            if name in bonds:
                _ok, text = self.env.read(f"/proc/net/bonding/{name}")
                item["slaves"] = _bond_slaves(text)
            nics.append(item)

        # Мосты: vmbr* — у моста нет device, ищем по operstate (есть у всех интерфейсов)
        for path in self.env.glob("/sys/class/net/vmbr*/operstate"):
            name = path.rstrip("/").split("/")[-2]
            if not _SAFE_NAME.match(name):
                continue
            _ok, state = self.env.read(f"/sys/class/net/{name}/operstate")
            item: dict[str, Any] = {"name": name, "kind": "bridge",
                                    "up": state.strip() == "up"}
            # mtu для моста
            ok_c, val = self.env.read(f"/sys/class/net/{name}/mtu")
            if ok_c:
                iv = _first_int(val)
                if iv is not None and iv > 0:
                    item["mtu"] = iv
            # IPv4: первый адрес из `ip -4 -o addr show dev <name>`
            ok_c, out, _ = self.env.run(["ip", "-4", "-o", "addr", "show", "dev", name])
            if ok_c and out.strip():
                # 4-я колонка: 192.0.2.24/24
                parts = out.strip().split()
                if len(parts) >= 4:
                    ipv4 = parts[3]
                    if len(ipv4) <= 18 and re.match(r"^\d+\.\d+\.\d+\.\d+/\d+$", ipv4):
                        item["ipv4"] = ipv4
            nics.append(item)

        return nics[:32]

    def certificate(self) -> Optional[dict[str, Any]]:
        """Срок сертификата веб-интерфейса Proxmox (:8006)."""
        for path in ("/etc/pve/local/pveproxy-ssl.pem", "/etc/pve/local/pve-ssl.pem"):
            ok, _ = self.env.read(path)
            if not ok:
                continue
            ok, out, _ = self.env.run(["openssl", "x509", "-enddate", "-noout", "-in", path])
            m = re.search(r"notAfter=(.+)", out or "")
            if not ok or not m:
                return None
            try:
                end = datetime.strptime(m.group(1).strip().replace("  ", " "), "%b %d %H:%M:%S %Y %Z")
            except ValueError:
                return None
            end = end.replace(tzinfo=timezone.utc)
            return {"file": path.rsplit("/", 1)[-1], "not_after": end.isoformat(timespec="seconds"),
                    "days_left": int((end - datetime.now(timezone.utc)).total_seconds() // 86400)}
        return None

    def caps(self) -> list[str]:
        """Что владелец разрешил на этом хосте (файлы-метки, ставит установщик)."""
        ok, _ = self.env.read(ALLOW_SNAPSHOTS_MARK)
        return ["snapshots"] if ok else []

    def snap_results(self) -> list[dict[str, Any]]:
        data = load_json(SNAP_RESULTS_PATH, [])
        return [r for r in data if isinstance(r, dict)][-20:] if isinstance(data, list) else []

    def cluster_name(self) -> Optional[str]:
        """Имя кластера из totem { cluster_name: ... } в corosync.conf. Нет файла/имени -> None."""
        ok, text = self.env.read(COROSYNC_PATH)
        if not ok:
            return None
        start = re.search(r"totem\s*\{", text)
        if not start:
            return None
        depth, i, end = 1, start.end(), len(text)
        while i < len(text):  # конец блока totem с учётом вложенных { }
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
            i += 1
        m = re.search(r"\bcluster_name:\s*(\S+)", text[start.end():end])
        if not m or not _SAFE_NAME.match(m.group(1)):
            return None
        return m.group(1)


# --- Вспомогательные парсеры -------------------------------------------------

def _first_int(value: Any) -> int | None:
    m = re.match(r"\s*(-?\d+)", str(value or ""))
    return int(m.group(1)) if m else None


def _conf_sections(text: str) -> dict[str, dict[str, str]]:
    """Секции [имя] конфига гостя (снимки и pending) -> {имя: {ключ: значение}}."""
    sections: dict[str, dict[str, str]] = {}
    current: Optional[dict[str, str]] = None
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"^\[([^\]]+)\]$", line)
        if m:
            current = sections.setdefault(m.group(1), {})
            continue
        if current is not None and ":" in line and not line.startswith("#"):
            key, val = line.split(":", 1)
            current[key.strip()] = val.strip()
    sections.pop("PENDING", None)
    sections.pop("special:cloudinit", None)
    return sections


def _conf_main(text: str) -> dict[str, str]:
    """Основная часть конфига гостя (до первой секции [..])."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            break
        if ":" in line and not line.startswith("#"):
            key, val = line.split(":", 1)
            out[key.strip()] = val.strip()
    return out


_VZDUMP_RE = re.compile(r"vzdump-(?:lxc|qemu|openvz)-(\d+)-(\d{4})_(\d\d)_(\d\d)-(\d\d)_(\d\d)_(\d\d)")
_PBS_RE = re.compile(r"backup/(?:ct|vm)/(\d+)/(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z")


def _backup_from_volid(volid: str) -> tuple[Optional[int], Optional[str]]:
    """local:backup/vzdump-lxc-101-2026_11_20-03_00_01.tar.zst  или  pbs:backup/ct/101/2026-11-20T02:00:01Z."""
    for rx, tz in ((_VZDUMP_RE, None), (_PBS_RE, timezone.utc)):
        m = rx.search(volid)
        if m:
            y, mo, d, h, mi, s = (int(x) for x in m.groups()[1:])
            try:
                dt = datetime(y, mo, d, h, mi, s, tzinfo=tz)
            except ValueError:
                return None, None
            if tz is None:
                dt = dt.astimezone()  # vzdump пишет местное время хоста
            return int(m.group(1)), dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    return None, None


# Хранилища, где Proxmox умеет снимки любого тома; на файловых — только qcow2 у ВМ.
_SNAP_STORAGE = {"lvmthin", "zfspool", "rbd", "btrfs"}
_FILE_STORAGE = {"dir", "nfs", "cifs", "glusterfs", "cephfs"}
_DISK_KEY = re.compile(r"^(rootfs|mp\d+|scsi\d+|virtio\d+|sata\d+|ide\d+|efidisk0|tpmstate0)$")


def snapshot_support(gtype: str, conf_text: str, storage_types: dict[str, str]) -> tuple[bool, str]:
    """Можно ли снять гостя так же, как это проверит `pct/qm snapshot`.

    → (True, '') или (False, 'bind' | 'storage'):
      bind    — в CT подключена папка или устройство хоста (mpN: /путь);
      storage — диск на хранилище без снимков (lvm, raw-файл на dir/nfs/cifs).
    """
    for key, val in _conf_main(conf_text).items():
        if not _DISK_KEY.match(key):
            continue
        if "media=cdrom" in val:
            continue
        vol = val.split(",", 1)[0].strip()
        if not vol or vol == "none":
            continue
        if vol.startswith("/"):
            return False, "bind"
        store, _, volname = vol.partition(":")
        stype = storage_types.get(store)
        if stype is None or stype in _SNAP_STORAGE:
            continue  # неизвестное хранилище — пусть решает Proxmox
        if stype in _FILE_STORAGE and gtype == "qemu" and volname.endswith(".qcow2"):
            continue
        return False, "storage"
    return True, ""


def _inventory_with_snap(inventory: list[tuple[str, int, str, str]],
                         confs: dict[tuple[str, int], str],
                         storages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    types = {s["name"]: s.get("type", "") for s in storages}
    out = []
    for t, i, n, s in inventory[:512]:
        ok, why = snapshot_support(t, confs.get((t, i), ""), types)
        out.append({"type": t, "id": i, "name": n[:128], "status": s[:16], "snap": ok, "snap_why": why})
    return out


def _bond_slaves(text: str) -> list[dict[str, Any]]:
    slaves: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for line in text.splitlines():
        if line.startswith("Slave Interface:"):
            name = line.split(":", 1)[1].strip()
            cur = {"name": name if _SAFE_NAME.match(name) else "?", "up": False}
            slaves.append(cur)
        elif cur is not None and line.startswith("MII Status:"):
            cur["up"] = line.split(":", 1)[1].strip() == "up"
    return slaves[:16]


def _kb_to_mb(value: str) -> int:
    try:
        kb = float(value.split()[0])
        return int(kb // 1024)
    except (ValueError, IndexError):
        return 0


def _int(value: str) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return 0


def _extract_cpu_temp(data: dict[str, Any]) -> Optional[float]:
    """Ищет температуру CPU в выводе sensors -j."""
    for chip in data.values():
        if not isinstance(chip, dict):
            continue
        for sensor in chip.values():
            if isinstance(sensor, dict) and "input" in sensor:
                try:
                    return round(float(sensor["input"]), 1)
                except (ValueError, TypeError):
                    continue
    return None


def _parse_dmidecode_17(text: str) -> list[dict[str, Any]]:
    """Парсит dmidecode -t 17: слот (Bank Locator) + Serial Number."""
    dimms: list[dict[str, Any]] = []
    slot = None
    for line in text.splitlines():
        if "Bank Locator:" in line and slot is None:
            slot = line.split(":", 1)[1].strip()
        elif "Serial Number:" in line and slot is not None:
            serial = line.split(":", 1)[1].strip().strip('"')
            if serial and serial.lower() not in ("not specified", "unknown", "none"):
                dimms.append({"slot": slot, "serial": serial, "ce": 0, "ue": 0})
            slot = None
    return dimms


def _first_name(ps: dict[str, Any]) -> Optional[str]:
    names = ps.get("Names")
    if isinstance(names, list) and names:
        return str(names[0]).lstrip("/")
    if isinstance(names, str) and names:
        return names.lstrip("/")
    name = ps.get("Name")
    if isinstance(name, str) and name:
        return name.lstrip("/")
    return None


def _state_from_status(status: str) -> str:
    s = (status or "").lower()
    if "restarting" in s:
        return "restarting"
    if "exited" in s:
        return "exited"
    if "up" in s:
        return "running"
    return "unknown"


def _health_from(insp: Optional[dict[str, Any]], ps: dict[str, Any]) -> str:
    if insp:
        state = insp.get("State") or {}
        health = state.get("Health") or {}
        if isinstance(health, dict) and health.get("Status"):
            return str(health["Status"]).lower()
    status = (ps.get("Status") or "").lower()
    if "(unhealthy)" in status:
        return "unhealthy"
    if "(healthy)" in status:
        return "healthy"
    if "(health: starting)" in status:
        return "starting"
    return "none"


def _restart_from(insp: Optional[dict[str, Any]]) -> int:
    if insp and insp.get("RestartCount") is not None:
        try:
            return int(insp["RestartCount"])
        except (ValueError, TypeError):
            return 0
    return 0


def _started_from(insp: Optional[dict[str, Any]]) -> Optional[str]:
    if insp:
        state = insp.get("State") or {}
        return state.get("StartedAt")
    return None


def _parse_pct(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().rstrip("%"))
        except ValueError:
            return 0.0
    return 0.0


def _parse_mem_mb(value: Any) -> int:
    """'33MiB / 1GiB' -> 33 (мегабайты used)."""
    if not isinstance(value, str):
        return 0
    first = value.split("/")[0].strip()
    m = re.match(r"([\d.]+)\s*([KMGT]?i?B)", first)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    factor = {"B": 1 / 1024 / 1024, "KB": 1 / 1024, "KIB": 1 / 1024,
              "MB": 1, "MIB": 1, "GB": 1024, "GIB": 1024,
              "TB": 1024 * 1024, "TIB": 1024 * 1024}.get(unit, 1)
    return int(num * factor)


def _parse_pair_bytes(value: Any) -> Optional[float]:
    """'1.2MB / 3MB' -> суммарные байты или None."""
    if not isinstance(value, str) or "/" not in value:
        return None
    total = 0.0
    found = False
    for part in value.split("/"):
        m = re.match(r"([\d.]+)\s*([KMGT]?i?B)", part.strip())
        if not m:
            continue
        num = float(m.group(1))
        unit = m.group(2).upper()
        factor = {"B": 1, "KB": 1000, "KIB": 1024, "MB": 1e6, "MIB": 1024 ** 2,
                  "GB": 1e9, "GIB": 1024 ** 3, "TB": 1e12, "TIB": 1024 ** 4}.get(unit, 1)
        total += num * factor
        found = True
    return total if found else None


def _parse_qm_conf(text: str) -> dict[str, int]:
    """Парсит /etc/pve/qemu-server/<id>.conf (формат `key: value` или `key=value`)."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if ":" in line:
            key, val = line.split(":", 1)
        elif "=" in line:
            key, val = line.split("=", 1)
        else:
            continue
        key = key.strip()
        val = val.strip()
        if key in ("cores", "memory", "sockets"):
            try:
                out[key] = int(val.split(",")[0])
            except ValueError:
                continue
    return out


# --- Детекция флагов (чистая функция, тестируется отдельно) -------------------

def _find_guest(status: dict[str, Any], gtype: str, gid: int) -> Optional[dict[str, Any]]:
    for g in status.get("guests", []):
        if g.get("type") == gtype and g.get("id") == gid:
            return g
    return None


def _find_container(guest: dict[str, Any], name: str) -> Optional[dict[str, Any]]:
    for c in guest.get("containers", []):
        if c.get("name") == name:
            return c
    return None


def _container_looping(c: dict[str, Any]) -> bool:
    return (
        c.get("state") == "running"
        and float(c.get("cpu_pct_core", 0.0)) >= LOOP_CPU_PCT
        and float(c.get("disk_io_kbs", 0.0)) < LOOP_DISK_MAX_KBS
    )


def _guest_looping(g: dict[str, Any]) -> bool:
    return (
        g.get("status") == "running"
        and float(g.get("cpu_pct_core", 0.0)) >= LOOP_CPU_PCT
        and float(g.get("disk_io_kbs", 0.0)) < LOOP_DISK_MAX_KBS
    )


def _guest_loop_candidate(g: dict[str, Any]) -> bool:
    """LXC-гейт: высокий CPU не от зацикленного docker-контейнера внутри.
    Если внутри есть контейнер с loop-условием — флаг loop ставится ему,
    а самому LXC не ставим."""
    if not _guest_looping(g):
        return False
    # Проверяем, не объясняет ли зацикленный контейнер нагрузку
    for c in g.get("containers", []):
        if _container_looping(c):
            return False  # нагрузку объясняет контейнер — флаг у контейнера
    return True


def _trailing(history: list[dict[str, Any]], gtype: str, gid: int,
              pred: Any) -> int:
    """Число подряд идущих (включая текущий) замеров, где pred(guest)=True.

    history — прошлые замеры, от старых к новым. Идём с конца (самые свежие).
    """
    count = 0
    for prev in reversed(history):
        g = _find_guest(prev, gtype, gid)
        if g is not None and pred(g):
            count += 1
        else:
            break
    return count


def _trailing_container(history: list[dict[str, Any]], gid: int, name: str) -> int:
    """Подряд замеры, где docker-контейнер зациклен (включая текущий — отдельно)."""
    count = 0
    for prev in reversed(history):
        g = _find_guest(prev, "lxc", gid)
        if g is None:
            break
        c = _find_container(g, name)
        if c is not None and _container_looping(c):
            count += 1
        else:
            break
    return count


def _trailing_container_health(history: list[dict[str, Any]], gid: int,
                               name: str, state: str) -> int:
    count = 0
    for prev in reversed(history):
        g = _find_guest(prev, "lxc", gid)
        if g is None:
            break
        c = _find_container(g, name)
        if c is not None and (c.get("health") or "none") == state:
            count += 1
        else:
            break
    return count


def detect_flags(current: dict[str, Any],
                 history: list[dict[str, Any]]) -> dict[str, Any]:
    """Проставить флаги в current (in-place). history — прошлые замеры.

    Правила — из SCHEMA.md. Возвращает current для удобства.
    """
    for guest in current.get("guests", []):
        gtype = guest.get("type")
        gid = guest.get("id")
        flags: list[str] = guest.setdefault("flags", [])

        if gtype == "lxc":
            # loop по самому LXC (гость): только если нагрузку НЕ объясняет
            # зацикленный docker-контейнер — тогда флаг ставится контейнеру.
            cur_loop = _guest_loop_candidate(guest)
            n = (1 if cur_loop else 0) + _trailing(history, "lxc", gid,
                                                   _guest_loop_candidate)
            if cur_loop and n >= LOOP_MIN_SAMPLES and "loop" not in flags:
                flags.append("loop")

            # hung по неответу
            if guest.get("responsive") is False:
                cnt = 1 + _trailing(history, "lxc", gid,
                                    lambda g: g.get("responsive") is False)
                if cnt >= CT_HUNG_SAMPLES and "ct-hung" not in flags:
                    flags.append("ct-hung")

            # docker-контейнеры внутри: флаги контейнера — в containers[].flags
            for c in guest.get("containers", []):
                cflags: list[str] = c.setdefault("flags", [])
                name = c.get("name", "")
                # loop
                if _container_looping(c):
                    cnt = 1 + _trailing_container(history, gid, name)
                    if cnt >= LOOP_MIN_SAMPLES and "loop" not in cflags:
                        cflags.append("loop")
                # unhealthy
                if (c.get("health") or "none") == "unhealthy":
                    cnt = 1 + _trailing_container_health(history, gid, name, "unhealthy")
                    if cnt >= UNHEALTHY_SAMPLES and "unhealthy" not in cflags:
                        cflags.append("unhealthy")
                # crashloop
                if c.get("state") == "restarting":
                    if "crashloop" not in cflags:
                        cflags.append("crashloop")
                # рост restart_count за окно
                if len(history) >= 2:
                    window = history[-CRASHLOOP_WINDOW:] if len(history) >= CRASHLOOP_WINDOW else history
                    oldest = window[0]
                    og = _find_guest(oldest, "lxc", gid)
                    oc = _find_container(og, name) if og else None
                    if oc is not None:
                        delta = int(c.get("restart_count", 0)) - int(oc.get("restart_count", 0))
                        if delta >= CRASHLOOP_RESTARTS and "crashloop" not in cflags:
                            cflags.append("crashloop")

        elif gtype == "qemu":
            # vm-hung: agent_ok=false N подряд; при null НЕ ставим
            if guest.get("agent_ok") is False:
                cnt = 1 + _trailing(history, "qemu", gid,
                                    lambda g: g.get("agent_ok") is False)
                if cnt >= VM_HUNG_SAMPLES and "vm-hung" not in flags:
                    flags.append("vm-hung")
            # vm-spin: >= 95% N подряд
            if float(guest.get("cpu_pct_core", 0.0)) >= VM_SPIN_PCT:
                cnt = 1 + _trailing(history, "qemu", gid,
                                    lambda g: float(g.get("cpu_pct_core", 0.0)) >= VM_SPIN_PCT)
                if cnt >= VM_SPIN_SAMPLES and "vm-spin" not in flags:
                    flags.append("vm-spin")

    # --- флаги хоста ---
    host_flags: list[str] = current.setdefault("flags", [])
    kev = current.get("kernel_events_10m", {})
    if kev.get("oom", 0) > 0 and "host-oom" not in host_flags:
        host_flags.append("host-oom")
    if kev.get("mce", 0) > 0 and "host-mce" not in host_flags:
        host_flags.append("host-mce")

    # ecc: ue>0 или ce вырос с прошлого замера
    cur_ecc = current.get("ecc", [])
    prev_ecc = {}
    if history:
        for item in history[-1].get("ecc", []):
            prev_ecc[item.get("slot")] = item
    ecc_bad = False
    for item in cur_ecc:
        if int(item.get("ue", 0)) > 0:
            ecc_bad = True
            break
        old = prev_ecc.get(item.get("slot"))
        if old is not None and int(item.get("ce", 0)) > int(old.get("ce", 0)):
            ecc_bad = True
            break
    if ecc_bad and "ecc" not in host_flags:
        host_flags.append("ecc")

    if _temp_high_minutes(current, history) >= TEMP_HIGH_MINUTES and "temp-high" not in host_flags:
        host_flags.append("temp-high")

    return current


def _cpu_temp(sample: dict[str, Any]) -> Optional[float]:
    t = (sample.get("temps_c") or {}).get("cpu")
    return float(t) if isinstance(t, (int, float)) else None


def _sample_time(sample: dict[str, Any]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(sample.get("collected_at") or ""))
    except ValueError:
        return None


def _temp_high_minutes(current: dict[str, Any], history: list[dict[str, Any]]) -> float:
    """Сколько минут подряд (до текущего замера) процессор держится >= TEMP_HIGH_C.
    Замер без температуры или ниже порога обрывает отрезок."""
    t, now = _cpu_temp(current), _sample_time(current)
    if t is None or t < TEMP_HIGH_C or now is None:
        return 0.0
    start = now
    for prev in reversed(history):
        pt, ptime = _cpu_temp(prev), _sample_time(prev)
        if pt is None or pt < TEMP_HIGH_C or ptime is None:
            break
        start = ptime
    return (now - start).total_seconds() / 60.0


# --- История, состояние и запись --------------------------------------------

def load_json(path: str | Path, default: Any) -> Any:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return default


def atomic_write_json(path: str | Path, data: Any) -> None:
    """Атомарная запись: temp в том же каталоге + os.replace (rename)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def build_current(env: Any, prev_raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Собирает один замер. Возвращает (status, new_raw)."""
    c = Collector(env)
    host, ip = c.host_identity()
    lxc_guests, new_raw = c.collect_lxc(prev_raw)
    qemu_guests, qemu_raw = c.collect_qemu(prev_raw)
    new_raw.update(qemu_raw)
    cores = c.cpu_cores()
    mem = c.mem()
    confs = c.guest_configs()
    storages = c.storages()
    status = {
        "schema": 1,
        "host": host,
        "ip": ip,
        "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "uptime_s": c.uptime_s(),
        "cpu_pct": c.cpu_pct(prev_raw, new_raw),
        "load": c.loadavg(),
        "cores": cores,
        "cpu_model": c.cpu_model(),
        "mem": mem,
        "temps_c": c.temps(),
        "ecc": c.ecc(),
        "failed_units": c.failed_units(),
        "kernel_events_10m": c.kernel_events(),
        "guests": lxc_guests + qemu_guests,
        "inventory": [dict(g, started=c.guest_started(g["type"], g["id"])) if g["status"] == "running" else g
                      for g in _inventory_with_snap(c.inventory, confs, storages)],
        "storages": storages,
        "allocation": c.allocation(confs, cores, int(mem.get("total_mb") or 0)),
        "snapshots": c.snapshots(confs),
        "backups": c.backups(prev_raw, new_raw),
        "network": c.network(),
        "cert": c.certificate(),
        "caps": c.caps(),
        "snap_results": c.snap_results(),
        "flags": [],
    }
    cluster = c.cluster_name()
    if cluster:
        status["cluster"] = {"name": cluster}
    return status, new_raw


def run(env: Any, out_path: str | Path, history_in: str | Path,
        history_out: Optional[str | Path] = None,
        raw_state_path: Optional[str | Path] = None,
        update_history: bool = True) -> dict[str, Any]:
    """Полный цикл: собрать -> флаги -> записать status (+history)."""
    history = load_json(history_in, [])
    if not isinstance(history, list):
        history = []
    prev_raw = load_json(raw_state_path, {}) if raw_state_path else {}
    if not isinstance(prev_raw, dict):
        prev_raw = {}

    status, new_raw = build_current(env, prev_raw)
    detect_flags(status, history)

    atomic_write_json(out_path, status)

    if raw_state_path and update_history:
        atomic_write_json(raw_state_path, new_raw)

    if update_history:
        history.append(status)
        history = history[-HISTORY_MAX:]
        hist_target = history_out or (Path(out_path).parent / Path(HISTORY_PATH).name)
        atomic_write_json(hist_target, history)

    return status


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Host Monitor Collector (HM1)")
    parser.add_argument("--out", default=STATUS_PATH, help="путь к status.json")
    parser.add_argument("--history", default=None, help="путь к history.json")
    parser.add_argument("--fake", default=None, metavar="DIR",
                        help="использовать фикстуры из DIR (без Proxmox)")
    parser.add_argument("--raw-state", default=None,
                        help="внутренний файл сырых счётчиков cgroup")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    if args.fake:
        env: Any = FakeEnv(args.fake)
        hist_in = Path(args.history) if args.history else Path(args.fake) / "history.json"
        # В фиктивном режиме фикстуры не трогаем: history только читаем
        status = run(env, out_path, hist_in, update_history=False)
        container_flags = {}
        for g in status.get("guests", []):
            for c in g.get("containers", []):
                key = f"lxc:{g['id']}/{c.get('name')}"
                container_flags[key] = c.get("flags", [])
        print(json.dumps({"ok": True, "fake": args.fake, "out": str(out_path),
                          "flags": status.get("flags", []),
                          "guest_flags": {f"{g['type']}-{g['id']}": g.get("flags", [])
                                          for g in status.get("guests", [])},
                          "container_flags": container_flags},
                         ensure_ascii=False))
        return 0

    hist_out = Path(args.history) if args.history else Path(HISTORY_PATH)
    raw_path = Path(args.raw_state) if args.raw_state else Path(WORKDIR) / ".raw_state.json"
    status = run(RealEnv(), out_path, hist_out, hist_out, raw_path, update_history=True)
    print(f"collected {status.get('host')} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
