# Changelog

· [English](CHANGELOG.en.md)

## 1.0.1

- `init` читает `SBM_START_PASSWORD` (обязателен) — установка больше не падает на validate.
- `serve` не создаёт конфиг с паролем-маркером `dehttp`; без конфига — ошибка и ссылка на `init`.
- CSP: убран inline-скрипт i18n; `app.js` загружает `static/i18n.json` (совместимо с `script-src 'self'`).
- TZ в unit: только безопасный IANA-подобный шаблон.
- Скриншот настроек без демонстрации `dehttp`; `config.dist.json` дополнен.

## 1.0

- Публичный пакет для любого сервера с sing-box (GPL-3.0).
- `install.sh`: **сначала язык** (ru/en), режим nginx/автономно, стартовый пароль, inbound’ы из конфига.
- UI панели: русский / English, переключатель в шапке.
- Документация RU + EN: README, INSTALL, SINGBOX-API, TELEGRAM, CONSTRAINTS, CHANGELOG.
- `install-remote.sh`, `update.sh`, `uninstall.sh` с выбором языка.

## Ранее (линия m10 / sb-monitor)

- 2.2.x — универсальная установка, nginx/standalone, inbound’ы из конфига.
- 2.1.0 / 1.2.0 — учётные записи из sing-box, общий код панелей, Telegram, домен nginx.
