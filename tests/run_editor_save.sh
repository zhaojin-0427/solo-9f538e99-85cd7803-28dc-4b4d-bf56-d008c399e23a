#!/usr/bin/env bash
# Focused editor test: save/receipt races, id adoption, dirty guard, retries.
# Starts the app on port 8000 in the background, then drives a real Chromium.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ -z "${LD_LIBRARY_PATH:-}" ] && [ -d /tmp/browserlibs ]; then
  export LD_LIBRARY_PATH=/tmp/browserlibs/usr/lib/x86_64-linux-gnu:/tmp/browserlibs/lib/x86_64-linux-gnu
fi

DATA_DIR="${DATA_DIR:-$(mktemp -d)}"
PORT="${PORT:-8000}"
export DATA_DIR PORT
export SECRET_KEY="${SECRET_KEY:-browser-test-secret}"

python3 -m gunicorn --bind "127.0.0.1:${PORT}" --workers 2 --threads 4 app:app \
  >/tmp/gsb-gunicorn-editor.log 2>&1 &
GUNICORN_PID=$!
trap 'kill "$GUNICORN_PID" 2>/dev/null || true' EXIT

for _ in $(seq 1 50); do
  if curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/healthz"; then break; fi
  sleep 0.2
done

export BASE_URL="http://127.0.0.1:${PORT}"
node tests/editor_save_check.mjs
