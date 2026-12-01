#!/bin/bash
# Stop the stack started by scripts/dev_up.sh: UI, API and model server (only the processes
# that have a PID file in .run/), then Postgres with `docker compose down`.
# Run from the repo root in Git Bash:
#   bash scripts/dev_down.sh             stop everything
#   bash scripts/dev_down.sh --dry-run   print the plan, stop nothing
# Volumes are never removed: no -v, so the database data survives.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help)
      sed -n '2,7p' "$0"
      exit 0
      ;;
    *)
      echo "unknown option: $arg (allowed: --dry-run)"
      exit 2
      ;;
  esac
done

RUN_DIR="$ROOT/.run"
COMPOSE="docker compose -f infra/docker-compose.yml --env-file .env"

say() { echo "[dev_down] $*"; }
dry() { echo "[dry-run] $*"; }

# Kill a process and its children. On Windows (Git Bash) the child tree is killed by Windows PID.
tree_kill() {
  local pid="$1" wpid=""
  if [ -f "/proc/$pid/winpid" ]; then
    wpid="$(cat "/proc/$pid/winpid" 2>/dev/null || true)"
  fi
  if [ -n "$wpid" ]; then
    MSYS_NO_PATHCONV=1 taskkill /T /F /PID "$wpid" >/dev/null 2>&1 || true
  fi
  kill "$pid" 2>/dev/null || true
  sleep 1
  if kill -0 "$pid" 2>/dev/null; then
    kill -9 "$pid" 2>/dev/null || true
  fi
}

# stop_service NAME: stop the PID recorded by dev_up.sh, if any
stop_service() {
  local name="$1" file="$RUN_DIR/$1.pid" pid
  if [ ! -f "$file" ]; then
    say "$name: no PID file in .run/ (not started by dev_up.sh), leaving it alone"
    return 0
  fi
  pid="$(cat "$file")"
  if [ "$DRY_RUN" = 1 ]; then
    dry "stop $name (pid $pid) and its child processes, then remove .run/$name.pid"
    return 0
  fi
  if kill -0 "$pid" 2>/dev/null; then
    tree_kill "$pid"
    say "$name stopped (pid $pid)"
  else
    say "$name was already gone (pid $pid)"
  fi
  rm -f "$file"
}

if [ "$DRY_RUN" = 1 ]; then
  say "dry run: nothing will be stopped. Plan:"
fi

stop_service ui
stop_service api
stop_service llama

if [ "$DRY_RUN" = 1 ]; then
  dry "$COMPOSE down   (no -v: volumes and data are kept)"
  say "dry run finished, nothing stopped"
  exit 0
fi

say "stopping Postgres (volumes kept)"
if $COMPOSE down; then
  say "Postgres stopped"
else
  say "could not stop Postgres: is Docker running?"
  exit 1
fi
