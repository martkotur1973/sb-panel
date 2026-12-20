#!/bin/bash
# Универсальная установка sb-panel на любой сервер с sing-box.
#   sudo bash install.sh
# Все параметры запрашиваются интерактивно (или через переменные окружения SBM_* / флаги).
# Повторный запуск при уже установленной панели → update.sh (настройки сохраняются).
set -euo pipefail
# Терминал для вопросов: при `curl ... | sudo bash` stdin — это pipe со скриптом,
# поэтому читаем из /dev/tty, если он доступен.
TTY_OK=0
if (exec </dev/tty) 2>/dev/null; then TTY_OK=1; fi
have_tty() { [ "$TTY_OK" = 1 ]; }
trap 'echo "!! установка остановлена: строка $LINENO, команда: $BASH_COMMAND (код $?)"' ERR
cd "$(dirname "$0")"

DOMAIN=""
NONINTERACTIVE=0
UI_LANG="${SBM_LANG:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --yes|-y) NONINTERACTIVE=1; shift ;;
    --lang) UI_LANG="$2"; shift 2 ;;
    --help|-h)
      echo "Usage: sudo bash install.sh [--domain DOMAIN] [--lang ru|en] [--yes]"
      echo "Использование: sudo bash install.sh [--domain ДОМЕН] [--lang ru|en] [--yes]"
      echo "  SBM_* env vars — see README.md / README.en.md"
      exit 0 ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
done

# --- 1. Language / Язык (первый пункт) ---
case "$(echo "${UI_LANG:-}" | tr '[:upper:]' '[:lower:]')" in
  en|english) UI_LANG=en ;;
  ru|russian|рус*) UI_LANG=ru ;;
  *)
    if [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
      UI_LANG=en
    else
      echo
      echo "Language / Язык:"
      echo "  1) Русский"
      echo "  2) English"
      read -r -p "Select / Выберите [1/2]: " _lsel </dev/tty || true
      case "$(echo "${_lsel:-1}" | tr '[:upper:]' '[:lower:]')" in
        2|en|e|english) UI_LANG=en ;;
        *) UI_LANG=ru ;;
      esac
    fi
    ;;
esac
export SBM_LANG="$UI_LANG"
L() { if [ "$UI_LANG" = en ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }

[ "$(id -u)" = 0 ] || { echo "$(L 'Запускайте от root: sudo bash install.sh' 'Run as root: sudo bash install.sh')"; exit 1; }
for f in sb_panel.py static/app.js static/app.css static/i18n.json sb-panel.service update.sh sb-traffic/sb_traffic.py sb-traffic/install-sb-traffic.sh; do
  [ -f "$f" ] || { echo "!! $(L "нет файла $f — запускайте из распакованного архива" "missing $f — run from the unpacked archive")"; exit 1; }
done
if [ -f /opt/sb-panel/sb_panel.py ] && [ -f /etc/sb-panel/config.json ]; then
  echo "== $(L 'sb-panel уже установлена — обновление (update.sh)' 'sb-panel already installed — running update.sh')"; exec bash update.sh
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { echo "!! $(L 'нужен Python 3.8+' 'Python 3.8+ required')"; exit 1; }
command -v nginx >/dev/null || echo "! $(L 'nginx не найден — внешний HTTPS через nginx не настроить' 'nginx not found — external HTTPS via nginx will not be configured')"
command -v sing-box >/dev/null || echo "! $(L 'sing-box не найден в PATH' 'sing-box not found in PATH')"

ask() {
  local _var="$1" _q="$2" _def="${3:-}" _ans=""
  if [ -n "${!_var:-}" ]; then
    return 0
  fi
  if [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
    printf -v "$_var" '%s' "$_def"
    return 0
  fi
  if [ -n "$_def" ]; then
    read -r -p "$_q [$_def]: " _ans </dev/tty || true
  else
    read -r -p "$_q: " _ans </dev/tty || true
  fi
  printf -v "$_var" '%s' "${_ans:-$_def}"
}

ask_secret() {
  local _var="$1" _q="$2" _ans=""
  if [ -n "${!_var:-}" ]; then
    return 0
  fi
  if [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
    printf -v "$_var" '%s' ""
    return 0
  fi
  read -r -s -p "$(L "$_q (пусто — сгенерировать): " "$_q (empty — generate): ")" _ans </dev/tty || true
  echo >/dev/tty
  printf -v "$_var" '%s' "$_ans"
}

yesno() {
  local _var="$1" _q="$2" _def="${3:-y}" _ans="" _dlabel
  if [ -n "${!_var:-}" ]; then
    return 0
  fi
  case "$_def" in y|Y|yes) _dlabel="Y/n";; *) _dlabel="y/N"; _def=n;; esac
  if [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
    printf -v "$_var" '%s' "$_def"
    return 0
  fi
  read -r -p "$_q [$_dlabel]: " _ans </dev/tty || true
  _ans=$(echo "${_ans:-$_def}" | tr '[:upper:]' '[:lower:]')
  case "$_ans" in y|yes|1|true|on) printf -v "$_var" '%s' "y";; *) printf -v "$_var" '%s' "n";; esac
}

