# sing-box: clash_api и API для панели

· [English](SINGBOX-API.en.md)

Панели нужны два локальных интерфейса sing-box:

| Зачем | Где в конфиге | Кто использует |
|---|---|---|
| Проверка outbound’ов | `experimental.clash_api` | сама панель |
| Трафик и IP по пользователям | `services[]` → `type: "api"` | **sb-traffic** (sing-box **1.14+**) |

Оба слушайте только на `127.0.0.1`. После правки: `sing-box check -c /etc/sing-box/config.json` и `systemctl restart sing-box`.

## 1. clash_api

В корень конфига (или дополните существующий блок `experimental`):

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

- `external_controller` — адрес, который панель опрашивает (`/proxies`, delay).
- `secret` — необязателен, если API только на localhost. Если задали — укажите тот же в «Настройках» панели (или оставьте пустым в панели: возьмёт из конфига).
- Порт любой свободный; часто используют `9090` / `9099`.

Пустой `secret` и слушать не localhost — не делайте.

## 2. services API (для sb-traffic)

Нужен sing-box **≥ 1.14**. Добавьте в массив `services` (создайте ключ, если его нет):

```json
{
  "services": [
    {
      "type": "api",
      "tag": "api",
      "listen": "127.0.0.1",
      "listen_port": 9091,
      "secret": "ЗАМЕНИТЕ_НА_СЛУЧАЙНУЮ_СТРОКУ"
    }
  ]
}
```

Секрет:

```bash
sing-box generate rand --hex 32
```

Установщик `sb-traffic` сам читает `listen` / `listen_port` / `secret` из конфига и пишет их в `/etc/sb-traffic.env`.

Без этого блока таблица «Пользователи и трафик» в панели будет пустой (`Нет данных о трафике`).

## 3. Проверка

```bash
sing-box check -c /etc/sing-box/config.json
systemctl restart sing-box

# clash_api
curl -fsS http://127.0.0.1:9099/version

# API (порт/secret — свои)
# sb-traffic после установки:
curl -fsS http://127.0.0.1:9550/healthz
```

В панели: «Обзор» → outbound’ы без ошибки clash_api; трафик обновляется, если sb-traffic активен.
