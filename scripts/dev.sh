#!/usr/bin/env bash
# Start (or stop) the backend + frontend dev servers, with an upfront
# ANTHROPIC_API_KEY check -- the Settings Router calls Claude directly
# (`anthropic.Anthropic()`, env-based auth) and fails with an opaque
# "Could not resolve authentication method" error if the key never made it
# into the backend process's environment. Run from anywhere in the repo.
#
# Usage:
#   scripts/dev.sh          Start Redis (best-effort), backend, frontend
#   scripts/dev.sh --stop   Stop whatever this script started
#   scripts/dev.sh --status Show whether each service is currently up

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$REPO_ROOT/backend"
FRONTEND_DIR="$REPO_ROOT/frontend"
RUN_DIR="$REPO_ROOT/.dev"
LOG_DIR="$RUN_DIR/logs"
BACKEND_PID_FILE="$RUN_DIR/backend.pid"
FRONTEND_PID_FILE="$RUN_DIR/frontend.pid"
BACKEND_PORT=8000
FRONTEND_PORT=3000

mkdir -p "$LOG_DIR"

# ---- helpers ----------------------------------------------------------

pid_running() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

read_pid_file() {
  local file="$1"
  [[ -f "$file" ]] && cat "$file" || true
}

port_listening() {
  local port="$1"
  lsof -i ":$port" -sTCP:LISTEN -t >/dev/null 2>&1
}

wait_for_http() {
  local url="$1"
  local label="$2"
  local log_file="$3"
  local attempts=30
  for ((i = 1; i <= attempts; i++)); do
    if curl -sf -o /dev/null "$url"; then
      return 0
    fi
    sleep 1
  done
  echo "error: $label did not come up at $url after ${attempts}s -- last log lines:" >&2
  tail -n 40 "$log_file" >&2 || true
  return 1
}

# ---- API key check ------------------------------------------------------