port_free() {
  ! ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$1\$"
}

guess_domain() {
  local ngt guess=""
  if command -v nginx >/dev/null; then
    ngt=$(nginx -T 2>/dev/null || true)
    guess=$(printf '%s\n' "$ngt" | awk '
      /^[ \t]*server_name[ \t]/{n=$2}
      !g && /(grpc_pass|proxy_pass)[ \t]+[^;]*(127\.0\.0\.1|localhost)/ {
        gsub(";","",n); if (n!="" && n!="_") { g=n }
      }
      END{print g}')
  fi
  echo "$guess"
}

# Inbound'ы с пользователями — через read_singbox панели (JSONC, как в runtime).
# Печать: tag<TAB>type<TAB>users_count
list_inbounds() {
  local conf="$1"
  [ -f "$conf" ] || return 0
  python3 - "$conf" sb_panel.py <<'PY' 2>/dev/null || true
import importlib.util, sys
spec = importlib.util.spec_from_file_location("sbp", sys.argv[2])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
try:
    sb = m.read_singbox(sys.argv[1])
except Exception:
    sys.exit(0)
USER_TYPES = {
    "vless", "vmess", "trojan", "shadowsocks", "hysteria", "hysteria2",
    "tuic", "anytls", "naive", "shadowtls", "mixed",
}
for ib in sb.get("inbounds") or []:
    tag = ib.get("tag")
    if not tag:
        continue
    typ = (ib.get("type") or "").lower()
    if "users" not in ib and typ not in USER_TYPES:
        continue
    n = len(ib.get("users") or [])
    print(f"{tag}\t{typ or '?'}\t{n}")
PY
}

echo
echo "=== $(L "Установка" "Installing") sb-panel $(python3 sb_panel.py --version 2>/dev/null || echo '?') ==="
echo "$(L "Язык: русский. Параметры — вопросы ниже или SBM_*." "Language: English. Answer prompts below or use SBM_*.")"
echo

# --- сбор параметров ---
TITLE="${SBM_TITLE:-}"
ADMIN_LOGIN="${SBM_ADMIN_LOGIN:-}"
ADMIN_PASS="${SBM_ADMIN_PASS:-}"
SBCONF="${SBM_SINGBOX_CONFIG:-}"
LISTEN="${SBM_LISTEN:-}"
BASE_PATH="${SBM_BASE_PATH-}"
HAS_BASE_PATH=0
[ "${SBM_BASE_PATH+x}" = x ] && HAS_BASE_PATH=1
NGINX_MANAGED="${SBM_NGINX_MANAGED:-}"
ACCESS_MODE="${SBM_ACCESS_MODE:-}"
MANAGED_INBOUNDS="${SBM_MANAGED_INBOUNDS:-}"
LINKS_HOST="${SBM_LINKS_HOST:-}"
LINKS_PORT="${SBM_LINKS_PORT:-}"
BACKUP_DIR="${SBM_BACKUP_DIR:-}"
TZ_VAL="${SBM_TZ:-}"
TG_ENABLE="${SBM_TELEGRAM_ENABLE:-}"
TG_TOKEN="${SBM_TELEGRAM_TOKEN:-}"
TG_CHAT="${SBM_TELEGRAM_CHAT_ID:-}"
SERVICES="${SBM_SERVICES:-}"

HOST_SHORT=$(hostname -s 2>/dev/null || echo server)
ask TITLE "$(L "Заголовок панели (в интерфейсе и Telegram)" "Panel title (UI and Telegram)")" "$HOST_SHORT"
ask ADMIN_LOGIN "$(L "Логин администратора" "Administrator login")" "admin"
ask_secret ADMIN_PASS "$(L "Пароль администратора (≥8 символов)" "Administrator password (≥8 characters)")"
START_PASSWORD="${SBM_START_PASSWORD:-}"
# Нет переменной и нет терминала → понятная ошибка вместо бесконечного цикла «пароль не может быть пустым».
if [ -z "$START_PASSWORD" ] && { [ "$NONINTERACTIVE" = 1 ] || ! have_tty; }; then
  echo "!! $(L "стартовый пароль не задан, а терминала для ввода нет. Задайте SBM_START_PASSWORD, например:" "start password is not set and there is no terminal to ask for it. Set SBM_START_PASSWORD, for example:")"
  echo "   curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.7/install-remote.sh | sudo SBM_START_PASSWORD='<пароль ≥6>' bash"
  echo "   $(L "или запустите установку из распакованной папки: sudo bash install.sh" "or run the installer from the unpacked folder: sudo bash install.sh")"
  exit 1
fi
while true; do
  ask_secret START_PASSWORD "$(L "Стартовый пароль пользователей панели (≥6; для новых учёток из sing-box)" "Start password for panel users (≥6; new accounts from sing-box)")"
  if [ -z "$START_PASSWORD" ] && { [ "$NONINTERACTIVE" = 1 ] || ! have_tty; }; then
    echo "!! $(L "задайте SBM_START_PASSWORD" "set SBM_START_PASSWORD")"; exit 1
  fi
  if [ -z "$START_PASSWORD" ]; then
    echo "  $(L "пароль не может быть пустым" "password cannot be empty")"
    START_PASSWORD=""
    continue
  fi
  if [ "${#START_PASSWORD}" -lt 6 ]; then
    echo "  $(L "слишком короткий (нужно ≥6)" "too short (need ≥6)")"
    START_PASSWORD=""
    continue
  fi
  break
done

ask SBCONF "$(L "Путь к конфигу sing-box" "Path to sing-box config")" "/etc/sing-box/config.json"
if [ ! -f "$SBCONF" ]; then
  echo "! файл $SBCONF не найден — укажите существующий конфиг"
  ask SBCONF "Путь к конфигу sing-box" "$SBCONF"
fi
[ -f "$SBCONF" ] || echo "! конфиг всё ещё не найден — панель поставится, но пользователи/трафик появятся после указания верного пути в Настройках"

# --- режим доступа: nginx или автономно ---
if [ -z "$ACCESS_MODE" ]; then
  if [ -n "$LISTEN" ]; then
    case "$LISTEN" in
      0.0.0.0:*|\[::\]:*) ACCESS_MODE=standalone ;;
      *) ACCESS_MODE=nginx ;;
    esac
  elif [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
    ACCESS_MODE=nginx
  else
    echo
    echo "$(L "Режим доступа к панели:" "Panel access mode:")"
    echo "  1) nginx     — 127.0.0.1, HTTPS via nginx (VPS)"
    echo "  2) $(L "автономно" "standalone") — 0.0.0.0:port, no nginx"
    read -r -p "$(L "Выберите режим [1/2] (Enter — nginx): " "Choose mode [1/2] (Enter — nginx): ")" AM_SEL </dev/tty || true
    case "$(echo "${AM_SEL:-1}" | tr '[:upper:]' '[:lower:]')" in
      2|standalone|direct|auto|автоном*) ACCESS_MODE=standalone ;;
      *) ACCESS_MODE=nginx ;;
    esac
  fi
