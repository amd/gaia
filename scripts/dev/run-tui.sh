#!/usr/bin/env bash
# Run this checkout's terminal UI. PATH also exposes the gaia-agent compatibility shim.
# Set GAIA_GAIACPP_PATH to an absolute path to use a local native build.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export PYTHONPATH="$REPO/src:$REPO/hub/agents/gaia/python"
export PATH="$REPO/scripts/dev/bin:$PATH"

BIN="$REPO/tui/bin/gaia-cli"
if [ ! -x "$BIN" ]; then
  echo "Terminal UI not built. Run:" >&2
  echo "    cd tui && go build -o bin/gaia-cli ./cmd/gaia" >&2
  exit 1
fi

cd "$REPO"
exec "$BIN" "$@"
