#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Тесты сборщика внешних NAS. Запуск: python3 tests/test_snmp_collect.py
Ответы NAS — записанные значения OID (как их печатает net-snmp), без сети.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collectors"))
import snmp_collect as sc  # noqa: E402

FAILS = 0
PASSES = 0


def check(name: str, cond: bool) -> None:
    global FAILS, PASSES
    print(("PASS " if cond else "FAIL ") + name)
    if cond:
        PASSES += 1
    else:
        FAILS += 1


S, Q = sc.SYNO, sc.QNAP
IFACES = {
    ".1.3.6.1.2.1.2.2.1.2.1": '"lo"', ".1.3.6.1.2.1.2.2.1.8.1": "1",
    ".1.3.6.1.2.1.2.2.1.2.2": '"eth0"', ".1.3.6.1.2.1.2.2.1.8.2": "1",
    ".1.3.6.1.2.1.2.2.1.5.2": "1000000000",
    ".1.3.6.1.2.1.2.2.1.2.3": '"eth1"', ".1.3.6.1.2.1.2.2.1.8.3": "2",
}

SYNOLOGY = {
    sc.SYS_DESCR: '"Linux nas 4.4.302+ #69057 SMP x86_64"', sc.SYS_UPTIME: "123456789",
    f"{S}.1.1.0": "1", f"{S}.1.2.0": "41", f"{S}.1.4.1.0": "1", f"{S}.1.4.2.0": "1",
    f"{S}.1.5.1.0": '"DS920+"', f"{S}.1.5.2.0": '"20A0ABCDEF"', f"{S}.1.5.3.0": '"DSM 7.2.1-69057"',
    **{f"{S}.2.1.1.2.{i}": f'"Disk {i + 1}"' for i in range(4)},
    **{f"{S}.2.1.1.3.{i}": '"WD40EFZX"' for i in range(4)},
    **{f"{S}.2.1.1.5.{i}": "1" for i in range(4)},
    **{f"{S}.2.1.1.6.{i}": str(32 + i) for i in range(4)},
    **{f"{S}.2.1.1.13.{i}": "1" for i in range(4)},
    f"{S}.3.1.1.2.0": '"Volume 1"', f"{S}.3.1.1.3.0": "1",
    f"{S}.3.1.1.4.0": str(6 * 1024 ** 4), f"{S}.3.1.1.5.0": str(10 * 1024 ** 4),
    f"{S}.3.1.1.2.1": '"Volume 2"', f"{S}.3.1.1.3.1": "1",
    f"{S}.3.1.1.4.1": str(4 * 1024 ** 4), f"{S}.3.1.1.5.1": str(5 * 1024 ** 4),
    **IFACES,
}

QNAP = {
    sc.SYS_DESCR: '"Linux TS-453D 5.10.60-qnap"', sc.SYS_UPTIME: "8640000",
    f"{Q}.12.0": '"TS-453D"', f"{Q}.5.0": '"52 C/125 F"', f"{Q}.6.0": '"38 C/100 F"',
    f"{Q}.15.1.2.1": '"System FAN 1"', f"{Q}.15.1.3.1": '"1180 RPM"',
    f"{Q}.11.1.2.1": '"HDD1"', f"{Q}.11.1.3.1": '"36 C/96 F"', f"{Q}.11.1.4.1": "0",
    f"{Q}.11.1.5.1": '"ST4000VN008"', f"{Q}.11.1.7.1": '"GOOD"',
    f"{Q}.11.1.2.2": '"HDD2"', f"{Q}.11.1.3.2": '"37 C/98 F"', f"{Q}.11.1.4.2": "0",
    f"{Q}.11.1.5.2": '"ST4000VN008"', f"{Q}.11.1.7.2": '"GOOD"',
    f"{Q}.11.1.2.3": '"HDD3"', f"{Q}.11.1.4.3": "-5",
    f"{Q}.17.1.2.1": '"DataVol1"', f"{Q}.17.1.3.1": '"EXT4"',
    f"{Q}.17.1.4.1": '"3.58 TB"', f"{Q}.17.1.5.1": '"1.20 TB"', f"{Q}.17.1.6.1": '"Ready"',
    **IFACES,
}

