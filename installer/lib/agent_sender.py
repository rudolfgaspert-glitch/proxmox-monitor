#!/usr/bin/env python3
"""Send one status.json to the Proxmox Monitor web (/api/ingest).

The token is read from a root-only file. By default the web response is only
checked for an HTTP success status; nothing in it is interpreted or executed.

Exception, only when the owner installed the agent with --allow-snapshots
(root-only marker /etc/proxmox-monitor/allow-snapshots): the response may carry
up to two snapshot tasks. They are plain data ({action, type, vmid, name}); the
host validates them itself in hm_snapshot.py (guest must exist here; the web may
create pm-<time> snapshots and delete only pm-YYYYMMDD-HHMMSS ones, on any guest
of this host; rate limit) and builds the pct/qm argv itself. No shell,
no other command can be requested.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import stat
import sys
import urllib.error
import urllib.request

MAX_BYTES = 1024 * 1024 + 1  # web limit is 1 MiB; read one byte more
MAX_RESPONSE = 4096
TIMEOUT = 20
SNAPSHOT_MODULE_DIR = "/opt/proxmox-monitor/collector"


def fail(message: str) -> int:
    print(f"agent: {message}", file=sys.stderr)
    return 1


def read_token(path: str) -> str:
    st = os.stat(path)
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise PermissionError("token file must be 600 (readable by root only)")
    if os.geteuid() == 0 and st.st_uid != 0:
        raise PermissionError("token file must be owned by root")
    with open(path, "r", encoding="utf-8") as handle:
        token = handle.read().strip()
    if not token or len(token) > 256 or any(c.isspace() for c in token):
        raise ValueError("token file is empty or malformed")
    return token


def read_status(path: str) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read(MAX_BYTES)
    if not data:
        raise ValueError("status file is empty; is the collector running?")
    if len(data) > 1024 * 1024:
        raise ValueError("status file is larger than 1 MiB")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="POST status.json to /api/ingest")
    parser.add_argument("--url", required=True)
    parser.add_argument("--status", default="/var/lib/proxmox-monitor/status.json")
    parser.add_argument("--token-file", default="/etc/proxmox-monitor/agent.token")
    parser.add_argument("--cafile", default="",
                        help="pinned web certificate (HTTPS): only a server with this certificate gets the token")
    args = parser.parse_args()
    context = None
    if args.url.startswith("https://"):
        try:
            context = ssl.create_default_context(cafile=args.cafile or None)
        except (OSError, ssl.SSLError) as exc:
            return fail(f"cannot load the web certificate: {exc}")
    elif args.cafile:
        return fail("--cafile given but the URL is not https")

    try:
        token = read_token(args.token_file)
        body = read_status(args.status)
    except (OSError, ValueError) as exc:
        return fail(str(exc))

    request = urllib.request.Request(
        args.url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "proxmox-monitor-agent/1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as response:
            reply = response.read(MAX_RESPONSE)
            code = response.status
    except urllib.error.HTTPError as exc:
        return fail(f"ingest rejected with HTTP {exc.code}")
    except (urllib.error.URLError, OSError) as exc:
        return fail(f"cannot reach the web: {exc}")

    if not 200 <= code < 300:
        return fail(f"ingest returned HTTP {code}")
    run_snapshot_tasks(reply)
    return 0


def run_snapshot_tasks(reply: bytes) -> None:
    """Hand snapshot tasks to hm_snapshot.py — only if the owner allowed it here."""
    sys.path.insert(0, SNAPSHOT_MODULE_DIR)
    try:
        import hm_snapshot  # noqa: E402
    except ImportError:
        return
    if not hm_snapshot.allowed():
        return
    try:
        tasks = json.loads(reply.decode("utf-8")).get("tasks")
    except (ValueError, UnicodeError, AttributeError):
        return
    for r in hm_snapshot.run_tasks(tasks):
        print(f"agent: snapshot {r['action']} {r['type']} {r['vmid']}: "
              f"{'ok' if r['ok'] else r['msg']}")


if __name__ == "__main__":
    sys.exit(main())
