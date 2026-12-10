#!/bin/bash
# Download sb-panel from GitHub and run install.sh / update.sh.
#   curl -fsSL https://raw.githubusercontent.com/martkotur1973/sb-panel/v1.0.3/install-remote.sh | sudo bash
# Optional: SB_PANEL_REPO=martkotur1973/sb-panel SB_PANEL_REF=v1.0.3 SBM_LANG=en
set -euo pipefail
# Терминал для вопросов (при `curl ... | sudo bash` stdin — pipe, а не терминал).
TTY_OK=0
if (exec </dev/tty) 2>/dev/null; then TTY_OK=1; fi
[ "$(id -u)" = 0 ] || { echo "Run as root (sudo) / Запускайте от root"; exit 1; }

# Language first if interactive and not set
UI_LANG="${SBM_LANG:-}"
case "$(echo "${UI_LANG:-}" | tr '[:upper:]' '[:lower:]')" in
  en|english) export SBM_LANG=en ;;
  ru|russian|рус*) export SBM_LANG=ru ;;
  *)
    if [ "$TTY_OK" = 1 ]; then
      echo "Language / Язык:"
      echo "  1) Русский"
      echo "  2) English"
      read -r -p "Select / Выберите [1/2]: " _lsel </dev/tty || true
      case "$(echo "${_lsel:-1}" | tr '[:upper:]' '[:lower:]')" in 2|en|e) export SBM_LANG=en ;; *) export SBM_LANG=ru ;; esac
    else
      export SBM_LANG=en
    fi
    ;;
esac

REPO="${SB_PANEL_REPO:-martkotur1973/sb-panel}"
REF="${SB_PANEL_REF:-v1.0.3}"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
echo "== download github.com/$REPO @$REF"

ok=0
if curl -fsSL "https://github.com/$REPO/archive/refs/tags/$REF.tar.gz" -o "$TMP/src.tgz"; then ok=1
elif curl -fsSL "https://github.com/$REPO/archive/refs/heads/$REF.tar.gz" -o "$TMP/src.tgz"; then ok=1
fi
if [ "$ok" != 1 ]; then
  echo "!! failed to download $REPO @$REF — check SB_PANEL_REPO / SB_PANEL_REF"
  exit 1
fi

tar -xzf "$TMP/src.tgz" -C "$TMP"
SRC=$(find "$TMP" -maxdepth 1 -type d -name 'sb-panel-*' | head -1)
[ -n "$SRC" ] && [ -f "$SRC/install.sh" ] || { echo "!! archive has no install.sh"; exit 1; }
cd "$SRC"
if [ -f /opt/sb-panel/sb_panel.py ] && [ -f /etc/sb-panel/config.json ]; then
  echo "== already installed — update.sh"; exec bash update.sh
fi
# SBM_* (в т.ч. SBM_START_PASSWORD) передаются дальше через окружение.
[ -n "${SBM_START_PASSWORD+x}" ] && export SBM_START_PASSWORD
exec bash install.sh "$@"