GENERIC = {
    sc.SYS_DESCR: '"FreeBSD truenas 13.0"', sc.SYS_UPTIME: "500",
    f"{sc.HR_STORAGE_ENTRY}.2.1": ".1.3.6.1.2.1.25.2.1.2", f"{sc.HR_STORAGE_ENTRY}.3.1": '"Physical memory"',
    f"{sc.HR_STORAGE_ENTRY}.4.1": "1024", f"{sc.HR_STORAGE_ENTRY}.5.1": "100", f"{sc.HR_STORAGE_ENTRY}.6.1": "50",
    f"{sc.HR_STORAGE_ENTRY}.2.31": sc.HR_FIXED_DISK, f"{sc.HR_STORAGE_ENTRY}.3.31": '"/mnt/tank"',
    f"{sc.HR_STORAGE_ENTRY}.4.31": "4096", f"{sc.HR_STORAGE_ENTRY}.5.31": str(1000 * 262144),
    f"{sc.HR_STORAGE_ENTRY}.6.31": str(850 * 262144),
    **IFACES,
}


class Fake:
    """Подмена net-snmp: get — значение OID, walk — все OID поддерева."""

    def __init__(self, oids: dict[str, str] | None):
        self.oids = oids
        self.calls: list[list[str]] = []
        self.env: dict | None = None
        self.confs: list[tuple[str, int, str]] = []   # (путь, права, содержимое)

    def __call__(self, argv, env=None):
        self.calls.append(list(argv))
        self.env = env
        if env and env.get("SNMPCONFPATH"):
            p = os.path.join(env["SNMPCONFPATH"], "snmp.conf")
            if os.path.exists(p):
                self.confs.append((p, stat.S_IMODE(os.stat(p).st_mode),
                                   Path(p).read_text(encoding="utf-8")))
        if self.oids is None:
            return False, "", "Timeout: No Response from 10.0.0.1"
        oid = argv[-1]
        if argv[0] == "snmpget":
            return (True, self.oids[oid] + "\n", "") if oid in self.oids else \
                (True, "No Such Object available on this agent at this OID\n", "")
        lines = [f"{k} = {v}" for k, v in self.oids.items() if k.startswith(oid + ".")]
        return True, "\n".join(lines) + "\n", ""


def collect(oids, profile="synology", **extra):
    fake = Fake(oids)
    orig = sc.run_snmp_cmd
    sc.run_snmp_cmd = fake
    try:
        nas = {"key": "t1", "host": "10.0.0.5", "profile": profile,
               **(extra or {"v2c": {"community": "c0mmunity-x"}})}
        return sc.collect_nas(nas), fake
    finally:
        sc.run_snmp_cmd = orig


V3 = {"v3": {"user": "monitor", "auth_proto": "SHA-256", "auth_key": "AuthKey-12345",
             "priv_proto": "AES", "priv_key": "PrivKey-67890"}}


def test_synology():
    r, fake = collect(SYNOLOGY)
    check("synology: reachable", r["reachable"] is True)
    check("synology: model DS920+", r.get("model") == "DS920+")
    check("synology: serial", r.get("serial") == "20A0ABCDEF")
    check("synology: firmware", r.get("firmware") == "DSM 7.2.1-69057")
    check("synology: uptime 1234567 s", r.get("uptime_s") == 1234567)
    check("synology: system temp 41", r.get("temps_c") == {"system": 41})
    check("synology: 2 fans ok", [f["status"] for f in r.get("fans", [])] == ["ok", "ok"])
    disks = r.get("disks", [])
    check("synology: 4 disks", len(disks) == 4)
    check("synology: disk slot name", disks and disks[0]["slot"] == "Disk 1")
    check("synology: disk temp", disks and disks[3]["temp_c"] == 35)
    check("synology: disks ok + smart ok", all(d["status"] == "ok" and d["smart"] == "ok" for d in disks))
    vols = r.get("volumes", [])
    check("synology: 2 volumes", len(vols) == 2)
    check("synology: volume 1 = 40% of 10240 GB", vols and vols[0]["pct"] == 40 and vols[0]["total_gb"] == 10240)
    check("synology: volume 2 = 20%", len(vols) > 1 and vols[1]["pct"] == 20)
    check("synology: ifaces without lo", [i["name"] for i in r.get("ifaces", [])] == ["eth0", "eth1"])
    check("synology: eth0 up 1000 Mbit", r["ifaces"][0] == {"name": "eth0", "up": True, "speed_mbps": 1000})
    check("synology: only insecure-v2c flag", r["flags"] == ["insecure-v2c"])
    check("synology: walk uses -OnQetU", any(c[0] == "snmpbulkwalk" and "-OnQetU" in c for c in fake.calls))
    check("synology: get uses -Oqvet", any(c[0] == "snmpget" and "-Oqvet" in c for c in fake.calls))
    check("synology: no shell, argv list", all(isinstance(c, list) and c[0] in ("snmpget", "snmpbulkwalk")
                                               for c in fake.calls))


