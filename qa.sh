#!/usr/bin/env bash
# QA instance: real DI.FM data, poller + web, detached from any shell.
#
#   ./qa.sh start|stop|status|logs
#
# Writes to data/tracker.db — the real log, not the demo fixture.
set -uo pipefail
cd "$(dirname "$0")"

# DIFM_AUTH lives here, untracked. See README.
[ -f .env ] && set -a && . ./.env && set +a

PY=.venv/bin/python
export DIFM_DB=data/tracker.db
export DIFM_INTERVAL=60
export DIFM_LOG_FORMAT=json
PORT=${PORT:-8080}
RUN=.qa
mkdir -p "$RUN" data

start() {
  if [ -f "$RUN/poller.pid" ] && kill -0 "$(cat "$RUN/poller.pid")" 2>/dev/null; then
    echo "already running; use ./qa.sh status"; exit 0
  fi
  setsid nohup $PY -m tracker.poller  >"$RUN/poller.log" 2>&1 < /dev/null &
  echo $! > "$RUN/poller.pid"
  setsid nohup $PY -m uvicorn tracker.app:app --host 0.0.0.0 --port "$PORT" \
      >"$RUN/web.log" 2>&1 < /dev/null &
  echo $! > "$RUN/web.pid"
  setsid nohup $PY -m tracker.resolve --loop --quiet \
      >"$RUN/resolve.log" 2>&1 < /dev/null &
  echo $! > "$RUN/resolve.pid"

  for _ in $(seq 1 40); do
    curl -fsS -o /dev/null "http://localhost:$PORT/api/stats" 2>/dev/null && break
    sleep 0.5
  done
  echo "QA up on http://localhost:$PORT"
  status
}

stop() {
  for p in poller web resolve; do
    if [ -f "$RUN/$p.pid" ]; then
      kill "$(cat "$RUN/$p.pid")" 2>/dev/null && echo "stopped $p"
      rm -f "$RUN/$p.pid"
    fi
  done
}

status() {
  for p in poller web resolve; do
    if [ -f "$RUN/$p.pid" ] && kill -0 "$(cat "$RUN/$p.pid")" 2>/dev/null; then
      echo "  $p: running (pid $(cat "$RUN/$p.pid"))"
    else
      echo "  $p: down"
    fi
  done
  echo -n "  health: "; curl -fsS "http://localhost:$PORT/healthz" 2>/dev/null || echo "unreachable"
  echo
  echo -n "  data:   "; sqlite3 data/tracker.db \
    "SELECT COUNT(*)||' tracks, '||(SELECT COUNT(*) FROM matches)||' resolved, '||
     ((SELECT COUNT(*) FROM tracks WHERE hidden=0)-(SELECT COUNT(*) FROM matches))
     ||' outstanding' FROM tracks;" 2>/dev/null
}

logs() { tail -n 40 -f "$RUN/poller.log" "$RUN/web.log" "$RUN/resolve.log"; }

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  restart) stop; sleep 1; start ;;
  status) status ;;
  logs) logs ;;
  *) echo "usage: ./qa.sh start|stop|restart|status|logs"; exit 1 ;;
esac
