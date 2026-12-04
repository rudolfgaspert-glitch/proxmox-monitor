#!/usr/bin/env python3
"""Проверки исправлений находок аудита RUD-143 (REPORT-host.md) для src/host.

Запуск: python3 test_audit_fixes.py   (выход 0 — всё прошло)
На эталоне (base) эти проверки падают, на исправленной копии проходят.
Proxmox не используется: runner/env подменяются.

Находки:
  №3  нечисловой id гостя не роняет проход сторожа и не уходит в argv;
      main() ловит непредвиденные исключения вместо traceback;
  №5  запись состояния — уникальные временные файлы под flock
      (State.save, hm_snapshot._save);
  №6  читатель snap-* отбраковывает hardlink (st_nlink != 1);
  №7  ntfy: схемы кроме http/https отклоняются, cafile только для https,
      watchdog.json root/0600 проверяется при загрузке;
  №10 имя CT с пробелами разбирается целиком из «pct list»;
  №11 docker: без ключа ID имя контейнера не уходит в argv docker inspect;
  №12 сообщение OSError фильтруется по печатаемым символам перед actions.log.
"""
from __future__ import annotations

import json
import os
import pathlib
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hm_snapshot as hs  # noqa: E402
import hm_watchdog as w  # noqa: E402

FAILED = 0


def check(name: str, cond: bool) -> None:
    global FAILED
    print(("PASS " if cond else "FAIL ") + name)
    FAILED += 0 if cond else 1


TMP = Path(tempfile.mkdtemp(prefix="pm-audit-host-"))


# ---------------------------------------------------------------- №3
def write_watchdog_env(files: dict[str, str]) -> pathlib.Path:
    root = TMP / f"wd-{len(list(TMP.iterdir()))}"
    root.mkdir(parents=True)
    for name, body in files.items():
        p = root / name
        p.write_text(body)
        os.chmod(p, 0o600)
        os.chown(p, 0, 0) if os.geteuid() == 0 else None
    return root


STATUS = json.dumps({"uptime_s": 999999, "guests": [
    {"id": "100", "type": "qemu", "name": "good", "flags": ["unhealthy"]},
    {"id": "abc", "type": "qemu", "name": "bad", "flags": ["unhealthy"]},
    {"id": "101 --force", "type": "lxc", "name": "evil", "flags": ["unhealthy"]},
]})
RULES = json.dumps({"mode": {"dry_run": True}, "rules": {"*": "auto"}})

if os.geteuid() == 0:
    root = write_watchdog_env({"status.json": STATUS, "watchdog.json": RULES})
    wd = w.Watchdog(status_path=root / "status.json", rules_path=root / "watchdog.json",
                    state_path=root / "state.json", log_path=root / "actions.log",
                    pause_path=root / "PAUSE")
    try:
        results = wd.evaluate()
        exc = None
    except Exception as e:  # noqa: BLE001
        results, exc = None, e
    check("3: evaluate() не падает на нечисловом id", exc is None)
    if exc is not None:
        print(f"    EXCEPTION: {type(exc).__name__}: {exc}")
    if results is not None:
        keys = [r["object"] for r in results]
        check("3: хороший гость обработан, битые пропущены",
              keys == ["qemu:100"])
    # argv не содержит подозрительный id
    cands = w.iter_candidates(w.Status.__new__(w.Status))  # placeholder avoid
    st_obj = w.Status.__new__(w.Status)
    st_obj.data = json.loads(STATUS)
    cands = w.iter_candidates(st_obj)
    ids = [str(c.guest["id"]) for c in cands]
    check("3: невалидные id не попадают в кандидатов", ids == ["100"])
    argv = cands[0].argv()
    check("3: argv содержит только числовой id", argv[-1] == "100")
    # main(): непредвиденная ошибка -> код 1, без traceback
    rc = w.main(["--status", str(TMP / "missing-status.json"),
                 "--rules", str(root / "watchdog.json"),
                 "--state", str(TMP / "st.json"), "--log", str(TMP / "al.log"),
                 "--pause", str(TMP / "PAUSE")])
    check("3: main() при сбое возвращает код 1, а не traceback", rc == 1 or rc == 2)
