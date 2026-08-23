#!/bin/bash
set -e

ROOT="$(cd "$(dirname "$0")" && pwd)"

# Backend on port 543
cd "$ROOT/flightclaw"
python3 api.py &
BACKEND_PID=$!

# Frontend on port 666
python3 -m http.server 666 --directory "$ROOT/flightclaw/ui" &
FRONTEND_PID=$!

echo "Backend:  http://localhost:543"
echo "Frontend: http://localhost:666"
echo ""
echo "Press Ctrl+C to stop both."

trap "kill $BACKEND_PID $FRONTEND_PID 2>/dev/null" EXIT INT TERM
wait
