# sb-panel 1.0.7 — install and operations

· [Русский](INSTALL.md)

Status and control panel for **sing-box**. Two access modes (chosen in `install.sh`).

## 1. Install

Needs: Ubuntu/Debian, Python 3.8+, nginx (for nginx mode), sing-box with `experimental.clash_api`. For the traffic table — sing-box 1.14+ with `services` → `api` and access to pypi.org.

```bash
sudo bash install.sh
```

The first prompt is **language** (Russian / English). Then the installer:

1. Asks for **access mode**:
   - **nginx** — `127.0.0.1:port`, HTTPS outside; then `base_path`, domain, whether to manage nginx;
   - **standalone** — `0.0.0.0:port` without nginx; services: `sing-box` only.
2. Copies code to `/opt/sb-panel`, creates `/etc/sb-panel/config.json` (mode 600), `/var/lib/sb-panel` (`root:root`, `0700`) with a test write check, and the `sb-panel` unit.
3. Reads **inbounds** from the sing-box config (`read_singbox`: tags with `users` or a suitable type); Enter selects all.
4. Asks for the **user start password** (for new panel accounts from sing-box).
5. Installs **sb-traffic** if `services[].type=api` is present.
6. In nginx mode with `nginx_managed=true` — runs `set-domain`.

If already installed, `install.sh` runs `update.sh` (settings are kept).

### Installer environment variables

| Variable | Meaning |
|---|---|
| `SBM_LANG` | `ru` or `en` (installer + default UI language) |
| `SBM_ACCESS_MODE` | `nginx` or `standalone` |
| `SBM_TITLE` | panel title |
| `SBM_ADMIN_LOGIN` / `SBM_ADMIN_PASS` | admin (empty password → random) |
| `SBM_START_PASSWORD` | start password for panel user accounts |
| `SBM_LISTEN` | e.g. `127.0.0.1:8888` or `0.0.0.0:8888` |
| `SBM_BASE_PATH` | ``, `/panel`, `/monitor`… (standalone → root) |
| `SBM_DOMAIN` | HTTPS domain (nginx mode) |
| `SBM_NGINX_MANAGED` | `true` / `false` |
| `SBM_SERVICES` | e.g. `nginx,sing-box` or `sing-box` |
| `SBM_SINGBOX_CONFIG` | path to sing-box JSON |
| `SBM_MANAGED_INBOUNDS` | comma-separated tags (empty → all from config) |
| `SBM_LINKS_HOST` / `SBM_LINKS_PORT` | host/port in client links |
| `SBM_BACKUP_DIR` | config backup directory |
| `SBM_TZ` | timezone for the unit |
| `SBM_TELEGRAM_*` | optional at install |

`--yes` skips confirmations (use with `SBM_*` for non-interactive runs).

## 2. nginx and domain

**`nginx_managed: true` (default):** Settings → Panel domain, or  
`sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py set-domain example.com`

- Existing server block with a certificate → appends `include …/sb-panel.conf`.
- No block → creates `sb-panel-site.conf`; certificate via certbot dns-cloudflare (`/etc/letsencrypt/cloudflare.ini`).
- Before changes — copies under `/var/lib/sb-panel/nginx-backup/`, then `nginx -t`; on error → rollback.

**`nginx_managed: false`:** you configure domain/proxy yourself; installer/panel only run `nginx-refresh` (`/api/config` for uploads up to 2 MB and real_ip if needed).

Panel URLs must be **without** a trailing `/` (`/login`, not `/login/`), or `limit_req` will not apply.

## 3. Admin actions

One job at a time; progress on the page, result in Telegram (if enabled). Config ops run `sing-box check` first.

| Action | Behaviour |
|---|---|
| Restart sing-box | check → restart → wait for active |
| Update sing-box | stable GitHub release, check with new binary, rollback on failure |
| Update Linux | `apt-get upgrade`, sing-box on hold, separate `sb-panel-upgrade` unit |
| Upload / restore config | check → backup → install → restart; failure → previous file |

## 4. VPN and panel users

- Only inbounds listed in `managed_inbounds` (set at install or in Settings).
- Block = comment entry with `#sbm-blocked#` (UUID kept).
- Each sing-box user = panel account; start password is chosen at install.
- Administrator is a separate record (`auth.admin`).

## 5. Telegram

See [docs/TELEGRAM.en.md](docs/TELEGRAM.en.md). Short path: @BotFather → token → Settings → Find chat_id → enable events → Test.

Server needs access to `api.telegram.org`.

## 6. Maintenance

```bash
sudo bash update.sh
sudo bash update.sh --rollback
journalctl -u sb-panel -f
sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py passwd admin
sudo systemctl restart sb-panel
sudo bash sb-traffic/install-sb-traffic.sh   # if traffic is empty
```

## 7. Common issues

| Symptom | What to do |
|---|---|
| 502 | `systemctl status sb-panel`, `journalctl -u sb-panel -n 50` |
| No traffic data | need `services.api` on sing-box 1.14+ and a working `sb-traffic` |
| Config upload 413 | `nginx-refresh` or `/api/config` with `client_max_body_size 4m` |
| All clients appear as 127.0.0.1 | `real_ip_header proxy_protocol` + `set_real_ip_from` |
| Connection link fails | check `links.host` and path/serviceName vs nginx |
| `state.json` warning / install or update fails on state dir | `chown root:root /var/lib/sb-panel && chmod 700 /var/lib/sb-panel`; rerun `update.sh` |

## 8. Dependencies

**Panel:** Python 3.8+ stdlib, systemd, curl, ss, nginx (optional), sing-box.

**sb-traffic:** `python3-venv`, pip `grpcio` / `protobuf`; sing-box API (`listen` / `listen_port` / `secret`).

**New domain:** certbot, dns-cloudflare plugin, credentials file.

Also: [docs/SINGBOX-API.en.md](docs/SINGBOX-API.en.md).
