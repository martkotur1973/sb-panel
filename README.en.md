# sb-panel 1.0.2

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL%203.0-blue.svg)](LICENSE)

· [Русский](README.md)

Monitoring and control panel for a **sing-box** VPN server.

Installs on Ubuntu/Debian. Parameters are collected by `install.sh` (or via `SBM_*` env vars).

**Access modes:**
- **nginx** — listen on `127.0.0.1`, HTTPS via nginx;
- **standalone** — listen on `0.0.0.0:port` without nginx, form login.

## Screenshots

| Overview | VPN users | Settings |
|---|---|---|
| ![Overview](docs/screenshots/overview.jpg) | ![Users](docs/screenshots/users.jpg) | ![Settings](docs/screenshots/settings.jpg) |

## Features

- Overview: services, outbounds (clash_api), system, issues, traffic and IPs
- Control: restart / update sing-box and Linux, upload and restore config
- VPN users: create, block, connection links
- Panel accounts from sing-box users (start password set at install)
- Optional nginx domain and Telegram notifications
- UI languages: Russian / English (switcher in the header)

## Requirements

| Component | Purpose |
|---|---|
| Ubuntu/Debian, **Python 3.8+** (stdlib) | panel |
| **sing-box** (service) | monitoring and control |
| `experimental.clash_api` | outbounds — see [docs/SINGBOX-API.en.md](docs/SINGBOX-API.en.md) |
| sing-box **1.14+** `services[].type=api` | traffic (sb-traffic) — same doc |
| **nginx** | nginx mode only |
| pypi.org | grpcio/protobuf for sb-traffic |
| (opt.) certbot + Cloudflare | new domain |

## Install / update / uninstall from GitHub

Repository: [martkotur1973/sb-panel](https://github.com/martkotur1973/sb-panel). Tag: `v1.0.2`.

```bash
# Install (or update if the panel is already installed)
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/install-remote.sh | sudo bash
```

The installer asks for the user start password directly on the terminal (via `/dev/tty`), even when run through a pipe. If there is no terminal, you can preset it with the `SBM_START_PASSWORD` variable (at least 6 characters):

```bash
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/install-remote.sh | sudo SBM_START_PASSWORD='user-start-password' bash
```

```bash
# Update from a fresh clone / unpacked archive
git clone --branch v1.0.2 --depth 1 https://github.com/martkotur1973/sb-panel.git
cd sb-panel && sudo bash update.sh
# if the panel is not installed yet — sudo bash install.sh
```

```bash
# Uninstall
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/uninstall.sh | sudo bash -s -- --yes
# or locally on the server:
# sudo bash /opt/sb-panel/uninstall.sh
```

Release archive:

```bash
curl -fsSL -o sb-panel.tgz https://github.com/martkotur1973/sb-panel/archive/refs/tags/v1.0.2.tar.gz
tar -xzf sb-panel.tgz && cd sb-panel-1.0.2
sudo bash install.sh
```

## Quick start (from folder)

```bash
sudo bash install.sh
```

The installer first asks for **language** (Russian / English), then: access mode, title, admin login/password, **user start password**, sing-box config path, port, (nginx path/domain), inbounds from config, link host, TZ, Telegram.

### Non-interactive

```bash
sudo \
  SBM_LANG=en \
  SBM_ACCESS_MODE=standalone \
  SBM_TITLE=myserver \
  SBM_ADMIN_LOGIN=admin \
  SBM_ADMIN_PASS='long-admin-password' \
  SBM_START_PASSWORD='user-start-password' \
  SBM_SINGBOX_CONFIG=/etc/sing-box/config.json \
  SBM_LINKS_HOST=vpn.example.com \
  bash install.sh --yes
```

## Documentation

- [INSTALL.en.md](INSTALL.en.md) — install and operations ([RU](INSTALL.md))
- [docs/SINGBOX-API.en.md](docs/SINGBOX-API.en.md) — clash_api and services API ([RU](docs/SINGBOX-API.md))
- [docs/TELEGRAM.en.md](docs/TELEGRAM.en.md) — Telegram bot setup ([RU](docs/TELEGRAM.md))
- [CHANGELOG.en.md](CHANGELOG.en.md) · [CONSTRAINTS.en.md](CONSTRAINTS.en.md) · [CONTEXT.en.md](CONTEXT.en.md)

## After install

```bash
# Follow the service journal live
journalctl -u sb-panel -f

# Change the panel administrator login/password
sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py passwd admin

# Update the panel from the current source tree (after git pull / a new archive)
sudo bash /opt/sb-panel/update.sh

# Roll panel files back to the previous copy made by update.sh
sudo bash /opt/sb-panel/update.sh --rollback

# Remove the panel (unit, /opt/sb-panel, config — per script prompts)
sudo bash /opt/sb-panel/uninstall.sh
```

## Layout

```
sb-panel/
  sb_panel.py, static/, sb-traffic/
  install.sh, install-remote.sh, update.sh, uninstall.sh
  sb-panel.service, config.dist.json
  docs/  (SINGBOX-API, TELEGRAM, screenshots)
  README.md / README.en.md, INSTALL.md / INSTALL.en.md, …
```

## Security

- nginx mode: `127.0.0.1` only + HTTPS outside
- PBKDF2, CSRF, Origin, CSP; login rate limiting
- Runs as root (needs sing-box config writes and dpkg) — admin password equals server access

## License

**[GPL-3.0](LICENSE)** (GNU General Public License v3.0).

You may freely use, study, modify, and redistribute this software under GPL-3.0 (including the obligation to keep the same license for redistributed derivatives).

The software is provided **“AS IS”**, without warranty of any kind. **Authors are not liable** for damages or other consequences of use — see sections 15–16 of [LICENSE](LICENSE). Before production use, verify configuration and take backups.

Version: **1.0.2**.
