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
echo "▶ Starting policy-area extractor service (Python, :8000)…"
"$VENV_PY" extractor_service/server.py &
EXTRACTOR_PID=$!

cleanup() {
  echo ""
  echo "▶ Shutting down…"
  kill "$EXTRACTOR_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# Give the extractor a moment to bind its port.
sleep 2

# ── Start the web server ──
echo "▶ Starting Whip web server (Node, :3000)…"
echo ""
node server.js
