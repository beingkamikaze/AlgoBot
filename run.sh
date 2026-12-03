#!/usr/bin/env bash
# Runs TradingBot for real use (not development): ./run.sh backend | web | autopilot
#   backend: http://localhost:8100, NO auto-reload (a code edit no longer restarts the paper loops, Telegram or the gold stream)
#   web:     http://localhost:3100, a production build of web/, rebuilt only when web/ changed since the last build
#   autopilot: http://localhost:8200, the gold paper autopilot (its own process: no model calls, no paper loop)
# Both run under `caffeinate -is`, which keeps the Mac from sleeping while they run (on battery with the lid closed it still
# sleeps: keep it plugged in). The launchd services in deploy/macos/ start these at login and restart them after a crash.
# For development with auto-reload use ./dev.sh instead, after stopping the services (deploy/macos/install.sh stop).
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

case "${1:-}" in
  backend)
    exec caffeinate -is backend/.venv/bin/uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8100
    ;;
  autopilot)
    exec caffeinate -is backend/.venv/bin/uvicorn --app-dir backend app.autopilot.main:app --host 127.0.0.1 --port 8200
    ;;
  web)
    cd web
    if [ ! -f .next/BUILD_ID ] || [ -n "$(find src public package.json package-lock.json next.config.* .env.local -newer .next/BUILD_ID 2>/dev/null | head -1)" ]; then
      echo "$(date '+%F %T') building the web app (code changed since the last build)"
      npm run build
      # next.config.ts builds a standalone server (also used by infra/web.Dockerfile): it needs the static files next to it
      rm -rf .next/standalone/.next/static .next/standalone/public
      mkdir -p .next/standalone/.next
      cp -R .next/static .next/standalone/.next/static
      [ -d public ] && cp -R public .next/standalone/public
    fi
    PORT=3100 HOSTNAME=127.0.0.1 exec caffeinate -is node .next/standalone/server.js
    ;;
  *)
    echo "usage: $0 backend|web|autopilot" >&2
    exit 2
    ;;
esac
