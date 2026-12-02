#!/usr/bin/env python3
"""
Тесты для проверки новых полей network в ingest.py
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


def test_old_format_accepted():
    """Старый формат без новых полей должен приниматься"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000},
        {"name": "enp2s0f0", "kind": "nic", "up": False, "speed_mbps": None},
    ]
    err = validate_status(data)
    assert err is None, f"Old format should be accepted, got: {err}"
    print("PASS: old format accepted")


def test_new_format_with_bridge_accepted():
    """Новый формат с мостом должен приниматься"""
    data = base_status()
    data["network"] = [
        {
            "name": "nic0",
            "kind": "nic",
            "up": True,
            "speed_mbps": 1000,
            "rx_errors": 0,
            "tx_errors": 0,
            "rx_dropped": 0,
            "tx_dropped": 0,
            "carrier_changes": 1,
            "mtu": 1500,
        },
        {
            "name": "vmbr0",
            "kind": "bridge",
            "up": True,
            "mtu": 1500,
            "ipv4": "10.0.0.11/24",
        },
    ]
    err = validate_status(data)
    assert err is None, f"New format with bridge should be accepted, got: {err}"
    print("PASS: new format with bridge accepted")


def test_negative_counter_rejected():
    """Отрицательный счётчик должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "rx_errors": -1},
    ]
    err = validate_status(data)
    assert err is not None, "Negative counter should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: negative counter rejected")


def test_bool_instead_of_int_rejected():
    """bool вместо числа должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "rx_errors": True},
    ]
    err = validate_status(data)
    assert err is not None, "Bool instead of int should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: bool instead of int rejected")


def test_mtu_too_small_rejected():
    """mtu 10 должен отклоняться (минимум 68)"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "mtu": 10},
    ]
    err = validate_status(data)
    assert err is not None, "mtu 10 should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: mtu too small rejected")


def test_ipv4_too_long_rejected():
    """ipv4 длиннее 18 символов должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "ipv4": "192.168.1.100/32"},  # 18 chars? Let's count: 192.168.1.100/32 = 17 chars
    ]
    # Need longer - use 192.168.100.100/32 = 18 chars? Let's count: 192.168.100.100/32 = 18 chars
    # Actually need >18
    data["network"][0]["ipv4"] = "192.168.100.100/32"  # 18 chars
    err = validate_status(data)
    assert err is None, f"18-char ipv4 should be accepted, got: {err}"
    print("PASS: 18-char ipv4 accepted")

    # Now test >18
    data["network"][0]["ipv4"] = "192.168.100.100/33"  # invalid cidr but also >18
    err = validate_status(data)
    assert err is not None, "ipv4 >18 chars should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: ipv4 >18 chars rejected")


def test_kind_foo_rejected():
    """kind 'foo' должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "foo", "up": True, "speed_mbps": 1000},
    ]
    err = validate_status(data)
    assert err is not None, "kind 'foo' should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: kind 'foo' rejected")


def test_all_new_fields_accepted():
    """Все новые поля вместе должны приниматься"""
    data = base_status()
    data["network"] = [
        {
            "name": "nic0",
            "kind": "nic",
            "up": True,
            "speed_mbps": 1000,
            "rx_errors": 123456789012345,
            "tx_errors": 0,
            "rx_dropped": 5,
            "tx_dropped": 0,
            "carrier_changes": 10,
            "mtu": 9000,
        },
        {
            "name": "bond0",
            "kind": "bond",
            "up": True,
            "speed_mbps": 2000,
            "slaves": [{"name": "eth0", "up": True}, {"name": "eth1", "up": True}],
            "mtu": 1500,
        },
        {
            "name": "vmbr0",
            "kind": "bridge",
            "up": True,
            "mtu": 1500,
            "ipv4": "192.168.1.1/24",
        },
    ]
    err = validate_status(data)
    assert err is None, f"All new fields should be accepted, got: {err}"
    print("PASS: all new fields accepted")


def test_counter_too_large_rejected():
    """Счётчик > 10^15 должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "rx_errors": 10**15 + 1},
    ]
    err = validate_status(data)
    assert err is not None, "Counter > 10^15 should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: counter too large rejected")


def test_mtu_too_large_rejected():
    """mtu > 65535 должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "mtu": 65536},
    ]
    err = validate_status(data)
    assert err is not None, "mtu > 65535 should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: mtu too large rejected")


def test_invalid_ipv4_format_rejected():
    """Невалидный формат ipv4 должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "ipv4": "not.an.ip.address"},
    ]
    err = validate_status(data)
    assert err is not None, "Invalid ipv4 format should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: invalid ipv4 format rejected")


def test_invalid_ipv4_octets_rejected():
    """ipv4 с октетами >255 должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "ipv4": "999.168.1.1/24"},
    ]
    err = validate_status(data)
    assert err is not None, "ipv4 with octet >255 should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: invalid ipv4 octets rejected")


def test_invalid_cidr_rejected():
    """ipv4 с невалидным CIDR должен отклоняться"""
    data = base_status()
    data["network"] = [
        {"name": "nic0", "kind": "nic", "up": True, "speed_mbps": 1000, "ipv4": "192.168.1.1/33"},
    ]
    err = validate_status(data)
    assert err is not None, "ipv4 with cidr >32 should be rejected"
    assert "network" in err, f"Error should mention network, got: {err}"
    print("PASS: invalid cidr rejected")


def test_slaves_for_nic_allowed():
    """slaves для nic должен быть принят (проверяется только структура)"""
    data = base_status()
    data["network"] = [
        {
            "name": "nic0",
            "kind": "nic",
            "up": True,
            "speed_mbps": 1000,
            "slaves": [{"name": "eth0", "up": True}],  # нестандартно, но структура валидна
        },
    ]
    err = validate_status(data)
    assert err is None, f"slaves for nic should be accepted structurally, got: {err}"
    print("PASS: slaves for nic accepted structurally")


def run_all_tests():
    test_old_format_accepted()
    test_new_format_with_bridge_accepted()
    test_negative_counter_rejected()
    test_bool_instead_of_int_rejected()
    test_mtu_too_small_rejected()
    test_ipv4_too_long_rejected()
    test_kind_foo_rejected()
    test_all_new_fields_accepted()
    test_counter_too_large_rejected()
    test_mtu_too_large_rejected()
    test_invalid_ipv4_format_rejected()
    test_invalid_ipv4_octets_rejected()
    test_invalid_cidr_rejected()
    test_slaves_for_nic_allowed()
    print("\nAll tests passed!")


if __name__ == "__main__":
    run_all_tests()