def test_synology_problems():
    def variant(**over):
        d = dict(SYNOLOGY)
        d.update(over)
        return collect(d)[0]["flags"]
    check("synology: disk crashed → disk-fail", "disk-fail" in variant(**{f"{S}.2.1.1.5.2": "5"}))
    check("synology: health failing → disk-fail", "disk-fail" in variant(**{f"{S}.2.1.1.13.1": "4"}))
    check("synology: health warning → disk-warn", "disk-warn" in variant(**{f"{S}.2.1.1.13.0": "2"}))
    check("synology: RAID degrade → raid-degraded", "raid-degraded" in variant(**{f"{S}.3.1.1.3.0": "11"}))
    check("synology: RAID repairing → raid-degraded", "raid-degraded" in variant(**{f"{S}.3.1.1.3.0": "2"}))
    check("synology: RAID crashed → raid-failed", "raid-failed" in variant(**{f"{S}.3.1.1.3.1": "12"}))
    check("synology: RAID scrubbing → no flag", variant(**{f"{S}.3.1.1.3.0": "13"}) == ["insecure-v2c"])
    check("synology: disk 58 °C → temp-high", "temp-high" in variant(**{f"{S}.2.1.1.6.0": "58"}))
    check("synology: volume 92% → volume-90", "volume-90" in variant(**{f"{S}.3.1.1.4.0": str(int(0.08 * 10 * 1024 ** 4))}))
    check("synology: volume 85% → volume-80", "volume-80" in variant(**{f"{S}.3.1.1.4.0": str(int(0.15 * 10 * 1024 ** 4))}))
    check("synology: fan failed → fan-fail", "fan-fail" in variant(**{f"{S}.1.4.2.0": "2"}))
    check("synology: system failed → system-fail", "system-fail" in variant(**{f"{S}.1.1.0": "2"}))


def test_qnap():
    r, _ = collect(QNAP, "qnap")
    check("qnap: reachable", r["reachable"] is True)
    check("qnap: model TS-453D", r.get("model") == "TS-453D")
    check("qnap: temps parsed from «52 C/125 F»", r.get("temps_c") == {"cpu": 52, "system": 38})
    check("qnap: fan rpm 1180", r.get("fans") == [{"name": "System FAN 1", "rpm": 1180, "status": "ok"}])
    disks = r.get("disks", [])
    check("qnap: empty slot skipped → 2 disks", len(disks) == 2)
    check("qnap: disk ok, SMART GOOD → ok", all(d["status"] == "ok" and d["smart"] == "ok" for d in disks))
    check("qnap: disk temp 36", disks and disks[0]["temp_c"] == 36)
    v = (r.get("volumes") or [{}])[0]
    check("qnap: volume 3.58 TB, used 2.38 TB = 66%", v.get("total_gb") == 3666 and v.get("pct") == 66)
    check("qnap: volume Ready → ok", v.get("status") == "ok")
    check("qnap: no problem flags", r["flags"] == ["insecure-v2c"])

    def variant(**over):
        d = dict(QNAP)
        d.update(over)
        return collect(d, "qnap")[0]["flags"]
    check("qnap: hdStatus -9 rwError → disk-fail", "disk-fail" in variant(**{f"{Q}.11.1.4.2": "-9"}))
    check("qnap: SMART Abnormal → disk-fail", "disk-fail" in variant(**{f"{Q}.11.1.7.1": '"Abnormal"'}))
    check("qnap: SMART Warning → disk-warn", "disk-warn" in variant(**{f"{Q}.11.1.7.1": '"Warning"'}))
    check("qnap: volume Degraded → raid-degraded", "raid-degraded" in variant(**{f"{Q}.17.1.6.1": '"Degraded"'}))
    check("qnap: volume Rebuilding → raid-degraded", "raid-degraded" in variant(**{f"{Q}.17.1.6.1": '"Rebuilding..."'}))
    check("qnap: fan 0 RPM → fan-fail", "fan-fail" in variant(**{f"{Q}.15.1.3.1": '"0 RPM"'}))


