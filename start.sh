#!/bin/bash
# FlightClaw dev launcher.
#
# The API serves the UI itself (StaticFiles at /ui plus / → index.html), so the
# separate static server this script used to start on :666 was only ever a
# second way to reach the same files — one that could not call the API without
# CORS. It is gone; open the backend port.
set -e

ROOT="$(cd "$(dirname "$0")" && pwd)"
PORT="${FLIGHTCLAW_PORT:-543}"

# Loopback by default. None of the endpoints authenticate — anything that can
# reach this port can read every tracked route and queue scans — so binding
# 0.0.0.0 published the whole API to every network this machine joined.
# For access from elsewhere, put it behind Tailscale / Cloudflare Access / a
# VPN rather than opening the port.
BIND="${FLIGHTCLAW_BIND:-127.0.0.1}"

if [ -x "$ROOT/.venv/bin/python3" ]; then
  PYTHON="$ROOT/.venv/bin/python3"
else
  PYTHON="python3"
fi

if [ "$BIND" != "127.0.0.1" ] && [ "$BIND" != "localhost" ]; then
  echo "⚠️  FLIGHTCLAW_BIND=$BIND —— API 沒有任何驗證，公開這個埠等於公開全部資料。"
  echo "   建議改用 Tailscale / Cloudflare Access / VPN 從外部存取。"
fi

echo "FlightClaw: http://${BIND}:${PORT}"
cd "$ROOT/flightclaw"
exec env FLIGHTCLAW_BIND="$BIND" FLIGHTCLAW_PORT="$PORT" "$PYTHON" api.py
