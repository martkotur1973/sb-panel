# sb-panel 1.0.7 — установка и эксплуатация

· [English](INSTALL.en.md)

Панель состояния и управления сервером **sing-box**. Два режима доступа (выбор в `install.sh`).

## 1. Установка

Нужно: Ubuntu/Debian, Python 3.8+, nginx (для режима nginx), sing-box с `experimental.clash_api`. Для таблицы трафика — sing-box 1.14+ с `services` → `api` и доступ к pypi.org.

```bash
sudo bash install.sh
```

**Первый вопрос — язык** (русский / English). Дальше установщик:

1. Спрашивает **режим доступа**:
   - **nginx** — `127.0.0.1:порт`, снаружи HTTPS; дальше — `base_path`, домен, сам ли настраивать nginx;
   - **автономно** — `0.0.0.0:порт` без nginx, службы: только `sing-box`.
2. Копирует код в `/opt/sb-panel`, создаёт `/etc/sb-panel/config.json` (600), каталог `/var/lib/sb-panel` (`root:root`, `0700`) с проверкой пробной записи, и службу `sb-panel`.
3. **Inbound’ы** читает из конфига sing-box; Enter — все найденные.
4. Запрашивает **стартовый пароль** пользователей панели.
5. Ставит **sb-traffic**, если в конфиге есть `services[].type=api`.
6. В режиме nginx при `nginx_managed=true` — `set-domain`.

Уже стоит — `install.sh` вызывает `update.sh` (настройки не затираются).

### Переменные окружения установщика

| Переменная | Смысл |
|---|---|
| `SBM_LANG` | `ru` или `en` (язык установщика и UI по умолчанию) |
| `SBM_ACCESS_MODE` | `nginx` или `standalone` |
| `SBM_TITLE` | заголовок панели |
| `SBM_ADMIN_LOGIN` / `SBM_ADMIN_PASS` | администратор (пароль пустой → случайный) |
| `SBM_START_PASSWORD` | стартовый пароль учёток пользователей |
| `SBM_LISTEN` | например `127.0.0.1:8888` или `0.0.0.0:8888` |
| `SBM_BASE_PATH` | ``, `/panel`, `/monitor`… (в автономном — корень) |
| `SBM_DOMAIN` | домен HTTPS (режим nginx) |
| `SBM_NGINX_MANAGED` | `true` / `false` |
| `SBM_SERVICES` | например `nginx,sing-box` или `sing-box` |
| `SBM_SINGBOX_CONFIG` | путь к JSON sing-box |
| `SBM_MANAGED_INBOUNDS` | теги через запятую (пусто — все из конфига) |
| `SBM_LINKS_HOST` / `SBM_LINKS_PORT` | адрес в клиентских ссылках |
| `SBM_BACKUP_DIR` | папка копий конфига |
| `SBM_TZ` | часовой пояс для юнита |
| `SBM_TELEGRAM_*` | опционально при установке |

Флаг `--yes` — без подтверждений (для неинтерактивного режима вместе с `SBM_*`).

## 2. nginx и домен

**`nginx_managed: true` (по умолчанию):** «Настройки» → «Домен панели» или  
`sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py set-domain example.com`

- Блок server домена уже есть (с сертификатом) → в конец добавляется `include …/sb-panel.conf`.
- Блока нет → создаётся `sb-panel-site.conf`; сертификат — certbot dns-cloudflare (`/etc/letsencrypt/cloudflare.ini`).
- Перед правками — копии в `/var/lib/sb-panel/nginx-backup/`, затем `nginx -t`; ошибка → откат.

**`nginx_managed: false`:** домен и proxy настраиваете сами; установщик/панель делают только `nginx-refresh`.

Адреса панели **без** «/» в конце (`/login`, не `/login/`).

## 3. Действия администратора

Одновременно одно действие; ход на странице, итог — в Telegram (если включено). Перед операциями с конфигом — `sing-box check`.

| Действие | Поведение |
|---|---|
| Перезапустить sing-box | check → restart → ждать active |
| Обновить sing-box | стабильный релиз с GitHub, проверка конфига новой версией, откат при сбое |
| Обновить Linux | `apt-get upgrade`, sing-box на hold, unit `sb-panel-upgrade` |
| Загрузить / восстановить конфиг | check → копия → установка → restart; сбой → прежний файл |

## 4. Пользователи VPN и панели

- Управление только inbound’ами из `managed_inbounds`.
- Блокировка — комментирование записи префиксом `#sbm-blocked#`.
- Каждый пользователь sing-box = учётка панели; стартовый пароль задаётся при установке.
- Администратор — отдельная запись (`auth.admin`).

## 5. Telegram

См. [docs/TELEGRAM.md](docs/TELEGRAM.md). Коротко: @BotFather → токен → Настройки → «Найти chat_id» → события → «Проверить».

## 6. Обслуживание

```bash
sudo bash update.sh
sudo bash update.sh --rollback
journalctl -u sb-panel -f
sudo SBM_CONFIG=/etc/sb-panel/config.json python3 /opt/sb-panel/sb_panel.py passwd admin
sudo systemctl restart sb-panel
sudo bash sb-traffic/install-sb-traffic.sh
```

## 7. Типичные проблемы

| Симптом | Что сделать |
|---|---|
| 502 | `systemctl status sb-panel`, `journalctl -u sb-panel -n 50` |
| Нет данных о трафике | `services.api` в sing-box 1.14+ и работающий `sb-traffic` |
| Загрузка конфига 413 | `nginx-refresh` или `client_max_body_size 4m` для `/api/config` |
| Все как 127.0.0.1 | `real_ip_header proxy_protocol` + `set_real_ip_from` |
| Ссылка не подключается | `links.host` и path/serviceName vs nginx |
| Предупреждение о `state.json` / сбой install или update | `chown root:root /var/lib/sb-panel && chmod 700 /var/lib/sb-panel`; повторите `update.sh` |

См. также [docs/SINGBOX-API.md](docs/SINGBOX-API.md).
