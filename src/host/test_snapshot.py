#!/usr/bin/env python3
"""Проверки hm_snapshot.py без Proxmox: python3 test_snapshot.py"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hm_snapshot as hs  # noqa: E402

CONF = {
    "/etc/pve/lxc/101.conf": "arch: amd64\ncores: 2\n\n[pm-20261127-101500]\nsnaptime: 1764238500\n\n[manual]\nsnaptime: 1\n",
    "/etc/pve/qemu-server/100.conf": "cores: 4\nmemory: 4096\n",
    "/etc/pve/lxc/102.conf": "cores: 1\nlock: backup\n\n[pm-20261127-101500]\nsnaptime: 1\n",
    "/etc/pve/lxc/103.conf": "cores: 1\n\n[vzdump]\nsnaptime: 1\n",
}
FAILS = 0


def check(name: str, cond: bool) -> None:
    global FAILS
    print(("PASS " if cond else "FAIL ") + name)
    FAILS += 0 if cond else 1


def read(path: str) -> str:
    if path in CONF:
        return CONF[path]
    raise FileNotFoundError(path)


class Res:
    def __init__(self, rc=0, err=""):
        self.returncode, self.stderr, self.stdout = rc, err, ""


def main() -> int:
    tid = "0123456789abcdef"
    ok, why = hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": 101}, read)
    check("create: допустимое задание", ok is not None and ok["name"].startswith("pm-"))
    check("create: имя из веба игнорируется", hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": 101, "name": "x; rm -rf /"}, read)[0]["name"].startswith("pm-"))
    check("неизвестный гость", hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": 999}, read)[1] == "unknown_guest")
    check("лишний ключ", hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": 101, "cmd": "x"}, read)[1] == "invalid")
    check("чужое действие", hs.validate({"task": tid, "action": "rollback", "type": "lxc", "vmid": 101}, read)[1] == "invalid")
    check("vmid строкой", hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": "101"}, read)[1] == "invalid")
    check("vmid bool", hs.validate({"task": tid, "action": "create", "type": "lxc", "vmid": True}, read)[1] == "invalid")
    check("плохой task", hs.validate({"task": "../x", "action": "create", "type": "lxc", "vmid": 101}, read)[1] == "invalid")
    check("delete не-pm снимка (manual), который есть в конфиге, отклонён",
          hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 101, "name": "manual"}, read) == (None, "not_pm_snapshot"))
    check("delete vzdump запрещён", hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 103, "name": "vzdump"}, read)[1] == "protected_snapshot")
    for bad in ("-force", "a b", "x;rm", "../x", "a" * 41, "", "1abc"):
        check(f"delete: недопустимое имя {bad[:12]!r}", hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 101, "name": bad}, read)[1] == "invalid")
    check("delete ручного, которого нет в конфиге", hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 101, "name": "manual2"}, read)[1] == "not_pm_snapshot")
    check("delete несуществующего pm-", hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 101, "name": "pm-20200101-000000"}, read)[1] == "no_such_snapshot")
    d, _ = hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 101, "name": "pm-20261127-101500"}, read)
    check("delete своего снимка", d is not None and hs.build_cmd(d) == ["pct", "delsnapshot", "101", "pm-20261127-101500"])
    check("гость под lock (идёт копия) → отказ",
          hs.validate({"task": tid, "action": "delete", "type": "lxc", "vmid": 102, "name": "pm-20261127-101500"}, read)[1] == "locked")
    check("lock в секции снимка не мешает",
          hs._is_locked("cores: 1\n\n[pm-x]\nlock: snapshot\n") is False)
    c, _ = hs.validate({"task": tid, "action": "create", "type": "qemu", "vmid": 100}, read)
    check("qm snapshot argv", hs.build_cmd(c)[:3] == ["qm", "snapshot", "100"] and "--vmstate" not in hs.build_cmd(c))

    with tempfile.TemporaryDirectory() as tmp:
        res_p, st_p, log_p = (os.path.join(tmp, n) for n in ("r.json", "s.json", "a.log"))
        calls = []
        runner = lambda argv: (calls.append(argv), Res())[1]  # noqa: E731
        kw = dict(runner=runner, read=read, results_path=res_p, state_path=st_p, log_path=log_p)
        out = hs.run_tasks([{"task": tid, "action": "create", "type": "lxc", "vmid": 101}], mark=os.path.join(tmp, "nomark"), **kw)
        check("без метки ничего не выполняется", out == [] and calls == [])

        orig = hs.allowed
        hs.allowed = lambda mark=None: True
        try:
            out = hs.run_tasks([{"task": tid, "action": "create", "type": "lxc", "vmid": 101}], **kw)
            check("с меткой выполняется pct snapshot", len(calls) == 1 and calls[0][:3] == ["pct", "snapshot", "101"] and out[0]["ok"])
            out = hs.run_tasks([{"task": tid, "action": "create", "type": "lxc", "vmid": 101}], **kw)
            check("повтор того же task не выполняется", len(calls) == 1 and out == [])
            many = [{"task": f"{i:016x}", "action": "create", "type": "lxc", "vmid": 101} for i in range(1, 4)]
            out = hs.run_tasks(many, **kw)
            check("за раз не больше двух заданий", len(out) == 2)
            for i in range(4, 12, 2):
                hs.run_tasks([{"task": f"{i:016x}", "action": "create", "type": "lxc", "vmid": 101},
                              {"task": f"{i + 1:016x}", "action": "create", "type": "lxc", "vmid": 101}], **kw)
            results = json.loads(Path(res_p).read_text())
            check("не больше 6 в час (rate_limited)", len(calls) == 6 and any(r["msg"] == "rate_limited" for r in results))
            check("итоги ограничены 20 записями", len(results) <= 20)
            check("журнал действий пишется", Path(log_p).read_text().count("snapshot create") >= 6)
            check("не список — пусто", hs.run_tasks({"task": tid}, **kw) == [])
        finally:
            hs.allowed = orig

        reqdir = os.path.join(tmp, "req")
        os.mkdir(reqdir)
        good = "fedcba9876543210"
        Path(reqdir, f"snap-{good}.json").write_text(json.dumps({"task": good, "action": "create", "type": "lxc", "vmid": 101}))
        Path(reqdir, "snap-0000000000000001.json").write_text(json.dumps({"task": "0000000000000002", "action": "create", "type": "lxc", "vmid": 101}))
        Path(reqdir, "snap-big.json").write_text("x" * 1000)
        os.symlink("/etc/passwd", os.path.join(reqdir, "snap-1111111111111111.json"))
        Path(reqdir, ".snap-abc.tmp").write_text("{}")
        Path(reqdir, "smart-aaaa.json").write_text("{}")
        fifo = "2222222222222222"
        has_fifo = hasattr(os, "mkfifo")
        if has_fifo:
            os.mkfifo(os.path.join(reqdir, f"snap-{fifo}.json"))
        dname = os.path.join(reqdir, "snap-3333333333333333.json")
        os.mkdir(dname)
        Path(dname, "inner").write_text("x")
        tasks = hs.read_request_dir(reqdir)
        left = sorted(n for n in os.listdir(reqdir) if not n.startswith(".rejected-"))
        check("из папки берётся только корректный файл", [t["task"] for t in tasks] == [good])
        check("все snap-* удалены, чужие файлы на месте", left == [".snap-abc.tmp", "smart-aaaa.json"])
        check("FIFO и каталог snap-* не блокируют и не остаются под snap-*",
              not any(n.startswith("snap-") for n in os.listdir(reqdir)))
        check("непустой каталог переименован, а не потерян",
              any(n.startswith(".rejected-snap-3333") for n in os.listdir(reqdir)))
    print(f"\nИТОГО: провалов {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
