# Proxmox Monitor

Proxmox Monitor is a read-only monitoring web UI for Proxmox VE hosts and a NAS.
It shows a hosts/guests tree, alerts, events, backups, snapshots, SMART data and
network ports. The UI is available in English, Russian and Chinese, with light
and dark themes.

![Network tab, light theme](docs/screenshots/network-wide-light.jpg)

![Network tab, dark theme](docs/screenshots/network-wide-dark.jpg)

<img src="docs/screenshots/network-375.jpg" alt="Network tab on a narrow screen" width="375">

Screenshots show demo data only.

## How it works

A small collector on each Proxmox host writes `status.json` every 2 minutes. The
web application runs in an unprivileged Debian container. The host that runs
the container is read through a read-only bind mount; every other host runs an
agent that posts its `status.json` to the web app (`/api/ingest`) with its own
per-host token. The web has no keys and no command channel to any host. It is
read-only, apart from optional snapshot actions that the owner must enable
explicitly.

## Requirements

- A Proxmox VE host (the installer creates the container and installs the
  host-side collector).
- Network access from the other hosts to the web container (private network
  or VPN; never expose the port to the internet).
- Optional: ZFS and `smartctl` for NAS collection and SMART data.

See [installer/README.md](installer/README.md) for details.

## Install

On the Proxmox host, as root:

```bash
bash -c "$(curl -fsSL https://github.com/rudolfgaspert-glitch/proxmox-monitor/releases/download/v1.4.0/install.sh)"
```

The installer creates an unprivileged Debian 13 container with the web
application and a read-only collector on the host. Non-interactive example:

```bash
install.sh --yes --ctid 200 --storage local-lvm --bridge vmbr0 \
           --ip 192.168.1.50/24 --port 8090
```

### Add another Proxmox host (agent)

Issue a one-time code under **Hosts → Add** in the web UI, then on the other host:

```bash
install.sh agent --web 192.168.1.50 --code <one-time-code> [--port 8090]
```

### Update and uninstall

```bash
install.sh update                 # update code, keep config and password
uninstall.sh                      # keeps the container, asks before destroying it
uninstall.sh --destroy-ct         # explicit consent to destroy the container
uninstall.sh --keep-data          # keep /var/lib and /var/log
```

## First login

At the end of the install the script prints the web address and a one-time
setup code. Open `/setup`, enter that code, a user name and a password of at
least 12 characters. There is no default password.

## Try the demo locally

The monitor itself runs on Proxmox (Linux). Windows is only for the demo and
development.

Linux / macOS:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r src/webapp/requirements.txt
python3 src/webapp/run.py --demo
```

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r src/webapp/requirements.txt
python -X utf8 src\webapp\run.py --demo
```

The demo listens on <http://127.0.0.1:8090>. It prints a one-time setup code;
open <http://127.0.0.1:8090/setup> and enter it with a user name and a password
of at least 12 characters.

## Security

Data flows one way, host to web. The web container is unprivileged, mounts host
data read-only, listens only for private networks, and stores only token
hashes. Logins use argon2id, CSRF tokens and a strict CSP. See
[SECURITY.md](SECURITY.md) for the threat model and how to report a
vulnerability.

## Documentation

- [installer/README.md](installer/README.md) — installer, agent, release build
- [src/webapp/README.md](src/webapp/README.md) — web application (Russian, detailed)
- [CHANGELOG.md](CHANGELOG.md)

## License

MIT, see [LICENSE](LICENSE). Third-party components:
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
