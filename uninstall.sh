#!/bin/bash
# Uninstall sb-panel / Удаление sb-panel (does not remove sb-traffic or sing-box config)
#   sudo bash uninstall.sh
#   sudo bash uninstall.sh --yes
set -euo pipefail
cd "$(dirname "$0")"

UI_LANG="${SBM_LANG:-}"
[ -f /etc/sb-panel/ui_lang ] && UI_LANG="${UI_LANG:-$(tr -d ' \n' </etc/sb-panel/ui_lang)}"
case "$(echo "${UI_LANG:-}" | tr '[:upper:]' '[:lower:]')" in
  en|english) UI_LANG=en ;;
  *)
    if [ "${1:-}" != "--yes" ] && [ "${1:-}" != "-y" ] && [ -t 0 ]; then
      echo "Language / Язык:"
      echo "  1) Русский"
      echo "  2) English"
      read -r -p "Select / Выберите [1/2]: " _lsel || true
      case "$(echo "${_lsel:-1}" | tr '[:upper:]' '[:lower:]')" in 2|en|e) UI_LANG=en ;; *) UI_LANG=ru ;; esac
    else
      UI_LANG=ru
    fi
    ;;
esac
L() { if [ "$UI_LANG" = en ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }

[ "$(id -u)" = 0 ] || { echo "$(L "Запускайте от root" "Run as root")"; exit 1; }
YES=0
[ "${1:-}" = "--yes" ] || [ "${1:-}" = "-y" ] && YES=1
if [ "$YES" != 1 ] && [ -t 0 ]; then
  read -r -p "$(L "Удалить sb-panel (служба, /opt/sb-panel, /etc/sb-panel, /var/lib/sb-panel)? [y/N]: " "Remove sb-panel (unit, /opt/sb-panel, /etc/sb-panel, /var/lib/sb-panel)? [y/N]: ")" a || true
  case "$(echo "${a:-}" | tr '[:upper:]' '[:lower:]')" in y|yes) ;; *) echo "$(L "Отменено" "Cancelled")"; exit 1;; esac
fi
systemctl stop sb-panel 2>/dev/null || true
systemctl disable sb-panel 2>/dev/null || true
rm -f /etc/systemd/system/sb-panel.service /etc/systemd/system/sb-panel-upgrade.service
systemctl daemon-reload || true
rm -rf /opt/sb-panel /etc/sb-panel /var/lib/sb-panel
rm -f /etc/nginx/snippets/sb-panel.conf /etc/nginx/snippets/sb-panel-proxy.conf \
      /etc/nginx/conf.d/sb-panel-zone.conf /etc/nginx/conf.d/sb-panel-site.conf 2>/dev/null || true
if command -v nginx >/dev/null && nginx -t 2>/dev/null; then
  systemctl reload nginx 2>/dev/null || true
fi
echo "$(L "sb-panel удалена. sb-traffic и /etc/sing-box не изменялись." "sb-panel removed. sb-traffic and /etc/sing-box were not changed.")"
echo "  $(L "убрать sb-traffic" "remove sb-traffic"): systemctl disable --now sb-traffic; rm -rf /opt/sb-traffic /etc/sb-traffic.env /var/lib/sb-traffic"