check_api_key() {
  local env_file="$BACKEND_DIR/.env"
  local keys=(GEMINI_API_KEY GOOGLE_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY OPENROUTER_API_KEY)
  local found=()

  for key in "${keys[@]}"; do
    if [[ -n "${!key:-}" ]]; then
      found+=("$key (shell)")
    elif [[ -f "$env_file" ]] && grep -qE "^${key}=.+" "$env_file"; then
      found+=("$key (backend/.env)")
    fi
  done

  if (( ${#found[@]} > 0 )); then
    echo "AI provider key(s) found: ${found[*]}"
    return 0
  fi

  local provider="${LLM_PROVIDER:-}"
  if [[ -z "$provider" && -f "$env_file" ]]; then
    provider="$(grep -E '^LLM_PROVIDER=' "$env_file" | tail -n1 | cut -d= -f2- | tr -d '[:space:]' || true)"
  fi
  if [[ "$provider" == "ollama" || "$provider" == "openai_compatible" ]]; then
    echo "Using $provider provider (no API key required)."
    return 0
  fi

  cat >&2 <<EOF
warning: No AI provider API key found in the shell or backend/.env.

You can still open the app (or use a local Ollama model), but hosted providers
need an API key in backend/.env:

  cp backend/.env.example backend/.env
  echo 'GEMINI_API_KEY=...' >> backend/.env       # for Google Gemini
  echo 'ANTHROPIC_API_KEY=...' >> backend/.env    # for Anthropic Claude
  echo 'OPENAI_API_KEY=...' >> backend/.env       # for OpenAI
  echo 'OPENROUTER_API_KEY=...' >> backend/.env   # for OpenRouter
EOF
  return 0
}

# ---- start ---------------------------------------------------------------

start_redis() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "warning: docker not found, so Redis was not started and planning or starting a run will fail until Redis is reachable at REDIS_URL." >&2
    return 0
  fi
  echo "Starting Redis via docker compose..."
  if ! (cd "$REPO_ROOT" && docker compose up -d redis) >"$LOG_DIR/redis.log" 2>&1; then
    echo "warning: could not start Redis, so planning or starting a run will fail until it is up (see $LOG_DIR/redis.log)." >&2
  fi
}

start_backend() {
  local existing_pid
  existing_pid="$(read_pid_file "$BACKEND_PID_FILE")"
  if pid_running "$existing_pid" || port_listening "$BACKEND_PORT"; then
    echo "Backend already running on :$BACKEND_PORT -- skipping."
    return 0
  fi

  echo "Starting backend (FastAPI) on :$BACKEND_PORT..."
  (
    cd "$BACKEND_DIR"
    exec uv run --env-file .env uvicorn gateway.main:app --reload --timeout-graceful-shutdown 2 --port "$BACKEND_PORT"
  ) >"$LOG_DIR/backend.log" 2>&1 &
  echo $! >"$BACKEND_PID_FILE"

  wait_for_http "http://localhost:$BACKEND_PORT/health" "backend" "$LOG_DIR/backend.log"
  echo "Backend healthy: http://localhost:$BACKEND_PORT"
}

start_frontend() {
  local existing_pid
  existing_pid="$(read_pid_file "$FRONTEND_PID_FILE")"
  if pid_running "$existing_pid" || port_listening "$FRONTEND_PORT"; then
    echo "Frontend already running on :$FRONTEND_PORT -- skipping."
    return 0
  fi

  if [[ ! -d "$FRONTEND_DIR/node_modules" ]]; then
    echo "Installing frontend dependencies (npm install)..."
    (cd "$FRONTEND_DIR" && npm install) >"$LOG_DIR/frontend-install.log" 2>&1
  fi

  echo "Starting frontend (Next.js) on :$FRONTEND_PORT..."
  (
    cd "$FRONTEND_DIR"
    exec npm run dev
  ) >"$LOG_DIR/frontend.log" 2>&1 &
  echo $! >"$FRONTEND_PID_FILE"

  wait_for_http "http://localhost:$FRONTEND_PORT" "frontend" "$LOG_DIR/frontend.log"
  echo "Frontend up: http://localhost:$FRONTEND_PORT"
}

do_start() {
  check_api_key
  start_redis
  start_backend
  start_frontend
  cat <<EOF

Everything is up:
  Frontend  http://localhost:$FRONTEND_PORT
  Backend   http://localhost:$BACKEND_PORT  (http://localhost:$BACKEND_PORT/health)
  Logs      $LOG_DIR/
  Stop      scripts/dev.sh --stop
EOF
}

# ---- stop ------------------------------------------------------------

stop_one() {
  local label="$1"
  local pid_file="$2"
  local port="$3"
  local pid
  pid="$(read_pid_file "$pid_file")"

  if pid_running "$pid"; then
    echo "Stopping $label (pid $pid)..."
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 10); do
      pid_running "$pid" || break
      sleep 0.5
    done
    pid_running "$pid" && kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$pid_file"

  # Fall back to whatever's actually bound to the port (e.g. started outside
  # this script, or a --reload subprocess this script's pid doesn't cover).
  if port_listening "$port"; then
    local port_pid
    port_pid="$(lsof -i ":$port" -sTCP:LISTEN -t | head -n1)"
    echo "Port $port still in use by pid $port_pid -- stopping it too."
    kill "$port_pid" 2>/dev/null || true
  fi
}

do_stop() {
  stop_one "backend" "$BACKEND_PID_FILE" "$BACKEND_PORT"
  stop_one "frontend" "$FRONTEND_PID_FILE" "$FRONTEND_PORT"
  echo "Stopped. (Redis, if running, is left up -- 'docker compose down' to stop it.)"
}

# ---- status ------------------------------------------------------------

do_status() {
  if port_listening "$BACKEND_PORT"; then
    echo "backend:  up   http://localhost:$BACKEND_PORT"
  else
    echo "backend:  down"
  fi
  if port_listening "$FRONTEND_PORT"; then
    echo "frontend: up   http://localhost:$FRONTEND_PORT"
  else
    echo "frontend: down"
  fi
}

# ---- entrypoint --------------------------------------------------------

case "${1:-}" in
  --stop) do_stop ;;
  --status) do_status ;;
  "") do_start ;;
  *)
    echo "usage: $0 [--stop|--status]" >&2
    exit 1
    ;;
esac
