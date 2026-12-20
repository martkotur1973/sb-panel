# sb-panel 1.0.7 — контекст для сопровождения

· [English](CONTEXT.en.md)

Универсальная панель мониторинга/управления sing-box (+ nginx в режиме nginx). Один Python-файл + static + компонент sb-traffic.

## Архитектура

- Служба systemd `sb-panel` → `python3 /opt/sb-panel/sb_panel.py serve` (root; listen зависит от режима доступа).
- Настройки: `/etc/sb-panel/config.json`. Состояние: `/var/lib/sb-panel` (`root:root`, `0700`; один `state.json`). Язык UI: `/etc/sb-panel/ui_lang`.
- Проверки: systemd, clash_api, диск, `sing-box check`, версия с GitHub, apt, sb-traffic. Сбой проверки конфига не скрывает состояние системы и версию sing-box на обзоре; сбой записи `state.json` — предупреждение для администратора.
- Установка/обновление проверяют права каталога состояния и пробную запись.
- Действия (Jobs, по одному): restart, sb_update, os_update, refresh, upload, restore, user_*, domain.
- Пользователи VPN правятся в тексте конфига с сохранением комментариев; блокировка — `#sbm-blocked#`.
- nginx: при `nginx_managed` — set-domain / snippets / zone limit_req; иначе nginx-refresh.

## Зависимости

См. README.md и INSTALL.md. Панель — только stdlib; sb-traffic — venv с grpcio/protobuf и API sing-box 1.14+.

## Проверки качества

Локально: `check.ps1` / `check.sh` (ruff E/F/B/S, ShellCheck, basedpyright + baseline, `tests/`). Разбиение `sb_panel.py` — только после расширения тестов (SPEC §5.3).

## Версии

Правило: любое исправление кода — новый номер `VERSION` в `sb_panel.py`, правка CHANGELOG/INSTALL/README и имени релиза.
