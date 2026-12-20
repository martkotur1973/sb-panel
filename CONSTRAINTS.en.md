# sb-panel 1.0.7 constraints

· [Русский](CONSTRAINTS.md)

- Python 3.8+, stdlib only. A separate venv is used by sb-traffic (grpc), not by the panel.
- State directory `/var/lib/sb-panel` must be `root:root` with mode `0700`; install and update verify ownership, permissions, and a test write.
- Service runs as root without `ProtectSystem=strict` (needs sing-box config writes, dpkg, systemd-run).
- Sessions and the current job log are in memory: restarting the panel requires a new login.
- New accounts get the **start password chosen at install** until the user changes it.
- sing-box config as a directory (`-C`): upload, restore, and user edits are unavailable.
- `precheck_cmd` — only `sing-box check` with fixed flags.
- No package signatures for sing-box downloads.
- `config.dist.json` is a key sample without secrets; the live config is created only by `init` / the installer.
