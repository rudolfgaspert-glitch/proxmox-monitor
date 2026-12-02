#!/usr/bin/env python3
"""Add or remove the Proxmox Monitor CT firewall rule.

The rule allows the web port only from RFC1918 private networks. It is only
used when the Proxmox firewall is already enabled; the installer never enables
the host firewall itself. Existing rules and options are preserved.
"""
from __future__ import annotations

import os
import sys

MARKER = "# proxmox-monitor: web UI from private networks only"
SOURCES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def rules(port: str) -> list[str]:
    return [f"IN ACCEPT -p tcp -dport {port} -source {net} -log nolog"
            for net in SOURCES]


def _is_ours(line: str) -> bool:
    parts = line.strip().split()
    if len(parts) != 10:
        return False
    return (parts[:4] == ["IN", "ACCEPT", "-p", "tcp"]
            and parts[4] == "-dport" and parts[5].isdigit()
            and parts[6] == "-source" and parts[7] in SOURCES
            and parts[8:] == ["-log", "nolog"])


def remove(lines: list[str]) -> list[str]:
    keep = []
    for line in lines:
        stripped = line.strip()
        if stripped == MARKER or _is_ours(stripped):
            continue
        keep.append(line)
    return keep


def add(lines: list[str], port: str) -> list[str]:
    wanted = rules(port)
    preamble, sections = _sections(lines)

    def get(name: str) -> list[str]:
        for header, body in sections:
            if header.lower() == name.lower():
                return body
        body: list[str] = []
        sections.append((name, body))
        return body

    options = get("[OPTIONS]")
    if not any(line.strip().startswith("enable:") for line in options):
        options.insert(0, "enable: 1")
    else:
        options[:] = [("enable: 1" if line.strip().startswith("enable:") else line)
                      for line in options]

    body = get("[RULES]")
    cleaned = []
    for line in body:
        stripped = line.strip()
        if stripped == MARKER or stripped in wanted:
            continue
        cleaned.append(line)
    if cleaned and cleaned[-1].strip():
        cleaned.append("")
    cleaned.append(MARKER)
    cleaned.extend(wanted)
    body[:] = cleaned

    return _join(preamble, sections)


def _sections(lines: list[str]) -> tuple[list[str], list[tuple[str, list[str]]]]:
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = []
            sections.append((stripped, current))
        elif current is None:
            preamble.append(line)
        else:
            current.append(line)
    return preamble, sections


def _join(preamble: list[str], sections: list[tuple[str, list[str]]]) -> list[str]:
    out = list(preamble)
    if out and out[-1].strip():
        out.append("")
    for header, content in sections:
        out.append(header)
        out.extend(content)
    return out


def restore_enable(lines: list[str], value: str) -> list[str]:
    preamble, sections = _sections(lines)
    options = next((body for header, body in sections
                    if header.lower() == "[options]"), None)
    if options is None:
        if value == "absent":
            return lines
        options = []
        sections.append(("[OPTIONS]", options))
    if value == "absent":
        options[:] = [line for line in options
                      if not line.strip().startswith("enable:")]
    else:
        replaced = False
        for i, line in enumerate(options):
            if line.strip().startswith("enable:"):
                options[i] = f"enable: {value}"
                replaced = True
                break
        if not replaced:
            options.insert(0, f"enable: {value}")
    return _join(preamble, sections)


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: firewall_rule.py FILE PORT [--remove] [--restore-enable V]",
              file=sys.stderr)
        return 2
    path, port = sys.argv[1], sys.argv[2]
    args = sys.argv[3:]
    do_remove = "--remove" in args
    restore = ""
    if "--restore-enable" in args:
        restore = args[args.index("--restore-enable") + 1]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        lines = []
    if do_remove:
        new = remove(lines)
        if restore:
            new = restore_enable(new, restore)
    else:
        new = add(lines, port)
    text = "\n".join(new).rstrip("\n") + "\n"
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
