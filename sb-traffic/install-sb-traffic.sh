#!/bin/bash
# Установка / обновление sb-traffic — учёт трафика и IP по пользователям sing-box (для таблицы трафика sb-monitor / sb-panel).
#   sudo bash sb-traffic/install-sb-traffic.sh [путь к конфигу sing-box]
# Адрес и secret API берутся из services[].type="api" конфига sing-box. Повторный запуск безопасен:
# обновляет sb_traffic.py и службу, база трафика (/var/lib/sb-traffic) сохраняется.
set -euo pipefail
trap 'echo "!! sb-traffic: остановлено в строке $LINENO: $BASH_COMMAND (код $?)"' ERR
SRC="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" = 0 ] || { echo "Запускайте от root"; exit 1; }
SBCONF="${1:-}"
for PC in /etc/sb-panel/config.json /etc/sb-monitor/config.json; do
  if [ -z "$SBCONF" ] && [ -f "$PC" ]; then
    SBCONF=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('singbox_config',''))" "$PC" || true)
  fi
done
SBCONF="${SBCONF:-/etc/sing-box/config.json}"
[ -f "$SBCONF" ] || { echo "!! нет конфига sing-box $SBCONF — укажите путь: bash $0 /путь/config.json"; exit 1; }

# код панели умеет читать конфиг sing-box с комментариями
MON=""
for f in "$SRC/../sb_panel.py" "$SRC/../sb_monitor.py" /opt/sb-panel/sb_panel.py /opt/sb-monitor/sb_monitor.py; do
  [ -z "$MON" ] && [ -f "$f" ] && MON="$f"
done
[ -n "$MON" ] || { echo "!! нет sb_panel.py рядом с установщиком"; exit 1; }
API=$(python3 - "$SBCONF" "$MON" <<'PY'
import sys, importlib.util
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
sb = m.read_singbox(sys.argv[1])
a = next((s for s in sb.get("services") or [] if s.get("type") == "api"), None)
if a:
    host = a.get("listen") or "127.0.0.1"
    host = "127.0.0.1" if host in ("::", "0.0.0.0") else host
    print(f"{host}:{a.get('listen_port', 9091)}\t{a.get('secret') or ''}")
PY
)
if [ -z "$API" ]; then
  echo "!! в $SBCONF нет services[].type=\"api\" — sb-traffic подключиться не к чему. Добавьте в конфиг sing-box (1.14+):"
  echo '   "services": [{"type": "api", "tag": "api", "listen": "127.0.0.1", "listen_port": 9091, "secret": "<sing-box generate rand --hex 32>"}]'
  exit 1
fi
ADDR=${API%%$'\t'*}; SECRET=${API#*$'\t'}
SBV=$(sing-box version 2>/dev/null | sed -n 's/^sing-box version //p' | head -1 || true)
echo "== sb-traffic: API sing-box $ADDR (sing-box ${SBV:-?})"
case "$SBV" in 1.1[0-3].*|1.[0-9].*) echo "! sing-box $SBV: сервис api появился в 1.14 — обновите sing-box, иначе sb-traffic не подключится";; esac

install -d /opt/sb-traffic
if [ ! -x /opt/sb-traffic/venv/bin/python ]; then
  echo "== окружение Python /opt/sb-traffic/venv (grpcio, protobuf)"
  if ! python3 -m venv /opt/sb-traffic/venv >/dev/null 2>&1; then
    PYV=$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv "python$PYV-venv" >/dev/null 2>&1 \
      || { apt-get update -qq >/dev/null 2>&1; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv "python$PYV-venv" >/dev/null; }
    rm -rf /opt/sb-traffic/venv
    python3 -m venv /opt/sb-traffic/venv
  fi
fi
/opt/sb-traffic/venv/bin/python -c 'import grpc, google.protobuf' 2>/dev/null || {
  /opt/sb-traffic/venv/bin/pip install -q --upgrade pip >/dev/null 2>&1 || true
  /opt/sb-traffic/venv/bin/pip install -q "grpcio>=1.50,<2" "protobuf>=4.21,<8" \
    || { echo "!! pip не смог установить grpcio и protobuf (нужен доступ к pypi.org)"; exit 1; }
}
echo "   $(/opt/sb-traffic/venv/bin/python -c 'import grpc,google.protobuf as p;print("grpcio",grpc.__version__,"· protobuf",p.__version__)')"

install -m 644 "$SRC/sb_traffic.py" /opt/sb-traffic/sb_traffic.py
install -m 644 "$SRC/sb-traffic.service" /etc/systemd/system/sb-traffic.service
( umask 077; printf 'SBT_API=%s\nSBT_SECRET=%s\n' "$ADDR" "$SECRET" > /etc/sb-traffic.env )
chmod 600 /etc/sb-traffic.env
systemctl daemon-reload
systemctl enable sb-traffic 2>&1 | grep -v '^Created symlink' || true
systemctl restart sb-traffic
for i in $(seq 1 15); do curl -fsS -m 2 http://127.0.0.1:9550/healthz >/dev/null 2>&1 && break; sleep 1; done
if curl -fsS -m 2 http://127.0.0.1:9550/healthz >/dev/null 2>&1; then
  echo "   sb-traffic $(/opt/sb-traffic/venv/bin/python /opt/sb-traffic/sb_traffic.py --version) работает и подключён к sing-box"
elif systemctl is-active --quiet sb-traffic; then
  echo "! sb-traffic запущен (127.0.0.1:9550), но к API sing-box $ADDR не подключился:"
  journalctl -u sb-traffic -n 8 --no-pager -o cat
else
  echo "!! sb-traffic не запустился:"; journalctl -u sb-traffic -n 20 --no-pager -o cat; exit 1
fi
