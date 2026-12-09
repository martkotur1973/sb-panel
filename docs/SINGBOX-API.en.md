# sing-box: clash_api and API for the panel

· [Русский](SINGBOX-API.md)

The panel needs two local sing-box interfaces:

| Purpose | Config location | Used by |
|---|---|---|
| Outbound checks | `experimental.clash_api` | the panel |
| Per-user traffic and IPs | `services[]` → `type: "api"` | **sb-traffic** (sing-box **1.14+**) |

Listen on `127.0.0.1` only. After editing: `sing-box check -c /etc/sing-box/config.json` and `systemctl restart sing-box`.

## 1. clash_api

In the config root (or extend an existing `experimental` block):

```json
{
  "experimental": {
    "clash_api": {
      "external_controller": "127.0.0.1:9099",
      "secret": ""
    }
  }
}
```

- `external_controller` — address the panel polls (`/proxies`, delay).
- `secret` — optional if the API is localhost-only. If set, put the same value in panel Settings (or leave empty in the panel to take it from the config).
- Any free port; `9090` / `9099` are common.

Do not use an empty `secret` while listening on a non-localhost address.

## 2. services API (for sb-traffic)

Requires sing-box **≥ 1.14**. Add to the `services` array (create the key if missing):

```json
{
  "services": [
    {
      "type": "api",
      "tag": "api",
      "listen": "127.0.0.1",
      "listen_port": 9091,
      "secret": "REPLACE_WITH_A_RANDOM_STRING"
    }
  ]
}
```

Generate a secret:

```bash
sing-box generate rand --hex 32
```

The `sb-traffic` installer reads `listen` / `listen_port` / `secret` from the config and writes `/etc/sb-traffic.env`.

Without this block the “Users and traffic” table stays empty.

## 3. Verify

```bash
sing-box check -c /etc/sing-box/config.json
systemctl restart sing-box

# clash_api
curl -fsS http://127.0.0.1:9099/version

# after sb-traffic is installed:
curl -fsS http://127.0.0.1:9550/healthz
```

In the panel: Overview → outbounds without a clash_api error; traffic updates when sb-traffic is active.