fi
case "$(echo "$ACCESS_MODE" | tr '[:upper:]' '[:lower:]')" in
  standalone|direct|auto|autonomous|автоном*) ACCESS_MODE=standalone ;;
  *) ACCESS_MODE=nginx ;;
esac
echo "== $(L "режим доступа" "access mode"): $ACCESS_MODE"

# порт и listen
PORT=""
if [ -n "$LISTEN" ]; then
  PORT="${LISTEN##*:}"
else
  if [ "$ACCESS_MODE" = standalone ]; then
    for p in 8888 8080 8890 18888; do
      if port_free "$p"; then PORT=$p; break; fi
    done
    PORT="${PORT:-8888}"
    ask PORT "Порт панели (слушать 0.0.0.0)" "$PORT"
  else
    for p in 8888 8889 8890 8891 18888; do
      if port_free "$p"; then PORT=$p; break; fi
    done
    PORT="${PORT:-8888}"
    ask PORT "Локальный порт панели (127.0.0.1)" "$PORT"
  fi
fi
if ! port_free "$PORT"; then
  echo "!! порт :$PORT занят — освободите или выберите другой"; exit 1
fi
if [ "$ACCESS_MODE" = standalone ]; then
  LISTEN="0.0.0.0:$PORT"
  NM_ENV=false
  NGINX_MANAGED=n
  if [ "$HAS_BASE_PATH" != 1 ]; then BASE_PATH=""; HAS_BASE_PATH=1; fi
  DOMAIN="${DOMAIN:-${SBM_DOMAIN:-}}"
  [ -z "$SERVICES" ] && SERVICES="sing-box"
