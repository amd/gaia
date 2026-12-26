# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A proxy that refuses everything and remembers what it was asked."""

import socketserver
import threading


class FakeProxy:
    """``with FakeProxy() as proxy:``; ``proxy.asked`` is each request's first line."""

    def __init__(self):
        asked = self.asked = []

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                asked.append(self.rfile.readline(300).decode("latin-1").strip())
                self.wfile.write(
                    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n"
                    b"Connection: close\r\n\r\n"
                )

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True

    @property
    def env(self) -> dict:
        """Proxy settings naming this proxy, in every spelling programs read."""
        url = "http://127.0.0.1:%d" % self._server.server_address[1]
        names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
        return {n: url for name in names for n in (name, name.lower())}

    def __enter__(self) -> "FakeProxy":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()
