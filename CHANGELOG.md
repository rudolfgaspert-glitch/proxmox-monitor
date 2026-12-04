# Changelog

## 1.4.6 — 2026-12-04

- Hosts: a partial or malformed `status.json` is normalized on load, so it no longer breaks the hosts pages; missing CPU, cores and uptime stay "no data" (—) instead of 0.
- Snapshot task queue: cross-process file lock and atomic write with a unique temp file.
- Ingest: control characters in strings and `..` or absolute paths in `cert.file` are rejected.
- Notifications: the ntfy server address must start with `https://`.
- Login: stale entries in `login_attempts.json` are pruned once the lockout window has passed.
- Heartbeat: the URL may not contain `.` or `..` path segments.
- Watchdog: a non-numeric guest id is skipped instead of crashing the run; unexpected errors end the run with code 1 instead of a traceback; `watchdog.json` must be a root-owned regular file without group/other access; state is written under a file lock with a unique temp file.
- Watchdog notifications: http and https ntfy servers work as before, other schemes are refused; `ntfy.cafile` pins the CA for https.
- Snapshot requests and SMART test requests: hard-linked request files are ignored; a non-empty `smart-*` directory is moved aside instead of looping the path unit; the SMART wait time is capped at one week.
- Host collector: container names are taken whole from `pct list`; `docker inspect` is called only with a container ID.
- NAS: malformed growth history or known-devices state no longer breaks collection; share paths with `..` that leave the mounted dataset are ignored.
- Installer: `--pool` and `--datasets` accept only `A-Z a-z 0-9 . _ / -`; options that need a value fail without one; re-install removes only the installer's own mount points (`/srv/nas/*`, `/srv/local-var`, `/srv/nas-requests`); `config.json` is built with `json.dumps`; TLS key and `install.conf` are created under umask 077; `--ctid` different from the installed CT is refused; `reset-setup-code` finds the CT by its tag if `install.conf` is missing; cluster node names are read safely; `uninstall.sh` refuses to run from a pipe; the certificate fingerprint is printed only when output is not a terminal or `PM_PRINT_FP` is set.
- Release script: writes `<archive>.sha256` and warns when an existing version is rebuilt with different bytes.

## 1.4.5 — 2026-12-02

- Agent hosts now get the watchdog too (dry-run by default, `--watchdog-live` to act); an existing `watchdog.json` is kept.

## 1.4.4 — 2026-12-02

- Ingest: a status with `collected_at` more than 5 minutes in the future (400) or older than the stored one (409) is refused; only known top-level keys are stored.
- Rate limits: `/api/bind` 10 per 10 min per IP; failed `/api/ingest` auth 20 per 10 min per IP (then 429 and one audit entry); accepted ingest 30 per minute per host.
- Headers: `Strict-Transport-Security` when TLS is on; `Cache-Control: no-store` on everything except `/static/`.
- systemd sandboxing (NoNewPrivileges, PrivateTmp, ProtectHome, ProtectKernel*, ProtectControlGroups, RestrictSUIDSGID) for the host collect, NAS and discovery units and the CT alerts unit; the watchdog stays unsandboxed because VMs it starts would inherit the sandbox.

## 1.4.3 — 2026-12-02

- Hosts tree: the name a host reports about itself is no longer shown in brackets next to the registry name (it hid part of the IP); it is still shown on the host card.

## 1.4.2 — 2026-12-02

- README: the one-line install uses the latest release.

- Translations: EN/中文 pages no longer show Russian on the Network tab and a few other places (catalog keys did not match the template text); a new test checks that every UI string has EN and ZH.
- Host CPU is now the load between two samples, not the average since boot.
- Backups: a vzdump task that finished with WARNINGS counts as success; a failed `pvesm` query no longer empties the backup list for 30 minutes.
- Notifications: a host with stale data no longer sends "fixed" and then "new" for all its alerts; storage, NIC and certificate alerts keep one key while the percentage, speed or days change (after upgrade each such alert sends one extra fixed/new pair).
- Docker containers in health "starting" are no longer reported as unhealthy.
- NAS: unknown pool capacity shows "—" instead of 0% and does not hide the capacity alarm; a resilver no longer causes "scrub never run".

## 1.4.1 — 2026-12-02

- Network tab: growth of rx/tx_dropped no longer turns a port yellow; Linux
  counts harmless LLDP and unknown-protocol frames there, so drops are shown
  as muted info and only errors raise the warning.
- Network history: a missing error/drop counter is stored as empty instead
  of 0, which caused fake "drops growing: 2934" jumps.
- Collector: guest checks now use the command exit code; a CT whose `pct exec`
  fails is marked unresponsive, and a VM whose guest agent times out counts as
  not answering ("agent not running" stays unknown, not hung).
- Collector: flag thresholds match the 2-minute collector timer (loop/vm-spin
  30 min, vm-hung 10 min, unhealthy 5 min were twice as long before).
- Ingest: a host with no IP address or no temperature sensor is no longer
  rejected with HTTP 400.

## 1.4.0 — 2026-12-02

- Hosts → Network tab: per-port link, speed, MTU, error and drop counters,
  link flaps, and bridges with IPv4; rows are coloured red, yellow or grey.
- Larger tree toggle arrows.

## 1.3 — 2026-12-01

- Security hardening (17 audit findings).
- Backup failures are cleared after a later successful run.

## Earlier

- Initial versions: hosts and NAS monitoring web UI, installer, agent.
