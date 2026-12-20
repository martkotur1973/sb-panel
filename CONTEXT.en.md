# sb-panel 1.0.7 — maintenance context

· [Русский](CONTEXT.md)

Universal monitoring/control panel for sing-box (+ nginx when managed). One Python file + static assets + the sb-traffic component.

## Architecture

- systemd unit `sb-panel` → `python3 /opt/sb-panel/sb_panel.py serve` (root; listen depends on access mode).
- Settings: `/etc/sb-panel/config.json`. State: `/var/lib/sb-panel` (`root:root`, mode `0700`; single `state.json`). UI language file: `/etc/sb-panel/ui_lang`.
- Checks: systemd, clash_api, disk, `sing-box check`, GitHub version, apt, sb-traffic. A failed config check does not hide system status or the sing-box version on the overview; `state.json` write failures surface as admin warnings.
- Install and update scripts verify state-directory permissions and a test write.
- Actions (Jobs, one at a time): restart, sb_update, os_update, refresh, upload, restore, user_*, domain.
- VPN users are edited in the config text with comments preserved; lock uses `#sbm-blocked#`.
- nginx: when `nginx_managed` — set-domain / snippets / zone limit_req; otherwise nginx-refresh.

## Dependencies

See README.en.md and INSTALL.en.md. The panel is stdlib-only; sb-traffic uses a venv with grpcio/protobuf and sing-box API 1.14+.

## Quality checks

Locally: `check.ps1` / `check.sh` (ruff E/F/B/S, ShellCheck, basedpyright + baseline, `tests/`). Do not split `sb_panel.py` until tests are expanded (SPEC §5.3).

## Versions

Any code fix → bump `VERSION` in `sb_panel.py`, update CHANGELOG / INSTALL / README, and the release name.