else
  LISTEN="127.0.0.1:$PORT"
  if [ "$HAS_BASE_PATH" != 1 ]; then
    ask BASE_PATH "Путь панели на сайте (пусто = корень /, иначе /panel или /monitor)" "/panel"
  fi
  case "$BASE_PATH" in
    /) BASE_PATH="";;
    */) BASE_PATH="${BASE_PATH%/}";;
  esac
  GUESS_DOMAIN=$(guess_domain)
  DOMAIN="${DOMAIN:-${SBM_DOMAIN:-}}"
  ask DOMAIN "Домен панели (HTTPS)" "${DOMAIN:-$GUESS_DOMAIN}"
  if [ -z "$NGINX_MANAGED" ]; then
    yesno NGINX_MANAGED "Панель сама настраивает nginx для домена (рекомендуется)?" "y"
  fi
  case "$(echo "$NGINX_MANAGED" | tr '[:upper:]' '[:lower:]')" in
    y|yes|1|true|on) NM_ENV=true; NGINX_MANAGED=y ;;
    *) NM_ENV=false; NGINX_MANAGED=n ;;
  esac
  [ -z "$SERVICES" ] && SERVICES="nginx,sing-box"
fi

# inbounds — всегда из конфига sing-box (теги с users / подходящим type)
IB_RAW=$(list_inbounds "$SBCONF" || true)
IB_TAGS=()
IB_META=()
if [ -n "$IB_RAW" ]; then
  echo
  echo "Inbound'ы из конфига sing-box ($SBCONF):"
  i=1
  while IFS=$'\t' read -r tag typ cnt; do
    [ -z "$tag" ] && continue
    IB_TAGS+=("$tag")
    IB_META+=("$tag")
    printf "  %2d) %s  (%s, пользователей: %s)\n" "$i" "$tag" "${typ:-?}" "${cnt:-0}"
    i=$((i+1))
  done <<<"$IB_RAW"