def test_generic():
    r, _ = collect(GENERIC, "generic")
    check("generic: model from sysDescr", r.get("model") == "FreeBSD truenas 13.0")
    vols = r.get("volumes", [])
    check("generic: only fixed disks → 1 volume", len(vols) == 1 and vols[0]["name"] == "/mnt/tank")
    check("generic: 1000 GB, 85%", vols and vols[0]["total_gb"] == 1000 and vols[0]["pct"] == 85)
    check("generic: volume-80 flag", "volume-80" in r["flags"])


def test_unreachable():
    r, fake = collect(None)
    check("unreachable: reachable=false", r["reachable"] is False)
    check("unreachable: nas-unreachable flag", "nas-unreachable" in r["flags"])
    check("unreachable: stops after first request", len(fake.calls) == 1)


def test_v2c_secrets():
    _r, fake = collect(SYNOLOGY)
    argv = " ".join(" ".join(c) for c in fake.calls)
    check("v2c: community not in argv", "c0mmunity-x" not in argv and "-c" not in argv.split())
    check("v2c: conf has defCommunity", fake.confs and "defCommunity c0mmunity-x" in fake.confs[0][2])
    check("v2c: conf mode 600", os.name != "posix" or fake.confs and all(m == 0o600 for _p, m, _c in fake.confs))
    check("v2c: conf removed after poll", fake.confs and not os.path.exists(fake.confs[0][0]))
    check("v2c: conf dir removed", fake.confs and not os.path.exists(os.path.dirname(fake.confs[0][0])))


def test_v3():
    r, fake = collect(SYNOLOGY, **V3)
    argv = " ".join(" ".join(c) for c in fake.calls)
    check("v3: reachable", r["reachable"] is True)
    check("v3: argv has -v 3 -l authPriv", all("-v 3 -l authPriv" in " ".join(c) for c in fake.calls))
    check("v3: no keys or user in argv", not any(s in argv for s in ("AuthKey-12345", "PrivKey-67890", "monitor")))
    conf = fake.confs[0][2] if fake.confs else ""
    for line in ("defSecurityName monitor", "defAuthType SHA-256", "defAuthPassphrase AuthKey-12345",
                 "defPrivType AES", "defPrivPassphrase PrivKey-67890", "defSecurityLevel authPriv",
                 "defVersion 3"):
        check(f"v3: conf has «{line.split()[0]}»", line in conf)
    check("v3: conf mode 600", os.name != "posix" or fake.confs and all(m == 0o600 for _p, m, _c in fake.confs))
    check("v3: conf removed", fake.confs and not os.path.exists(fake.confs[0][0]))
    check("v3: no insecure-v2c flag", "insecure-v2c" not in r["flags"])
    check("v3: snmp_version 3", r.get("snmp_version") == "3")
    check("v3: env has only safe vars", fake.env is not None and set(fake.env) <=
          {"PATH", "LANG", "LC_ALL", "TZ", "SNMPCONFPATH", "SNMP_PERSISTENT_DIR", "MIBS", "HOME"})


