# Changelog

· [Русский](CHANGELOG.md)

## 1.0.1

- `init` reads required `SBM_START_PASSWORD` — install no longer fails validation.
- `serve` no longer auto-creates a config with the `dehttp` marker password; missing config exits with guidance to run `init`.
- CSP: removed inline i18n bootstrap; `app.js` loads `static/i18n.json` (works with `script-src 'self'`).
- TZ written into the unit file only if it matches a safe IANA-like pattern.
- Settings screenshot no longer shows `dehttp`; `config.dist.json` keys completed.

## 1.0

- Public package for any sing-box server (GPL-3.0).
- Interactive `install.sh`: language first (ru/en), access mode nginx/standalone, start password, inbounds from config.
- Panel UI: Russian / English with a header language switcher.
- Docs: README / INSTALL / SINGBOX-API / TELEGRAM (RU + EN).
- `install-remote.sh`, `update.sh`, `uninstall.sh` with language selection.