fi
if [ -z "$MANAGED_INBOUNDS" ]; then
  if [ "${#IB_TAGS[@]}" -gt 0 ]; then
    join_ib() { local IFS=,; echo "$*"; }
    if [ "$NONINTERACTIVE" = 1 ] || ! have_tty; then
      MANAGED_INBOUNDS=$(join_ib "${IB_TAGS[@]}")
      echo "  → выбраны все (${MANAGED_INBOUNDS})"
    else
      echo "  Enter — все; номера через пробел — выбранные; или теги через запятую."
      read -r -p "Inbound'ы для управления пользователями: " SEL </dev/tty || true
      if [ -z "$SEL" ]; then
        MANAGED_INBOUNDS=$(join_ib "${IB_TAGS[@]}")
      elif echo "$SEL" | grep -qE '^[0-9 ]+$'; then
        MANAGED_INBOUNDS=""
        for n in $SEL; do
          idx=$((n-1))
          if [ "$idx" -ge 0 ] && [ "$idx" -lt "${#IB_TAGS[@]}" ]; then
            [ -n "$MANAGED_INBOUNDS" ] && MANAGED_INBOUNDS+=","
            MANAGED_INBOUNDS+="${IB_TAGS[$idx]}"
          fi
        done
      else
        MANAGED_INBOUNDS=$(echo "$SEL" | tr ' ' ',')
      fi
    fi
  else
    echo "! в конфиге не найдено inbound'ов с users — список можно задать позже в Настройках"
    ask MANAGED_INBOUNDS "Теги inbound'ов через запятую (можно пусто)" ""
  fi
fi

DEF_LINK_HOST="$DOMAIN"
[ -z "$DEF_LINK_HOST" ] && DEF_LINK_HOST=$(hostname -f 2>/dev/null || true)
ask LINKS_HOST "Адрес в ссылках клиентов (host/SNI)" "${LINKS_HOST:-$DEF_LINK_HOST}"
ask LINKS_PORT "Порт в ссылках клиентов" "${LINKS_PORT:-443}"
ask BACKUP_DIR "Папка копий конфига sing-box" "${BACKUP_DIR:-/root/sing-box-backup}"

if [ -z "$TZ_VAL" ]; then
  TZ_VAL=$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)
fi
ask TZ_VAL "Часовой пояс (TZ)" "$TZ_VAL"

yesno TG_ENABLE "Настроить Telegram сейчас?" "n"
if [ "$TG_ENABLE" = y ]; then
  ask TG_TOKEN "Токен бота (@BotFather)" ""
  ask TG_CHAT "chat_id (можно найти позже в Настройках)" ""
fi

echo
echo "--- сводка ---"
echo "  режим:         $ACCESS_MODE"
echo "  заголовок:     $TITLE"
echo "  администратор: $ADMIN_LOGIN"
echo "  listen:        $LISTEN"
echo "  base_path:     ${BASE_PATH:-/}"
echo "  domain:        ${DOMAIN:-—}"
echo "  nginx_managed: $NM_ENV"
echo "  services:      $SERVICES"
echo "  sing-box:      $SBCONF"
echo "  inbounds:      ${MANAGED_INBOUNDS:-—}"
echo "  links:         ${LINKS_HOST:-—}:$LINKS_PORT"
echo "  backup:        $BACKUP_DIR"
echo "  TZ:            $TZ_VAL"
echo "  telegram:      $TG_ENABLE"
echo "  start_password: (задан, ${#START_PASSWORD} символов)"
echo
if [ "$NONINTERACTIVE" != 1 ] && have_tty; then
  read -r -p "Продолжить установку? [Y/n]: " GO </dev/tty || true
  case "$(echo "${GO:-y}" | tr '[:upper:]' '[:lower:]')" in n|no) echo "Отменено"; exit 1;; esac
