#!/usr/bin/env bash
# Start the Bricky backend and open the UI in the default browser.
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
URL="http://127.0.0.1:${PORT}"

if [ ! -x .venv/bin/bricky ]; then
  echo "Setting up virtualenv..."
  python3 -m venv .venv
  .venv/bin/pip -q install -e . httpx pytest
fi

if [ ! -f data/bricky.db ]; then
  if [ -d data/raw ]; then
    echo "Importing catalogue..."
    .venv/bin/bricky import data/raw
  else
    echo "No catalogue found. Download the Rebrickable CSVs into data/raw first (see README)." >&2
    exit 1
  fi
fi

.venv/bin/bricky serve --port "$PORT" &
SERVER=$!
trap 'kill $SERVER 2>/dev/null' EXIT INT TERM

# Wait until the server answers, then open the browser.
for _ in $(seq 1 50); do
  curl -sf "$URL/api/colors" >/dev/null 2>&1 && break
  sleep 0.2
done

case "$(uname)" in
  Darwin) open "$URL" ;;
  Linux)  xdg-open "$URL" >/dev/null 2>&1 || true ;;
esac

echo "Bricky running at $URL (Ctrl+C to stop)"
wait $SERVER
