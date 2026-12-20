#!/bin/bash
# Update sb-panel / Обновление sb-panel
#   sudo bash update.sh
#   sudo bash update.sh --check
#   sudo bash update.sh --rollback
set -euo pipefail
trap 'echo "!! line $LINENO: $BASH_COMMAND ($?)"' ERR
cd "$(dirname "$0")"

UI_LANG="${SBM_LANG:-}"
[ -f /etc/sb-panel/ui_lang ] && UI_LANG="${UI_LANG:-$(tr -d ' \n' </etc/sb-panel/ui_lang)}"
case "$(echo "${UI_LANG:-}" | tr '[:upper:]' '[:lower:]')" in
  en|english) UI_LANG=en ;;
  *)
    if [ -z "${SBM_LANG:-}" ] && [ -t 0 ] && [ "${1:-}" != "--check" ] && [ "${1:-}" != "--rollback" ]; then
      echo "Language / Язык:"
      echo "  1) Русский"
      echo "  2) English"
      read -r -p "Select / Выберите [1/2]: " _lsel || true
      case "$(echo "${_lsel:-1}" | tr '[:upper:]' '[:lower:]')" in 2|en|e) UI_LANG=en ;; *) UI_LANG=ru ;; esac
    else
      UI_LANG="${UI_LANG:-ru}"
      case "$UI_LANG" in en) ;; *) UI_LANG=ru ;; esac
    fi
    ;;