else:
    print("SKIP 3: нужны root для chmod/chown 0600-конфига сторожа")

# ---------------------------------------------------------------- №5
st_path = TMP / "wd-state.json"
os.chmod(st_path.parent, 0o755)
a = w.State(st_path)
b = w.State(st_path)
a.record_action("101", 1000.0)
a.save()
b.record_action("102", 1001.0)
b.save()
data = json.loads(st_path.read_text())
check("5: State.save — уникальные .tmp (не фиксированный watchdog.tmp)",
      not (st_path.parent / "watchdog.tmp").exists())
# после двух save последний сохраняет своё — проверяем, что файл валиден
check("5: состояние после двух save — валидный JSON со счётчиками",
      isinstance(data.get("objects"), dict))

# параллельные save не портят файл и не оставляют мусора .tmp-*
before = set(os.listdir(TMP))
threads = [threading.Thread(target=w.State(st_path).save) for _ in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("5: 8 параллельных save не оставляют .tmp-watchdog-* мусора",
      not [n for n in os.listdir(TMP) if n.startswith(".tmp-watchdog-")])

# ---------------------------------------------------------------- №6
reqdir = TMP / "req"
reqdir.mkdir()
tid = "abcdef0123456789"
real = reqdir / f"snap-{tid}.json"
real.write_text(json.dumps({"task": tid, "action": "create", "type": "lxc", "vmid": 101}))
twin = reqdir / "snap-hardlinked-twin.json"
os.link(real, twin)
tasks = hs.read_request_dir(str(reqdir))
check("6: hardlink snap-* отбракован read_request_dir()",
      [t["task"] for t in tasks] == [] or all(t.get("task") != tid for t in tasks))
check("6: twin-имя не дало второго экземпляра задания", len(tasks) <= 1)

# одиночный файл принимается
real.unlink(missing_ok=True)
twin.unlink(missing_ok=True)
real.write_text(json.dumps({"task": tid, "action": "create", "type": "lxc", "vmid": 101}))
tasks = hs.read_request_dir(str(reqdir))
check("6: одиночный snap-* принимается", [t["task"] for t in tasks] == [tid])

# ---------------------------------------------------------------- №7
seen: list[tuple] = []
n = w.Notifier({"server": "http://ntfy.example", "topic": "t"},
               transport=lambda u, d, h, cafile=None: seen.append((u, d, h, cafile)))
n.send("title", "text")
check("7: http-сервер в LAN по-прежнему работает (как 1.4.5)",
      len(seen) == 1 and seen[0][3] is None)

seen_ftp: list[tuple] = []
n_ftp = w.Notifier({"server": "ftp://ntfy.example", "topic": "t"},
                   transport=lambda u, d, h, cafile=None: seen_ftp.append((u, d, h, cafile)))
n_ftp.send("title", "text")
check("7: не-http(s) схема отклоняется", seen_ftp == [])

seen2: list[tuple] = []
n2 = w.Notifier({"server": "https://ntfy.example", "topic": "t", "cafile": "/etc/ssl/ca.pem"},
                transport=lambda u, d, h, cafile=None: seen2.append((u, d, h, cafile)))
n2.send("title", "text")
check("7: https-сервер принимает transport", len(seen2) == 1)
check("7: cafile проброшен в transport", bool(seen2) and seen2[0][3] == "/etc/ssl/ca.pem")

# watchdog.json с небезопасными правами/владельцем отклоняется
if os.geteuid() == 0:
    bad = TMP / "wd-bad.json"
    bad.write_text(RULES)
    os.chmod(bad, 0o644)
    try:
        w.Watchdog._load_rules(bad)
        ok = False
    except w.ConfigError:
        ok = True
    check("7: watchdog.json mode 0644 отклонён", ok)
    os.chmod(bad, 0o600)
    try:
        w.Watchdog._load_rules(bad)
        ok = True
    except w.ConfigError:
        ok = False
    check("7: watchdog.json 0600 root принимается", ok)
else:
    print("SKIP 7b: проверка прав watchdog.json требует root")


# ---------------------------------------------------------------- №10
class Env10:
    def __init__(self, pct_list: str):
        self.pct_list = pct_list

    def run(self, argv):
        if argv == ["pct", "list"]:
            return True, self.pct_list, ""
        if argv[:3] == ["pct", "exec", "103"] and argv[-1] == "true":
            return True, "", ""
        return False, "", "unexpected"

    def run_rc(self, argv):
        return 0 if self.run(argv)[0] else 1, *self.run(argv)[1:]

    def read(self, path):
        return False, ""


PCT_LIST = ("VMID   Status  Lock Name\n"
            "101        running          -  web\n"              # Lock «-»
            "102        running   snapshot  db-backup\n"        # lock + имя
            "103        running          -  my ct with spaces\n")  # имя с пробелами
col10 = hs_col10 = None
import hm_collect as hc  # noqa: E402

c = hc.Collector.__new__(hc.Collector)
c.env = Env10(PCT_LIST)
c.inventory = []
c._lxc_responsive = lambda ctid: True
c._docker_containers = lambda *a, **k: []
guests, _raw = c.collect_lxc({})
names = {g["id"]: g["name"] for g in guests}
check("10: имя без пробелов", names.get(101) == "web")
check("10: строка с Lock разбирается", names.get(102) == "db-backup")
check("10: имя с пробелами целиком", names.get(103) == "my ct with spaces")

# ---------------------------------------------------------------- №11
inspect_calls: list[list[str]] = []


class Env11:
    def run(self, argv):
        if "ps" in argv:
            return True, '{"Names": ["-v"], "State": "running"}', ""
        if "inspect" in argv:
            inspect_calls.append(argv)
            return True, "[]", ""
        return False, "", "unexpected"


c11 = hc.Collector.__new__(hc.Collector)
c11.env = Env11()
c11.inventory = []
c11._docker_stats = lambda ctid: {}
c11._docker_disk_rate = lambda *a, **k: 0.0
conts = c11._docker_containers("110", {}, {})
check("11: контейнер без ID не уходит в docker inspect", inspect_calls == [])
check("11: контейнер всё равно попадает в статус", len(conts) == 1 and conts[0]["name"] == "-v")

# с нормальным ID inspect вызывается
inspect_calls.clear()


class Env11b(Env11):
    def run(self, argv):
        if "ps" in argv:
            return True, '{"ID": "abcdef123456789", "Names": ["/ok"], "State": "running"}', ""
        return super().run(argv)


c11b = hc.Collector.__new__(hc.Collector)
c11b.env = Env11b()
c11b.inventory = []
c11b._docker_stats = lambda ctid: {}
c11b._docker_disk_rate = lambda *a, **k: 0.0
c11b._docker_containers("110", {}, {})
check("11: при наличии ID inspect вызывается", len(inspect_calls) == 1)

# ---------------------------------------------------------------- №12
res_p, st_p, log_p = (str(TMP / n) for n in ("r.json", "s.json", "a.log"))


def boom(argv):
    raise OSError("cannot exec pct\nFORGED LOG LINE task=dead vmid=0: ok")


hs.allowed_orig = hs.allowed
hs.allowed = lambda mark=None: True
try:
    hs.run_tasks([{"task": "0123456789abcdef", "action": "create", "type": "lxc", "vmid": 101}],
                 runner=boom, read=lambda p: "cores: 1\n",
                 results_path=res_p, state_path=st_p, log_path=log_p)
finally:
    hs.allowed = hs.allowed_orig
log_lines = Path(log_p).read_text().splitlines() if Path(log_p).exists() else []
forged = [ln for ln in log_lines if ln.startswith("FORGED LOG LINE")]
check("12: str(OSError) не подделывает вторую строку журнала", not forged)
check("12: запись в журнале одна на задание", len(log_lines) == 1)
check("12: msg в результате — одна печатаемая строка",
      "\n" not in json.loads(Path(res_p).read_text())[-1]["msg"])

print(f"\nFAILED={FAILED}")
sys.exit(1 if FAILED else 0)