def test_validation():
    base = {"key": "nas1", "host": "10.0.0.5", "profile": "synology"}

    def errs(**kw):
        return sc.validate_nas({**base, **kw})
    check("valid v3 accepted", errs(**V3) == [])
    check("valid v2c accepted", errs(v2c={"community": "abc"}) == [])
    check("public 8.8.8.8 rejected", any("public address" in e for e in errs(host="8.8.8.8", **V3)))
    check("hostname rejected", any("IPv4" in e for e in errs(host="nas.local", **V3)))
    check("bad key rejected", bool(errs(key="../etc", **V3)))
    check("unknown profile rejected", bool(errs(profile="truenas", **V3)))
    check("both v2c and v3 rejected", bool(errs(v2c={"community": "abc"}, **V3)))
    check("no auth rejected", bool(errs()))
    check("MD5 auth rejected", bool(errs(v3={**V3["v3"], "auth_proto": "MD5"})))
    check("DES priv rejected", bool(errs(v3={**V3["v3"], "priv_proto": "DES"})))
    check("short v3 key rejected", bool(errs(v3={**V3["v3"], "auth_key": "short"})))
    check("newline in secret rejected (conf injection)",
          bool(errs(v3={**V3["v3"], "priv_key": "Abcdefgh\ndefVersion 1"})))
    check("space in community rejected", bool(errs(v2c={"community": "a b"})))
    check("bad v3 user rejected", bool(errs(v3={**V3["v3"], "user": "mon itor"})))
    ok, e = sc.validate_config({"nas": [{**base, **V3}, {**base, **V3}]})
    check("duplicate key rejected", not ok and any("duplicate" in x for x in e))


def test_state_dir_run():
    with tempfile.TemporaryDirectory() as d:
        state = Path(d)
        (state / "snmp-nas.json").write_text(json.dumps({"nas": [
            {"key": "syno", "host": "10.0.0.5", "profile": "synology", "v3": {"user": "monitor"}},
            {"key": "bad", "host": "8.8.8.8", "profile": "qnap", "v2c": True},
        ]}))
        (state / "snmp-secrets.json").write_text(json.dumps({"syno": V3, "bad": {"v2c": {"community": "x"}}}))
        cfg = sc.config_from_state_dir(state)
        check("state-dir: secrets merged", cfg["nas"][0]["v3"]["priv_key"] == "PrivKey-67890")
        fake = Fake(SYNOLOGY)
        orig = sc.run_snmp_cmd
        sc.run_snmp_cmd = fake
        try:
            failures, errors = sc.run(cfg, state / "snmp")
        finally:
            sc.run_snmp_cmd = orig
        out = state / "snmp" / "syno.json"
        check("state-dir: good NAS written", out.exists())
        check("state-dir: bad NAS skipped, counted", failures == 1 and not (state / "snmp" / "bad.json").exists())
        check("state-dir: error names public address", any("public" in e for e in errors))
        if out.exists():
            data = json.loads(out.read_text())
            check("state-dir: file key matches", data.get("key") == "syno")
            check("state-dir: no secrets in data file", "PrivKey" not in out.read_text() and "AuthKey" not in out.read_text())
            if os.name == "posix":
                check("state-dir: data file mode 640", stat.S_IMODE(out.stat().st_mode) == 0o640)
        check("state-dir: no temp files left", not list((state / "snmp").glob(".tmp-*")))
        check("state-dir: empty config → exit 0", sc.main(["--state-dir", str(state / "nope")]) == 0)


def test_parsers():
    check("size 1.79 TB", round(sc.size_to_gb("1.79 TB")) == 1833)
    check("size 512 GB", sc.size_to_gb("512 GB") == 512)
    check("size garbage → None", sc.size_to_gb("n/a") is None)
    check("int from «45 C/113 F»", sc.to_int("45 C/113 F") == 45)
    check("table ignores foreign OIDs", sc.parse_table(".1.3.6.1.2.1.2.2.1.2.1 = \"eth0\"\n.1.3.6.9 = 1",
                                                      sc.IF_ENTRY) == {"1": {"2": "eth0"}})


def main() -> int:
    for t in (test_synology, test_synology_problems, test_qnap, test_generic, test_unreachable,
              test_v2c_secrets, test_v3, test_validation, test_state_dir_run, test_parsers):
        t()
    print(f"\nИТОГО: проверок {PASSES + FAILS}, провалов {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
