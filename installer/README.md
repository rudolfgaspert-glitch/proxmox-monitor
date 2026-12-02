# Proxmox Monitor — installer

One-command installation of Proxmox Monitor on a Proxmox VE host:

```bash
bash -c "$(curl -fsSL https://github.com/rudolfgaspert-glitch/proxmox-monitor/releases/latest/download/install.sh)"
```

The installer creates an unprivileged Debian 13 container with the web
application and a read-only collector on the Proxmox host. The web has **no
keys and no command channel** to any host: the local host's data is a
read-only bind mount, and other hosts push their `status.json` to `/api/ingest`
with their own token.

## What is installed where

### On the Proxmox host (only these paths are touched)

| Path | Content |
| --- | --- |
| `/opt/proxmox-monitor/collector/hm_collect.py` | host collector |
| `/opt/proxmox-monitor/watchdog/hm_watchdog.py` | watchdog |
| `/opt/proxmox-monitor/nas/` | NAS collector (only when ZFS is used) |
| `/etc/proxmox-monitor/install.conf` | installer state (mode 0600) |
| `/etc/proxmox-monitor/watchdog.json` | watchdog rules, dry-run by default |
| `/var/lib/proxmox-monitor/status.json` | latest host status |
| `/var/lib/proxmox-monitor/history.json` | host history |
| `/var/lib/proxmox-monitor/nas/` | NAS status (optional) |
| `/var/log/proxmox-monitor/install.log` | installation log |
| `/var/log/proxmox-monitor/actions.log` | watchdog actions |
| `/etc/systemd/system/proxmox-monitor-*.{service,timer,path}` | systemd units |
| `/opt/proxmox-monitor/agent/hm_agent.py` | status sender (agent hosts only) |
| `/etc/proxmox-monitor/agent.token` | host token, 0600 root (agent hosts only) |
| `/etc/pve/firewall/<ctid>.fw` | web port from private nets, only if the PVE firewall is already on |

`/root/.ssh/authorized_keys` is **never touched**. No SSH key is created for the
web, on the host or in the container.

On the host the installer **never** runs `apt`, never changes GRUB, the kernel,
kernel modules, networking, or storage configuration. It only probes them.
`apt-get` is executed exclusively inside the container via `pct exec`.

### Inside the container

- Debian 13 template, unprivileged LXC
- 1 vCPU, 512 MB RAM, 512 MB swap, 4 GB disk, `onboot=1`, tag `proxmox-monitor`
- packages: `python3`, `python3-venv`, `python3-pip`, `ca-certificates`
  (`--no-install-recommends`)
- unprivileged user `pmmon` (no login shell)
- web application in `/opt/proxmox-monitor-web`, virtualenv in `.venv`
- configuration in `/etc/proxmox-monitor/config.json` (preserved on re-install)
- state and data in `/var/lib/proxmox-monitor-web`
- `proxmox-monitor-web.service` — gunicorn on port 8090, LAN only

The selected ZFS datasets are bind-mounted read-only under `/srv/nas/<pool>`.
The host's own `/var/lib/proxmox-monitor` is bind-mounted read-only at
`/srv/local-var`; the web reads `status.json`/`history.json` through symlinks
under `hosts.data_root`. There are no writable host mounts.

## Usage

```bash
# interactive menu (Enter Enter Enter accepts the defaults)
install.sh

# non-interactive
install.sh --yes --ctid 200 --storage local-lvm --bridge vmbr0 \
           --ip 192.168.1.50/24 --port 8090

# additional Proxmox host (collector + status sender + watchdog in dry-run)
install.sh agent --web 192.168.1.50 --code <one-time-code> [--port 8090]

# update code in the container and on the host (config/password preserved)
install.sh update

# remove everything recorded in installed.list
uninstall.sh                 # keeps the container, asks before destroying it
uninstall.sh --destroy-ct    # explicit consent to destroy the container
uninstall.sh --keep-data     # keep /var/lib and /var/log

# show every command without executing anything
install.sh --dry-run --yes
```

`--ip dhcp` is the default; `--nas` / `--no-nas` control NAS collection.
`--watchdog-live` is the only way to leave watchdog dry-run mode.

On a cluster the installer lists every other `pvecm nodes` member and prints
the exact `agent` command for it. It **never** SSHs to other nodes and never
rolls anything out automatically; the owner runs the printed command on each
node manually, with a one-time code from **Hosts → Add**:

