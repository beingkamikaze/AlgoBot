#!/usr/bin/env bash
# TradingBot as macOS background services (launchd): start at login, restart after a crash, logs in ~/Library/Logs/TradingBot/.
#   deploy/macos/install.sh install    write the services to ~/Library/LaunchAgents and start them
#   deploy/macos/install.sh start|stop|restart|status|logs
#   deploy/macos/install.sh uninstall  stop them and remove them
# Only one backend may run at a time (the paper loops and the Telegram bot): `stop` before using ./dev.sh.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
LOGS="$HOME/Library/Logs/TradingBot"
DOMAIN="gui/$(id -u)"
SERVICES=(backend web autopilot)

plist() { echo "$AGENTS/com.tradingbot.$1.plist"; }
loaded() { launchctl print "$DOMAIN/com.tradingbot.$1" >/dev/null 2>&1; }

start() {
  for s in "${SERVICES[@]}"; do
    for attempt in 1 2 3; do                       # launchd can still be unloading it: try again shortly
      loaded "$s" && break
      launchctl bootstrap "$DOMAIN" "$(plist "$s")" 2>/dev/null && break
      sleep 2
    done
    loaded "$s" || echo "could not start $s: see $LOGS/$s.log" >&2
  done
}

stop() {
  for s in "${SERVICES[@]}"; do
    loaded "$s" && launchctl bootout "$DOMAIN/com.tradingbot.$s" 2>/dev/null || true
    for _ in $(seq 1 20); do loaded "$s" || break; sleep 0.5; done   # wait until it is really gone
  done
}

case "${1:-status}" in
  install)
    for port in 8100 3100; do
      if lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1 && ! loaded backend && ! loaded web; then
        echo "port $port is already in use (./dev.sh or a preview?): stop that first" >&2
        exit 1
      fi
    done
    mkdir -p "$AGENTS" "$LOGS"
    chmod +x "$REPO/run.sh"
    stop
    for s in "${SERVICES[@]}"; do
      sed -e "s#__REPO__#$REPO#g" -e "s#__HOME__#$HOME#g" "$REPO/deploy/macos/com.tradingbot.$s.plist.template" > "$(plist "$s")"
    done
    start
    echo "installed: backend http://localhost:8100, web http://localhost:3100 (the first web start builds it: a minute or two), autopilot http://localhost:8200"
    ;;
  start) start ;;
  stop) stop; echo "stopped (they start again at the next login unless uninstalled)" ;;
  restart) stop; sleep 2; start ;;
  status)
    for s in "${SERVICES[@]}"; do
      if loaded "$s"; then
        echo "$s: $(launchctl print "$DOMAIN/com.tradingbot.$s" | awk -F'= ' '/^\tstate/ {print $2; exit}') (pid $(launchctl print "$DOMAIN/com.tradingbot.$s" | awk -F'= ' '/^\tpid/ {print $2; exit}'))"
      else
        echo "$s: not loaded"
      fi
    done
    ;;
  logs) tail -n 40 "$LOGS/backend.log" "$LOGS/web.log" ;;
  uninstall)
    stop
    for s in "${SERVICES[@]}"; do rm -f "$(plist "$s")"; done
    echo "removed; logs are kept in $LOGS"
    ;;
  *) echo "usage: $0 install|start|stop|restart|status|logs|uninstall" >&2; exit 2 ;;
esac
