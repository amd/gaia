# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A TLS WebSocket server for Tests/main.swift: prints {"port", "pin"} once listening, then serves until killed."""

import asyncio
import hashlib
import json
import ssl
import sys

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosedError


async def process_request(connection, request):
    if request.path.startswith("/refuse"):
        return connection.respond(403, "refused\n")
    return None


async def handler(ws):
    request = ws.request
    if request.path.startswith("/revoke"):
        await ws.close(1008, "device revoked")
        return
    if request.path.startswith("/big"):
        await ws.send(bytes((1 << 20) + 1))
    if request.path.startswith("/echo"):
        seen = {
            name.lower(): request.headers.get(name)
            for name in ("Authorization", "Origin", "Cookie")
        }
        seen["path"] = request.path
        await ws.send(json.dumps(seen))
        await ws.send(bytes([1, 2, 3, 4]))
    try:
        async for message in ws:
            if request.path.startswith("/echo"):
                await ws.send(message)
    except ConnectionClosedError:
        # The phone ends some sockets on purpose (1009, cancel); main.swift checks how.
        return


async def main(cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with open(cert, encoding="ascii") as f:
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
    async with serve(
        handler, "127.0.0.1", 0, ssl=context, process_request=process_request
    ) as server:
        port = server.sockets[0].getsockname()[1]
        print(json.dumps({"port": port, "pin": pin}), flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