```bash
# on each other cluster node:
install.sh agent --web <CT-IP> --code <one-time-code>
```

When `PM_INSTALL_RAW_URL` is set (the release bootstrap does this), the printed
line is a ready-to-paste `bash -c "$(curl -fsSL <url>)" -- agent ...` command.

At the end of a host install the script prints the web address and a one-time
**setup code**. Open `/setup`, enter that code, a user name and a password of at
least 12 characters. The code is also written to
`/var/log/proxmox-monitor/install.log` (mode 0600 root). There is no default
password and no way to set one from the web without this code.

## Data flow and security

- The host collector writes `status.json` every 2 minutes. On the host that runs
  the web, `/var/lib/proxmox-monitor` is bind-mounted **read-only** into the CT
  at `/srv/local-var`, so the web reads `status.json` and `history.json` through
  symlinks. Nothing is pushed for the local host.
- Other hosts run `hm_agent.py` on a 2-minute timer. It reads
  `/etc/proxmox-monitor/agent.token` (0600 root) and POSTs `status.json` to
  `https://<CT IP>:<port>/api/ingest` with `Authorization: Bearer <token>`.
  The web stores only the SHA-256 of the token and answers `{"ok": ...}` or an
  error. The sender checks the HTTP status and deliberately ignores the body:
  no commands ever travel from the web to a host.
- Tokens are obtained by `install.sh agent --web <IP> --code <code>` via
  `POST /api/bind`. The code is single-use, issued under **Hosts → Add**, and
  valid for 10 minutes.
- The web container cannot control any host: no SSH key, no `pct`, no sudo, no
  writable host mount.
- If the Proxmox firewall is **already enabled**, the installer adds a per-CT
  rule allowing the web port only from `10/8`, `172.16/12`, `192.168/16`. If the
  firewall is off, it does **not** enable it, only warns. Never expose the port
  to the internet; use a VPN for remote access.
- The watchdog starts with `mode.dry_run=true` and `rules={"*":"notify"}`.
  It does not restart anything until the owner passes `--watchdog-live`.
  Agent hosts get the watchdog too, in the same dry-run mode.
- Host files are owned by root, mode 644/755; `install.conf`, `watchdog.json`
  and `agent.token` are 0600.

## Agent contract (one-way, host → web)

The web application issues a one-time code under **Hosts → Add** and
implements (see `src/webapp/core/api.py`):

```
POST <web-base>/api/bind   {"code": "<one-time-code>"}
200 {"ok": true, "host_key": "pve2", "title": "pve2", "token": "<43 chars>"}

POST <web-base>/api/ingest  Authorization: Bearer <token>
Body: status.json (schema=1, ≤ 1 MiB)
200 {"ok": true} | 4xx {"ok": false, "error": "..."}
```

The installer exchanges the code, validates the returned `host_key` and `token`
formats, stores the token in `/etc/proxmox-monitor/agent.token` (0600 root), and
never sends it anywhere except the configured `/api/ingest` URL. The code is
single-use and expires after 10 minutes. A re-run/`update` without `--code`
keeps the existing token.

The installer configures `hosts.data_root` and `nas.status_json` inside the
container; it does not implement the web application.

## Release build

`make-release.sh` assembles the archive and a standalone bootstrap copy of
`install.sh`:

```bash
./make-release.sh --version 1.4.0 --out ../dist --repo rudolfgaspert-glitch/proxmox-monitor
# optionally: --src DIR (source root) --raw-url URL (command printed for cluster nodes)
```

It produces:

- `dist/proxmox-monitor-1.4.0.tar.gz` — `installer/` plus `src/{webapp,host,nas}`
- `dist/install.sh` — same script with `PM_RELEASE_URL` and
  `PM_RELEASE_SHA256` baked in

The bootstrap copy must stay outside the archive: a file cannot contain the
hash of the archive that contains it. Upload **both** files as release assets;
the one-command URL points at the `install.sh` asset.

When `install.sh` runs from `curl`, no `lib/` directory is present. It
downloads the tarball, verifies the SHA-256, unpacks it, and re-executes the
inner installer. It refuses to run if the checksum is empty or does not match.
`PM_INSTALL_RAW_URL` is only used to print a ready-to-paste `agent` command for
each cluster node; the installer never connects to those nodes.

Required release archive layout:

```
proxmox-monitor-1.4.0/
├── installer/            # this directory
└── src/                  # webapp, host and nas sources
    ├── webapp/
    ├── host/             # hm_collect.py, hm_watchdog.py
    └── nas/              # nas_collector.py, nas_discover.py, nas_smart_test.py
```

