"""Уведомления: удержание тревог устаревшего хоста, стабильный ключ, health=starting, NAS-ёмкость и scrub."""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sections.hosts import data as hdata, extras, notify
from sections.nas import data as ndata


class _MP:
    """Минимальная замена pytest.monkeypatch (pytest в venv нет)."""
    def __init__(self):
        self.undo = []

    def setattr(self, obj, name, val):
        self.undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, val)

    def restore(self):
        for obj, name, val in reversed(self.undo):
            setattr(obj, name, val)


def _patch(monkeypatch, stale_keys, maint=()):
    monkeypatch.setattr(hdata, "host_configs", lambda: [{"key": "a"}, {"key": "b"}])
    monkeypatch.setattr(hdata, "is_stale", lambda st, now=None: st.get("k") in stale_keys)
    monkeypatch.setattr(extras, "maintenance_until", lambda key, now=None: 1.0 if key in maint else None)


def test_stale_host_alerts_held(monkeypatch):
    _patch(monkeypatch, {"a"})
    hosts = {"a": {"k": "a"}, "b": {"k": "b"}}
    old = {"active": {"a|x|o": {"level": "danger"}, "a|offline": {"level": "danger"},
                      "b|x|o": {"level": "danger", "rendered": "r"}}}
    # plan: a-алерты пропали (stale отфильтрован), b|x|o тоже ушёл
    resolved = [{"key": "a|x|o"}, {"key": "a|offline"}, {"key": "b|x|o"}]
    to_send, res, st = notify._hold_stale(hosts, old, [], resolved, {"active": {}, "checked": 1})
    assert [r["key"] for r in res] == ["a|offline", "b|x|o"]
    assert set(st["active"]) == {"a|x|o"}


def test_maintenance_not_held(monkeypatch):
    _patch(monkeypatch, {"a"}, maint={"a"})
    old = {"active": {"a|x|o": {}}}
    _, res, st = notify._hold_stale({"a": {"k": "a"}}, old, [], [{"key": "a|x|o"}], {"active": {}})
    assert len(res) == 1 and st["active"] == {}


def test_stable_key_object():
    st = {"storages": [{"name": "local", "active": True, "pct": 85}],
          "network": [{"name": "eno1", "up": True, "speed_mbps": 100}],
          "cert": {"not_after": "x", "days_left": 10, "file": "pve.pem"}}
    ps = {p["flag"]: p for p in extras.host_problems("k", st)}
    assert ps["storage-high"]["key_object"] == "local" and "85" in ps["storage-high"]["object"]
    assert ps["nic-slow"]["key_object"] == "eno1"
    assert ps["cert-soon"]["key_object"] == "pve.pem"
    st["storages"][0]["pct"] = 86
    st["cert"]["days_left"] = 9
    ps2 = {p["flag"]: p for p in extras.host_problems("k", st)}
    assert ps2["storage-high"]["key_object"] == ps["storage-high"]["key_object"]
    assert ps2["cert-soon"]["key_object"] == ps["cert-soon"]["key_object"]


def test_docker_starting_not_unhealthy(monkeypatch):
    monkeypatch.setattr(hdata, "host_configs", lambda: [{"key": "a"}])
    monkeypatch.setattr(extras, "maintenance_until", lambda key, now=None: None)
    monkeypatch.setattr(extras, "host_problems", lambda k, s: [])
    def mk(h):
        return {"a": {"guests": [{"id": 1, "containers": [{"name": "c", "health": h}]}]}}
    assert hdata.compute_alerts(mk("starting")) == []
    assert [x["flag"] for x in hdata.compute_alerts(mk("unhealthy"))] == ["unhealthy"]


def test_nas_capacity_none_and_scrub():
    pv = ndata.pool_view({"pool": "t", "capacity_used_pct": None, "scan": {"kind": "resilver", "state": "finished"}})
    assert pv["capacity_pct"] is None and pv["scrub_never"] is False
    assert ndata.pool_view({"pool": "t", "scan": {}})["scrub_never"] is True
    assert ndata.pool_view({"pool": "t", "scan": {"kind": "none"}})["scrub_never"] is True
    assert ndata.pool_view({"pool": "t", "capacity_used_pct": 0})["capacity_pct"] == 0
    keys = [p["key"] for p in ndata.compute_problems(
        {"collected_at": None, "pools": [{"pool": "t", "capacity_used_pct": None, "scan": {"kind": "scrub"}}]})]
    assert "capacity:t" not in keys


if __name__ == "__main__":
    for _n, _f in list(globals().items()):
        if _n.startswith("test_"):
            _mp = _MP()
            try:
                _f(_mp) if _f.__code__.co_argcount else _f()
            finally:
                _mp.restore()
            print("PASS:", _n)