fi

# --- файлы ---
echo "== файлы: /opt/sb-panel"
install -d -m 755 /opt/sb-panel /opt/sb-panel/static
install -m 755 sb_panel.py /opt/sb-panel/
install -m 644 static/app.js static/app.css static/i18n.json /opt/sb-panel/static/
for f in INSTALL.md INSTALL.en.md README.md README.en.md CHANGELOG.md CHANGELOG.en.md \
         update.sh install.sh uninstall.sh install-remote.sh; do
  [ -f "$f" ] && install -m 644 "$f" /opt/sb-panel/
done
if [ -d docs ]; then
  install -d -m 755 /opt/sb-panel/docs
  cp -a docs/. /opt/sb-panel/docs/
fi
STATE=/var/lib/sb-panel
[[ ! -L "$STATE" ]] || { echo "!! $STATE: $(L 'символическая ссылка' 'symbolic link')"; exit 1; }
install -d -m 700 -o root -g root /etc/sb-panel "$STATE"
if ! python3 -c 'import sb_panel; sb_panel.check_state_storage()'; then
  echo "!! $STATE: $(L 'проверьте права и свободное место' 'check permissions and free space')"
  exit 1
fi
printf '%s\n' "$UI_LANG" > /etc/sb-panel/ui_lang
chmod 644 /etc/sb-panel/ui_lang

CONF=/etc/sb-panel/config.json

echo "== настройки: $CONF"
export SBM_CONFIG="$CONF" SBM_STATE="$STATE" SBM_PRODUCT=sb-panel
export SBM_TITLE="$TITLE" SBM_ADMIN_LOGIN="$ADMIN_LOGIN"
export SBM_LISTEN="$LISTEN" SBM_SINGBOX_CONFIG="$SBCONF"
export SBM_DOMAIN="$DOMAIN" SBM_BASE_PATH="$BASE_PATH"
export SBM_NGINX_MANAGED="$NM_ENV"
export SBM_ACCESS_MODE="$ACCESS_MODE"
export SBM_SERVICES="$SERVICES"
export SBM_MANAGED_INBOUNDS="$MANAGED_INBOUNDS"
export SBM_LINKS_HOST="$LINKS_HOST" SBM_LINKS_PORT="$LINKS_PORT"
export SBM_BACKUP_DIR="$BACKUP_DIR"
export SBM_START_PASSWORD="$START_PASSWORD"
[ -n "$ADMIN_PASS" ] && export SBM_ADMIN_PASS="$ADMIN_PASS"
python3 /opt/sb-panel/sb_panel.py init

if [ "$TG_ENABLE" = y ] && [ -n "$TG_TOKEN" ]; then
  python3 - "$CONF" "$TG_TOKEN" "$TG_CHAT" <<'PY'
import json, os, sys
p, token, chat = sys.argv[1:4]
c = json.load(open(p, encoding="utf-8"))
tg = c.setdefault("telegram", {})
tg["token"] = token
if chat:
    tg["chat_id"] = chat
    tg["enabled"] = True
tmp = p + ".tmp"
with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
    json.dump(c, f, ensure_ascii=False, indent=2); f.write("\n")
os.replace(tmp, p)
print("  telegram: токен записан" + (" и уведомления включены" if chat else " (включите в Настройках после chat_id)"))
PY
fi

# юнит с TZ (только IANA-подобные значения — без инъекции в unit)
echo "== служба sb-panel"
case "$TZ_VAL" in
  ''|*[!A-Za-z0-9_/+-]*) TZ_VAL=UTC ;;