The installer also accepts the development layout
`current-2026-11-27/{host-monitor,nas-monitor}` via `--source DIR`.

## Manual rollback

Everything the installer created is listed in
`/var/lib/proxmox-monitor/installed.list` (`<type> <value>` per line).
`uninstall.sh` disables the units, removes exactly those paths, removes the
firewall rules it added (leaving all other rules intact), and verifies that
nothing from the list remains. It never touches `authorized_keys`. The
container is destroyed only after a separate explicit question or
`--destroy-ct`; data is kept with `--keep-data`.

If the installer is unavailable, remove the host side manually:

```bash
systemctl disable --now proxmox-monitor-collect.timer proxmox-monitor-watchdog.timer \
    proxmox-monitor-nas.timer proxmox-monitor-smart.path proxmox-monitor-agent.timer
rm -rf /opt/proxmox-monitor /etc/proxmox-monitor /var/lib/proxmox-monitor /var/log/proxmox-monitor
rm -f /etc/systemd/system/proxmox-monitor-*.service \
      /etc/systemd/system/proxmox-monitor-*.timer \
      /etc/systemd/system/proxmox-monitor-*.path
# optional: remove the "# proxmox-monitor:" block from /etc/pve/firewall/<ctid>.fw
systemctl daemon-reload
```

## Re-running and updates

Re-running `install.sh` is safe: the template is not downloaded twice, the
container is not recreated, `config.json` and the web password are preserved,
an agent host keeps its existing `agent.token`, and `installed.list` is
deduplicated. `install.sh update` pushes fresh code into the container, updates
the host scripts and units, restarts the web service, and leaves configuration
untouched. Updates only run manually; nothing schedules them.

## Tests

```bash
bash tests/run.sh
```

`tests/stubs/` puts fake `pct`, `pveam`, `pvesm`, `pvecm`, `pve-firewall`,
`zpool`, `smartctl`, `systemctl`, `apt-get`, `whiptail`, `ssh` and `curl` on
`PATH`. Every fake logs `CMD <tool> <args>` to `$STUB_LOG`; `apt-get` fails on
purpose if called directly on the host; `curl` supports `file://` downloads and
the bind/ingest endpoints. Host files are redirected with `PM_ROOT` to a
temporary directory, so the test machine is never modified.

The suite covers: install with ZFS/NAS, install without ZFS, an explicit
`--datasets` list, repeated install, update (configuration and port preserved),
uninstall keeping the container, uninstall with `--destroy-ct`, dry-run
(creates nothing), agent install and update without a new code, refusal to
reuse a container that is not tagged `proxmox-monitor`, firewall enabled and
disabled, a bad release sha256, and shellcheck (`-S style`). It asserts, among
others:

- `apt-get` on the host: 0 calls; container packages only through `pct exec`
- no `authorized_keys`/`ssh-keygen`/`pm-ssh-read` anywhere in the stub log
- the `ssh` stub is never invoked in any scenario (no SSH to any host)
- `pct create` with `--unprivileged 1` and no `nesting`/`keyctl`/`fuse`
- every bind mount has `ro=1`; the agent token is 0600
- no file from `installed.list` remains after uninstall
- watchdog `dry_run=true` by default; NAS and watchdog choices survive re-runs
- bad sha256 stops before any `pct` call

`tests/dry-run.txt` is regenerated from `install.sh --dry-run --yes`.

## Troubleshooting

- **`ZFS not found`** — no pools detected; installation continues without NAS.
- **`smartctl not found`** — SMART tests are skipped with a warning.
- **Web not reachable** — check `pct exec <ctid> -- systemctl status proxmox-monitor-web`
  and `pct exec <ctid> -- journalctl -u proxmox-monitor-web`.
- **Agent host shows no data** — run
  `systemctl status proxmox-monitor-agent.timer` and
  `journalctl -u proxmox-monitor-agent.service`. `401` means the token is
  unknown (bind the host again with a fresh code); `400` means the JSON did not
  match the status.json format in `../src/webapp/README.md` («Как подключить хост»); connection errors mean the CT address/port is wrong.
- **Port 8090 not reachable from the LAN** — if the PVE firewall is enabled,
  check `/etc/pve/firewall/<ctid>.fw`; the installer allows only
  `10/8`, `172.16/12`, `192.168/16`. It never enables the firewall itself.

