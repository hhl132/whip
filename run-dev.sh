#!/usr/bin/env bash
# Run Whip in development. Self-contained: on first run this creates a local
# Python virtualenv and installs both Node and Python dependencies, then starts
# the policy-area extractor service (:8000) and the Node web server (:3000).
# Ctrl-C stops both.
#
# Prerequisites: node + npm, and python3. Plus a .env file (see .env.example).
set -euo pipefail

cd "$(dirname "$0")"

VENV=".venv"
VENV_PY="$VENV/bin/python"
EXTRACTOR_PORT="${EXTRACTOR_PORT:-8000}"
HEALTH_TIMEOUT=60   # seconds to wait for the extractor to become healthy

# ── .env check ──
if [[ ! -f .env ]]; then
  echo "✗ No .env file found. Copy .env.example to .env and add your API keys:"
  echo "    cp .env.example .env"
  exit 1
fi

# ── Node deps ──
if [[ ! -d node_modules ]]; then
  echo "▶ Installing Node dependencies (npm install)…"
  npm install
fi

# ── Python venv + deps ──
if [[ ! -x "$VENV_PY" ]]; then
  echo "▶ Creating Python virtualenv at $VENV…"
  python3 -m venv "$VENV"
fi
echo "▶ Ensuring Python dependencies are installed…"
"$VENV_PY" -m pip install --quiet --upgrade pip
"$VENV_PY" -m pip install --quiet -r extractor_service/requirements.txt

# ── Start the extractor service ──
echo "▶ Starting Python extractor service (:${EXTRACTOR_PORT})…"
"$VENV_PY" extractor_service/server.py &
EXTRACTOR_PID=$!

cleanup() {
  echo ""
  echo "▶ Shutting down…"
  kill "$EXTRACTOR_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# ── Wait for extractor to be healthy ──
printf "▶ Waiting for extractor to be ready"
elapsed=0
until curl -sf "http://localhost:${EXTRACTOR_PORT}/health" >/dev/null 2>&1; do
  if (( elapsed >= HEALTH_TIMEOUT )); then
    echo ""
    echo "✗ Extractor did not become healthy within ${HEALTH_TIMEOUT}s. Check logs above."
    exit 1
  fi
  # Also bail early if the background process already died
  if ! kill -0 "$EXTRACTOR_PID" 2>/dev/null; then
    echo ""
    echo "✗ Extractor process exited unexpectedly. Check logs above."
    exit 1
  fi
  printf "."
  sleep 1
  (( elapsed++ )) || true
done
echo ""
echo "✔ Extractor ready."

# ── Start the web server ──
echo "▶ Starting Node web server (:3000)…"
echo ""
echo "  App ready at http://localhost:3000"
echo ""
node server.js