esac
sed "s|^Environment=TZ=.*|Environment=TZ=$TZ_VAL|" sb-panel.service > /tmp/sb-panel.service.$$
install -m 644 /tmp/sb-panel.service.$$ /etc/systemd/system/sb-panel.service
rm -f /tmp/sb-panel.service.$$
systemctl daemon-reload
systemctl enable sb-panel 2>&1 | grep -v "^Created symlink" || true
systemctl restart sb-panel || true
sleep 2
if ! systemctl is-active --quiet sb-panel; then
  echo "!! служба не запустилась:"; journalctl -u sb-panel -n 30 --no-pager; exit 1
fi
echo "   служба работает"

# sb-traffic
if ! curl -fsS -m 3 http://127.0.0.1:9550/healthz >/dev/null 2>&1 || ! cmp -s sb-traffic/sb_traffic.py /opt/sb-traffic/sb_traffic.py 2>/dev/null; then
  bash sb-traffic/install-sb-traffic.sh "$SBCONF" \
    || echo "! sb-traffic не установлен — таблица трафика будет пустой (повторить: sudo bash sb-traffic/install-sb-traffic.sh)"
else
  echo "== sb-traffic работает"
fi

# nginx / домен — только в режиме nginx
if [ "$ACCESS_MODE" = nginx ]; then
  if [ -n "$DOMAIN" ] && command -v nginx >/dev/null; then
    if [ "$NM_ENV" = true ]; then
      echo "== nginx: https://$DOMAIN${BASE_PATH}/"
      if SBM_CONFIG="$CONF" SBM_STATE="$STATE" python3 /opt/sb-panel/sb_panel.py set-domain "$DOMAIN"; then
        systemctl restart sb-panel
      else
        echo "! домен не применён — панель на 127.0.0.1:$PORT; позже: «Настройки» → «Домен панели»"
        echo "  или: sudo SBM_CONFIG=$CONF python3 /opt/sb-panel/sb_panel.py set-domain $DOMAIN"
      fi
    else
      SBM_CONFIG="$CONF" SBM_STATE="$STATE" python3 /opt/sb-panel/sb_panel.py nginx-refresh \
        || echo "! nginx-refresh не удался — настройте proxy_pass на 127.0.0.1:$PORT вручную"
    fi
  fi
else
  echo "== автономный режим: nginx не настраивается"
fi

BP=$(python3 -c "import json;print(json.load(open('$CONF')).get('base_path',''))")
HP="http://127.0.0.1:$PORT${BP}/healthz"
if curl -fsS -m 3 "$HP" >/dev/null 2>&1; then
  echo "== проверка: служба отвечает на $HP"
else
  echo "! служба не отвечает на $HP — journalctl -u sb-panel -n 30"
fi

echo
IP=$(hostname -I 2>/dev/null | awk '{print $1}')
D=$(python3 -c "import json;print(json.load(open('$CONF')).get('domain',''))")
if [ "$ACCESS_MODE" = standalone ]; then
  if [ -n "$IP" ]; then
    echo "Готово. Панель (автономно): http://${IP}:$PORT${BP}/"
  else
    echo "Готово. Панель (автономно): http://<IP-сервера>:$PORT${BP}/"
  fi
  echo "  Откройте порт $PORT в firewall/UFW при необходимости. Вход — формой панели."
elif [ -n "$D" ]; then
  echo "Готово. Панель: https://$D${BP}/"
else
  echo "Готово. Домен не задан — локально: http://127.0.0.1:$PORT${BP}/ (через ssh-туннель)"
fi
python3 - "$CONF" <<'EOF'
import json, sys
c = json.load(open(sys.argv[1]))
a = (c.get("auth") or {}).get("admin") or {}
print(f"  администратор: {a.get('login')}" + ("  (пароль показан выше при init — сохраните)" if a.get("default") else ""))
print("  пользователи панели = пользователи sing-box (стартовый пароль задан при установке)")
ibs = c.get("managed_inbounds") or []
print("  managed_inbounds: " + (", ".join(ibs) if ibs else "—"))
EOF
echo "Журнал: journalctl -u sb-panel -f"
