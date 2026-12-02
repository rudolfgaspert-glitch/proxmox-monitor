#!/usr/bin/env python3
"""
Тесты для null-значений от хост-коллектора (ip, temps_c) в ingest.py
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.ingest import validate_status


def base_status() -> dict:
    return {
        "schema": 1,
        "host": "test",
        "collected_at": "2026-12-01T14:24:14+01:00",
        "cpu_pct": 5.0,
        "load": [0.1, 0.2, 0.3],
        "mem": {"total_mb": 1000, "used_mb": 500},
        "guests": [],
        "flags": [],
    }


def test_null_ip_and_temps_accepted():
    """ip None и temps_c с None должны приниматься"""
    data = base_status()
    data["ip"] = None
    data["temps_c"] = {"cpu": None}
    err = validate_status(data)
    assert err is None, f"Nulls should be accepted, got: {err}"
    print("PASS: null ip and temps accepted")


def test_string_temp_rejected():
    """temps_c со строкой должен отклоняться"""
    data = base_status()
    data["temps_c"] = {"cpu": "hot"}
    err = validate_status(data)
    assert err is not None, "String temp should be rejected"
    print("PASS: string temp rejected")


def test_long_ip_rejected():
    """ip длиной 100 символов должен отклоняться"""
    data = base_status()
    data["ip"] = "1" * 100
    err = validate_status(data)
    assert err is not None, "100-char ip should be rejected"
    print("PASS: long ip rejected")


if __name__ == "__main__":
    test_null_ip_and_temps_accepted()
    test_string_temp_rejected()
    test_long_ip_rejected()
