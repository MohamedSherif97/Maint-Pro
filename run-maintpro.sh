#!/usr/bin/env bash
# MaintPro — تشغيل على لينكس / ماك / Termux / Pydroid Terminal
#   bash run-maintpro.sh            (البورت 8080)
#   MAINTPRO_APP_PORT=8090 bash run-maintpro.sh
set -u
cd "$(dirname "$0")" || exit 1

PY=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done

if [ -z "$PY" ]; then
  echo "[خطأ] مفيش python3 في الجهاز."
  echo "  لينكس:  sudo apt install python3 python3-pip"
  echo "  ماك:    brew install python"
  echo "  أندرويد: pkg install python  (Termux) أو Pydroid 3"
  exit 1
fi

if ! "$PY" -c "import reportlab, PIL, arabic_reshaper, bidi" >/dev/null 2>&1; then
  echo "بننزّل المكتبات المطلوبة أول مرة..."
  "$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
  "$PY" -m pip install -r requirements.txt || {
    echo
    echo "[تنبيه] مكتبة من دول مش ركبت. البرنامج هيفتح، بس زراير الـPDF هتدي خطأ."
    echo "        جرّب: $PY -m pip install reportlab pillow arabic-reshaper python-bidi"
    echo
  }
fi

PORT="${MAINTPRO_APP_PORT:-8080}"
echo "MaintPro على http://localhost:${PORT}"
echo "للإيقاف: Ctrl+C"
echo

if [ -x "./cloudflared" ]; then
  echo "بلاقي cloudflared — بفتح رابط عام كمان في الخلفية..."
  ./cloudflared tunnel --url "http://localhost:${PORT}" &
  TUNNEL_PID=$!
  trap 'kill $TUNNEL_PID 2>/dev/null' EXIT INT TERM
fi

exec "$PY" api_server.py
