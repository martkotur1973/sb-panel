# Changelog

· [Русский](CHANGELOG.md)

## 1.0.7

- Based on 1.0.6. A failed configuration check no longer hides system status or the sing-box version on the overview.
- Administrators see warnings when `state.json` cannot be written (previously logged only).
- `install.sh` and `update.sh` verify `/var/lib/sb-panel` is owned by `root:root` with mode `0700` and perform a test write before proceeding.
- No changes to the `state.json` layout or configuration schema. Update: `sudo bash update.sh`; roll back: `sudo bash update.sh --rollback`.
- Local checks: 29 tests, Ruff, basedpyright, ShellCheck, `bash -n`, `node --check`. Linux installation and rollback were not tested.

## 1.0.6

- Based on 1.0.5. Handle unrecognized sing-box versions, missing traffic counters and uninitialized jobs.
- sb-traffic: support both legacy and current protobuf APIs, pass gRPC metadata as a tuple and allow the CLI to run without docstrings.
- No configuration or UI changes. Update: `sudo bash update.sh`; roll back: `sudo bash update.sh --rollback`.
- Checked locally with Python tests, Ruff, ShellCheck and type checking. Production installation and live gRPC were not tested.

## 1.0.5

- Settings: all sections collapse like “Advanced”.
- Save and Cancel stay fixed at the bottom while scrolling.

## 1.0.4

- Traffic table: right-align the Connections, IP now, and IP max columns.
- Removed per-row “reset IP max” buttons; the admin bulk reset remains.

## 1.0.3

- Fixed account password reset to the start password (`/settings/accreset`): it referenced an undefined variable.
- Local SPEC checks: closed step-1 ruff ignores (except E501/E731/E741), `from __future__ import annotations`, unit tests for pure helpers, `check` runs `tests/`.

## 1.0.2

- `install.sh` / `install-remote.sh`: prompts (including the start password) are read from `/dev/tty`, so installing via `curl … | sudo bash` no longer loops on “password cannot be empty”. If there is no terminal and `SBM_START_PASSWORD` is not set, it exits with a clear error.
- Removed the unused admin marker password from the code; `init` and settings no longer check for it.
- `.gitignore`: added `*.log`, `*.db`, `*.sqlite*`, `config.json`, `*.pem`, `*.key`.
- README: the install command points to `v1.0.2`; added a note about `SBM_START_PASSWORD`.

## 1.0.1

- `init` reads required `SBM_START_PASSWORD` — install no longer fails validation.
- `serve` no longer auto-creates a config with the default marker password; missing config exits with guidance to run `init`.
- CSP: removed inline i18n bootstrap; `app.js` loads `static/i18n.json` (works with `script-src 'self'`).
- TZ written into the unit file only if it matches a safe IANA-like pattern.
- Settings screenshot no longer shows the default password; `config.dist.json` keys completed.

## 1.0

- Public package for any sing-box server (GPL-3.0).
- Interactive `install.sh`: language first (ru/en), access mode nginx/standalone, start password, inbounds from config.
- Panel UI: Russian / English with a header language switcher.
- Docs: README / INSTALL / SINGBOX-API / TELEGRAM (RU + EN).
- `install-remote.sh`, `update.sh`, `uninstall.sh` with language selection.