esac
L() { if [ "$UI_LANG" = en ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }

[ "$(id -u)" = 0 ] || { echo "$(L "Запускайте от root: sudo bash update.sh" "Run as root: sudo bash update.sh")"; exit 1; }
APP=/opt/sb-panel CONF=/etc/sb-panel/config.json UNIT=/etc/systemd/system/sb-panel.service
STATE=/var/lib/sb-panel B=/var/backups/sb-panel
run_py() { SBM_CONFIG="$CONF" SBM_STATE="$STATE" SBM_PRODUCT=sb-panel python3 "$APP/sb_panel.py" "$@"; }
port() { python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['listen'].rsplit(':',1)[1])" "$CONF" 2>/dev/null || echo 8888; }
base() { python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('base_path',''))" "$CONF" 2>/dev/null || true; }
health() {
  local p bp; p=$(port); bp=$(base)
  for i in $(seq 1 15); do
    curl -fsS -m 2 "http://127.0.0.1:$p${bp}/healthz" >/dev/null 2>&1 && systemctl is-active -q sb-panel && return 0
    sleep 1
  done
  return 1
}
restore() {
  echo "== $(L "откат из" "rollback from") $1"
  rm -rf "$APP.rb" && cp -a "$1/app" "$APP.rb" && rm -rf "$APP" && mv "$APP.rb" "$APP"
  [ -f "$1/sb-panel.service" ] && install -m 644 "$1/sb-panel.service" "$UNIT"
  [ -f "$1/config.json" ] && install -m 600 "$1/config.json" "$CONF"
  [ -f "$1/sb_traffic.py" ] && install -m 644 "$1/sb_traffic.py" /opt/sb-traffic/sb_traffic.py && systemctl restart sb-traffic || true
  systemctl daemon-reload; systemctl restart sb-panel
  if health; then echo "   $(L "откат выполнен" "rollback done"): sb-panel $(python3 "$APP/sb_panel.py" --version 2>/dev/null)"
  else echo "!! $(L "после отката служба не отвечает" "service not responding after rollback"): journalctl -u sb-panel -n 50"; fi
}
[ -f "$APP/sb_panel.py" ] || { echo "$(L "sb-panel не установлена — sudo bash install.sh" "sb-panel not installed — sudo bash install.sh")"; exit 1; }
if [ "${1:-}" = "--rollback" ]; then
  last=$(ls -1d $B/*/ 2>/dev/null | sort | tail -1)
  [ -n "$last" ] || { echo "$(L "резервных копий нет" "no backups")"; exit 1; }
  restore "${last%/}"; exit 0
fi
OLD=$(python3 "$APP/sb_panel.py" --version 2>/dev/null || echo "?"); NEW=$(SBM_PRODUCT=sb-panel python3 sb_panel.py --version)
echo "== sb-panel $OLD → $NEW"
if [ "${1:-}" = "--check" ]; then
  for f in sb_panel.py static/app.js static/app.css static/i18n.json; do
    [ -f "$f" ] || continue
    cmp -s "$f" "$APP/$f" 2>/dev/null && echo "   = $f" || echo "   ≠ $f"
  done
  exit 0
fi

D="$B/$(date +%Y%m%d-%H%M%S)"; install -d -m 700 "$D"
cp -a "$APP" "$D/app"; cp -a "$CONF" "$D/config.json"; [ -f "$UNIT" ] && cp -a "$UNIT" "$D/"
[ -f /opt/sb-traffic/sb_traffic.py ] && cp -a /opt/sb-traffic/sb_traffic.py "$D/"
ls -1d $B/*/ 2>/dev/null | sort | head -n -10 | xargs -r rm -rf
echo "   $(L "копия" "backup"): $D"
trap 'echo "!! $(L "ошибка — откат" "error — rollback")"; restore "$D"; exit 1' ERR

[[ ! -L "$STATE" ]] || { echo "!! $STATE: $(L 'символическая ссылка' 'symbolic link')"; exit 1; }
install -d -m 755 "$APP/static"; install -d -m 700 -o root -g root "$STATE" /etc/sb-panel
if ! python3 -c 'import sb_panel; sb_panel.check_state_storage()'; then
  echo "!! $STATE: $(L 'проверьте права и свободное место' 'check permissions and free space')"
  false
fi
install -m 755 sb_panel.py "$APP/"
install -m 644 static/app.js static/app.css "$APP/static/"
[ -f static/i18n.json ] && install -m 644 static/i18n.json "$APP/static/"
for f in INSTALL.md INSTALL.en.md README.md README.en.md update.sh install.sh uninstall.sh; do [ -f "$f" ] && install -m 644 "$f" "$APP/"; done
printf '%s\n' "$UI_LANG" > /etc/sb-panel/ui_lang
if [ -f "$UNIT" ] && grep -q '^Environment=TZ=' "$UNIT"; then
  CUR_TZ=$(awk -F= '/^Environment=TZ=/{print $2; exit}' "$UNIT")
  case "$CUR_TZ" in ''|*[!A-Za-z0-9_/+-]*) CUR_TZ=UTC ;; esac
  sed "s|^Environment=TZ=.*|Environment=TZ=${CUR_TZ}|" sb-panel.service > /tmp/sb-panel.service.$$
  install -m 644 /tmp/sb-panel.service.$$ "$UNIT"
  rm -f /tmp/sb-panel.service.$$
else
  install -m 644 sb-panel.service "$UNIT"
fi
run_py --check
systemctl daemon-reload
systemctl restart sb-panel
health || { echo "!! $(L "служба не отвечает" "service not responding")"; journalctl -u sb-panel -n 20 --no-pager || true; false; }

if [ -f /opt/sb-traffic/sb_traffic.py ]; then
  if ! cmp -s sb-traffic/sb_traffic.py /opt/sb-traffic/sb_traffic.py; then
    cp -a /opt/sb-traffic/sb_traffic.py "$D/" && bash sb-traffic/install-sb-traffic.sh \
      "$(python3 -c "import json;print(json.load(open('$CONF'))['singbox_config'])")" \
      || echo "! sb-traffic $(L "не обновлён" "not updated")"
  fi
elif [ -f sb-traffic/install-sb-traffic.sh ]; then
  echo "! sb-traffic $(L "не установлен" "not installed") — sudo bash sb-traffic/install-sb-traffic.sh"
fi

run_py nginx-refresh || echo "! nginx-refresh $(L "не выполнен" "skipped/failed")"
trap - ERR
echo "$(L "Готово" "Done"): sb-panel $NEW ($(L "копия" "backup"): $D)"
echo "journalctl -u sb-panel -f"
