#!/usr/bin/env sh
# HTTPS when possible, else HTTP. Force a mode with --https or --http.
set -eu
if ! command -v uv >/dev/null 2>&1; then
  echo 'uv is required. Install it from https://docs.astral.sh/uv/getting-started/installation/' >&2
  exit 1
fi
cd "$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
uv sync --locked --extra web --quiet
exec uv run --no-sync hdmi-web --tls auto "$@"
