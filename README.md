# sb-panel 1.0.2

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL%203.0-blue.svg)](LICENSE)

· [English](README.en.md)

Панель мониторинга и управления VPN-сервером на **sing-box**.

Ставится на Ubuntu/Debian. Параметры задаются в ходе `install.sh` (или через `SBM_*`).

**Режим доступа:**
- **nginx** — `127.0.0.1`, снаружи HTTPS через nginx;
- **автономно** — `0.0.0.0:порт` без nginx, вход формой панели.

## Скриншоты

| Обзор | Пользователи VPN | Настройки |
|---|---|---|
| ![Обзор](docs/screenshots/overview.jpg) | ![Пользователи](docs/screenshots/users.jpg) | ![Настройки](docs/screenshots/settings.jpg) |

## Возможности

- Обзор: службы, outbound’ы (clash_api), система, проблемы, трафик и IP
- Управление: перезапуск / обновление sing-box и Linux, загрузка и откат конфига
- Пользователи VPN: создание, блокировка, ссылки подключения
- Учётные записи панели из пользователей sing-box (стартовый пароль — при установке)
- Домен через nginx (опционально) и уведомления в Telegram
- Языки интерфейса: русский / English (переключатель в шапке)

## Требования

| Компонент | Зачем |
|---|---|
| Ubuntu/Debian, **Python 3.8+** (stdlib) | панель |
| **sing-box** (служба) | мониторинг и управление |
| `experimental.clash_api` | outbound’ы — см. [docs/SINGBOX-API.md](docs/SINGBOX-API.md) |
| sing-box **1.14+** `services[].type=api` | трафик (sb-traffic) — там же |
| **nginx** | только в режиме nginx |
| pypi.org | grpcio/protobuf для sb-traffic |
| (опц.) certbot + Cloudflare | новый домен |

## Установка / обновление / удаление с GitHub

Репозиторий: [martkotur1973/sb-panel](https://github.com/martkotur1973/sb-panel). Тег: `v1.0.2`.

```bash
# Установка (или обновление, если панель уже стоит)
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/install-remote.sh | sudo bash
```

Установщик спрашивает стартовый пароль пользователей прямо в терминале (через `/dev/tty`), даже если запущен через pipe. Если терминала нет, его можно задать заранее переменной `SBM_START_PASSWORD` (не короче 6 символов):

```bash
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/install-remote.sh | sudo SBM_START_PASSWORD='стартовый-для-юзеров' bash
```

```bash
# Обновление из свежего клона / распакованного архива
git clone --branch v1.0.2 --depth 1 https://github.com/martkotur1973/sb-panel.git
cd sb-panel && sudo bash update.sh
# если панели ещё нет — sudo bash install.sh
```

```bash
# Удаление
curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.2/uninstall.sh | sudo bash -s -- --yes
# или локально на сервере:
# sudo bash /opt/sb-panel/uninstall.sh
```

Альтернатива — архив релиза:

```bash
curl -fsSL -o sb-panel.tgz https://github.com/martkotur1973/sb-panel/archive/refs/tags/v1.0.2.tar.gz
tar -xzf sb-panel.tgz && cd sb-panel-1.0.2
sudo bash install.sh
```

## Быстрый старт (из папки)

```bash
sudo bash install.sh
```

Установщик **сначала спрашивает язык** (русский / English), затем: режим, заголовок, логин/пароль администратора, **стартовый пароль пользователей**, путь к конфигу sing-box, порт, (для nginx — путь и домен), inbound’ы из конфига, ссылки, TZ, Telegram.

### Без вопросов

```bash
sudo \
  SBM_LANG=ru \
  SBM_ACCESS_MODE=standalone \
  SBM_TITLE=myserver \
  SBM_ADMIN_LOGIN=admin \
  SBM_ADMIN_PASS='длинный-пароль-админа' \
  SBM_START_PASSWORD='стартовый-для-юзеров' \
  SBM_SINGBOX_CONFIG=/etc/sing-box/config.json \
  SBM_LINKS_HOST=vpn.example.com \
  bash install.sh --yes
```

## Документация

- [INSTALL.md](INSTALL.md) / [INSTALL.en.md](INSTALL.en.md) — установка и эксплуатация
- [docs/SINGBOX-API.md](docs/SINGBOX-API.md) / [docs/SINGBOX-API.en.md](docs/SINGBOX-API.en.md) — clash_api и services API
- [docs/TELEGRAM.md](docs/TELEGRAM.md) / [docs/TELEGRAM.en.md](docs/TELEGRAM.en.md) — Telegram-бот
- [CHANGELOG.md](CHANGELOG.md) · [CONSTRAINTS.md](CONSTRAINTS.md) · [CONTEXT.md](CONTEXT.md) ([EN](CHANGELOG.en.md), [EN](CONSTRAINTS.en.md), [EN](CONTEXT.en.md))

## После установки

```bash
# Журнал службы в реальном времени
journalctl -u sb-panel -f

# Сменить логин/пароль администратора панели
sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py passwd admin

# Обновить панель из текущей папки с исходниками (после git pull / нового архива)
sudo bash /opt/sb-panel/update.sh

# Откатить файлы панели к предыдущей копии, сделанной update.sh
sudo bash /opt/sb-panel/update.sh --rollback

# Удалить панель (служба, /opt/sb-panel, конфиг — по запросам скрипта)
sudo bash /opt/sb-panel/uninstall.sh
```

## Структура

```
sb-panel/
  sb_panel.py, static/, sb-traffic/
  install.sh, install-remote.sh, update.sh, uninstall.sh
  sb-panel.service, config.dist.json
  docs/  (SINGBOX-API, TELEGRAM, screenshots)
```

## Безопасность

- Режим nginx: только `127.0.0.1` + HTTPS снаружи
- PBKDF2, CSRF, Origin, CSP; лимит попыток входа
- Служба от root (нужны конфиг sing-box и dpkg) — пароль администратора = доступ к серверу

## Лицензия

**[GPL-3.0](LICENSE)** (GNU General Public License v3.0).

Вы можете свободно использовать, изучать, изменять и распространять это ПО на условиях GPL-3.0 (в том числе обязанность сохранять ту же лицензию для производных работ, распространяемых далее).

Программное обеспечение поставляется **«как есть» (AS IS)**, без каких‑либо явных или подразумеваемых гарантий. **Авторы не несут ответственности** за ущерб, убытки или иные последствия использования — подробности в разделах 15–16 текста [LICENSE](LICENSE). Перед установкой на боевой сервер проверьте конфигурацию и сделайте резервные копии.

Версия: **1.0.2**.
