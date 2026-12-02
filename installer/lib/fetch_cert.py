#!/usr/bin/env python3
"""Print the PEM certificate the web serves on <ip> <port>.

Nothing is trusted here: install.sh compares the SHA-256 of this certificate
with the fingerprint the owner copied from Hosts -> Add (--fp) before it is
stored and used. Standard library only.
"""
import ipaddress
import ssl
import sys


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: fetch_cert.py <ip> <port>", file=sys.stderr)
        return 2
    ip, port = sys.argv[1], sys.argv[2]
    try:
        ipaddress.IPv4Address(ip)
        port_n = int(port)
        if not 1 <= port_n <= 65535:
            raise ValueError("port out of range")
    except ValueError as exc:
        print(f"fetch_cert: {exc}", file=sys.stderr)
        return 2
    try:
        pem = ssl.get_server_certificate((ip, port_n), timeout=10)
    except (OSError, ssl.SSLError) as exc:
        print(f"fetch_cert: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(pem)
    return 0


if __name__ == "__main__":
    sys.exit(main())