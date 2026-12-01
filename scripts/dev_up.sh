#!/bin/bash
# Start the whole local stack in order: Postgres, model server, API, UI.
# Run from the repo root in Git Bash:
#   bash scripts/dev_up.sh                  everything
#   bash scripts/dev_up.sh --no-ui          no Streamlit (API only)
#   bash scripts/dev_up.sh --dry-run        print the plan, start nothing
#   MODEL=models/other.gguf bash scripts/dev_up.sh   another model file
# A step is skipped when its service already answers. Processes this script starts get a PID file
# and a log in .run/ (gitignored). Stop them with bash scripts/dev_down.sh.
# Everything binds to 127.0.0.1 (ports 5432, 8080, 8000, 8501).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DRY_RUN=0
NO_UI=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --no-ui) NO_UI=1 ;;
    -h | --help)
      sed -n '2,10p' "$0"
      exit 0
      ;;
    *)
      echo "unknown option: $arg (allowed: --dry-run, --no-ui)"
      exit 2
      ;;
  esac
done

RUN_DIR="$ROOT/.run"
PG_CONTAINER="t2sql-postgres"
COMPOSE="docker compose -f infra/docker-compose.yml --env-file .env"
LLAMA_URL="http://127.0.0.1:8080/health"
API_URL="http://127.0.0.1:8000/health"
UI_URL="http://127.0.0.1:8501/_stcore/health"
export MODEL="${MODEL:-models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf}"
PY=".venv/Scripts/python.exe"

say() { echo "[dev_up] $*"; }
dry() { echo "[dry-run] $*"; }

http_ok() { curl -fsS --max-time 2 "$1" >/dev/null 2>&1; }

pg_health() { docker inspect -f '{{.State.Health.Status}}' "$PG_CONTAINER" 2>/dev/null || echo missing; }

# wait_http URL SECONDS NAME [PID]: poll until URL answers. Stops early if PID died.
wait_http() {
  local url="$1" limit="$2" name="$3" pid="${4:-}" i
  for ((i = 0; i < limit; i++)); do
    if http_ok "$url"; then
      say "$name is up ($url)"
      return 0
    fi
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
      say "$name exited before it answered. Last lines of .run/$name.log:"
      tail -n 20 "$RUN_DIR/$name.log" 2>/dev/null || true
      return 1
    fi
    sleep 1
  done
  say "$name did not answer within ${limit}s ($url). Last lines of .run/$name.log:"
  tail -n 20 "$RUN_DIR/$name.log" 2>/dev/null || true
  return 1
}

# start_bg NAME COMMAND...: run in the background, log to .run/NAME.log, PID to .run/NAME.pid
start_bg() {
  local name="$1"
  shift
  mkdir -p "$RUN_DIR"
  nohup "$@" >"$RUN_DIR/$name.log" 2>&1 &
  echo "$!" >"$RUN_DIR/$name.pid"
  say "$name started in background (pid $!, log .run/$name.log)"
}

step_postgres() {
  say "step 1/4: Postgres (container $PG_CONTAINER)"
  if [ "$DRY_RUN" = 1 ]; then
    dry "if the container is healthy: skip. Otherwise:"
    dry "  $COMPOSE up -d"
    dry "  wait until docker health = healthy (max 120 s)"
    return 0
  fi
  if [ "$(pg_health)" = "healthy" ]; then
    say "already healthy, skipping"
    return 0
  fi
  [ -f .env ] || { say "missing .env: copy .env.example and fill it in"; exit 1; }
  $COMPOSE up -d
  local i
  for ((i = 0; i < 120; i++)); do
    if [ "$(pg_health)" = "healthy" ]; then
      say "Postgres is healthy"
      return 0
    fi
    sleep 1
  done
  say "Postgres not healthy after 120 s: docker logs $PG_CONTAINER"
  exit 1
}

step_llama() {
  say "step 2/4: model server (llama-server), MODEL=$MODEL"
  if [ "$DRY_RUN" = 1 ]; then
    dry "if $LLAMA_URL answers: skip. Otherwise:"
    dry "  MODEL=$MODEL bash scripts/start_llama.sh   (background, log .run/llama.log)"
    dry "  wait for $LLAMA_URL (max 240 s)"
    return 0
  fi
  if http_ok "$LLAMA_URL"; then
    say "already answering, skipping"
    return 0
  fi
  start_bg llama bash scripts/start_llama.sh
  wait_http "$LLAMA_URL" 240 llama "$(cat "$RUN_DIR/llama.pid")"
}

step_api() {
  say "step 3/4: API (FastAPI on 127.0.0.1:8000)"
  local cmd=("$PY" -m uvicorn api.main:app --host 127.0.0.1 --port 8000)
  if [ "$DRY_RUN" = 1 ]; then
    dry "if $API_URL answers: skip. Otherwise:"
    dry "  ${cmd[*]}   (background, log .run/api.log)"
    dry "  wait for $API_URL (max 60 s)"
    return 0
  fi
  if http_ok "$API_URL"; then
    say "already answering, skipping"
    return 0
  fi
  [ -x "$PY" ] || { say "missing $PY: create the venv first (see docs/setup.md)"; exit 1; }
  start_bg api "${cmd[@]}"
  wait_http "$API_URL" 60 api "$(cat "$RUN_DIR/api.pid")"
}

step_ui() {
  say "step 4/4: UI (Streamlit on 127.0.0.1:8501)"
  local cmd=("$PY" -m streamlit run app/streamlit_app.py --server.address 127.0.0.1
    --server.port 8501 --server.headless true)
  if [ "$DRY_RUN" = 1 ]; then
    dry "if $UI_URL answers: skip. Otherwise:"
    dry "  ${cmd[*]}   (background, log .run/ui.log)"
    dry "  wait for $UI_URL (max 60 s)"
    return 0
  fi
  if http_ok "$UI_URL"; then
    say "already answering, skipping"
    return 0
  fi
  [ -x "$PY" ] || { say "missing $PY: create the venv first (see docs/setup.md)"; exit 1; }
  start_bg ui "${cmd[@]}"
  wait_http "$UI_URL" 60 ui "$(cat "$RUN_DIR/ui.pid")"
}

if [ "$DRY_RUN" = 1 ]; then
  say "dry run: nothing will be started. Plan:"
  [ -f .env ] || dry "note: .env is missing (the real run would stop at step 1)"
fi

step_postgres
step_llama
step_api
if [ "$NO_UI" = 1 ]; then
  say "step 4/4: UI skipped (--no-ui)"
else
  step_ui
fi

if [ "$DRY_RUN" = 1 ]; then
  say "dry run finished, nothing started"
else
  if [ "$NO_UI" = 1 ]; then
    say "stack is up: API http://127.0.0.1:8000/docs  (stop: bash scripts/dev_down.sh)"
  else
    say "stack is up: API http://127.0.0.1:8000/docs  UI http://127.0.0.1:8501  (stop: bash scripts/dev_down.sh)"
  fi
fi
