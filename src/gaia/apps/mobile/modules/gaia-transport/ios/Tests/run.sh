#!/usr/bin/env bash
# Builds PinnedSocket's checks (main.swift) on macOS and runs them against a local TLS WebSocket server.
# PYTHON must have the `websockets` package (GAIA's [ui] extra).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python="${PYTHON:-python3}"
out="$(mktemp -d "${TMPDIR:-/tmp}/gaia-transport-swift.XXXXXX")"
server_pid=""
cleanup() {
  if [ -n "$server_pid" ]; then kill "$server_pid" 2>/dev/null || true; fi
  rm -rf "$out"
}
trap cleanup EXIT
/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=gaia-test" \
  -keyout "$out/key.pem" -out "$out/cert.pem" 2>/dev/null
xcrun swiftc -O -o "$out/check" "$here/../Pin.swift" "$here/../PinnedSocket.swift" "$here/main.swift"
"$python" "$here/socket_server.py" "$out/cert.pem" "$out/key.pem" > "$out/server.out" &
server_pid=$!
for _ in $(seq 1 100); do
  [ -s "$out/server.out" ] && break
  sleep 0.1
done
read -r port pin < <("$python" -c 'import json,sys; d=json.load(sys.stdin); print(d["port"], d["pin"])' < "$out/server.out")
"$out/check" "$port" "$pin"
