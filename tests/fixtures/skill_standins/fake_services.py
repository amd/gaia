# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fake web services behind the stand-in skills: an issue tracker and a calendar.

Standard library only, so the stand-ins run anywhere the tests do. Every request
needs ``Authorization: Bearer <token>``; every request is recorded in
``server.requests`` so a test can check what a skill actually sent.

Run one by hand::

    python fake_services.py tracker --token test-token
    # prints the base URL, then serves until stopped
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

Route = tuple[str, "re.Pattern[str]", Callable[..., tuple[int, Any]]]


class FakeService(ThreadingHTTPServer):
    """A loopback HTTP server holding one service's state."""

    daemon_threads = True

    def __init__(self, token: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.token = token
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.routes: list[Route] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def route(self, method: str, pattern: str, handler: Callable) -> None:
        self.routes.append((method, re.compile(f"^{pattern}$"), handler))


class _Handler(BaseHTTPRequestHandler):
    server: FakeService

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # keep test output clean

    def _serve(self, method: str) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        record = {
            "method": method,
            "path": parsed.path,
            "query": {k: v[0] for k, v in parse_qs(parsed.query).items()},
            "body": body,
            "headers": dict(self.headers.items()),
        }
        with self.server.lock:
            self.server.requests.append(record)
        if self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self._reply(401, {"error": "not signed in"})
            return
        for route_method, pattern, handler in self.server.routes:
            match = pattern.match(parsed.path)
            if route_method == method and match:
                with self.server.lock:
                    status, payload = handler(record, *match.groups())
                self._reply(status, payload)
                return
        self._reply(404, {"error": f"no route for {method} {parsed.path}"})

    def _reply(self, status: int, payload: Any) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self._serve("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._serve("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._serve("DELETE")


def tracker(token: str) -> FakeService:
    """An issue tracker holding three tickets."""
    service = FakeService(token)
    tickets = {
        "ACME-1": {"id": "ACME-1", "title": "Printer offline", "status": "open"},
        "ACME-2": {"id": "ACME-2", "title": "Update the wiki", "status": "open"},
        "ACME-3": {"id": "ACME-3", "title": "Old laptop", "status": "closed"},
    }
    comments: dict[str, list[str]] = {key: [] for key in tickets}

    def listing(request: dict) -> tuple[int, Any]:
        query = request["query"].get("query", "").lower()
        limit = int(request["query"].get("limit", "50"))
        found = [
            t
            for t in tickets.values()
            if query in t["title"].lower() or query == t["status"]
        ]
        return 200, found[:limit]

    def show(_: dict, key: str) -> tuple[int, Any]:
        if key not in tickets:
            return 404, {"error": f"no ticket {key}"}
        return 200, {**tickets[key], "comments": comments[key]}

    def comment(request: dict, key: str) -> tuple[int, Any]:
        if key not in tickets:
            return 404, {"error": f"no ticket {key}"}
        comments[key].append(request["body"]["body"])
        return 201, {"ticket": key, "comments": len(comments[key])}

    def close(request: dict, key: str) -> tuple[int, Any]:
        if key not in tickets:
            return 404, {"error": f"no ticket {key}"}
        tickets[key]["status"] = "closed"
        tickets[key]["reason"] = (request["body"] or {}).get("reason", "")
        return 200, tickets[key]

    def delete(_: dict, key: str) -> tuple[int, Any]:
        if tickets.pop(key, None) is None:
            return 404, {"error": f"no ticket {key}"}
        return 200, {"deleted": key}

    service.route("GET", "/tickets", listing)
    service.route("GET", r"/tickets/([A-Z]+-\d+)", show)
    service.route("POST", r"/tickets/([A-Z]+-\d+)/comments", comment)
    service.route("POST", r"/tickets/([A-Z]+-\d+)/close", close)
    service.route("DELETE", r"/tickets/([A-Z]+-\d+)", delete)
    return service


def calendar(token: str) -> FakeService:
    """A calendar holding two events."""
    service = FakeService(token)
    events = {
        "ev1": {"id": "ev1", "title": "Team sync", "at": "2026-12-16T10:00"},
        "ev2": {"id": "ev2", "title": "Planning", "at": "2026-12-18T14:00"},
    }
    counter = [len(events)]

    def listing(request: dict) -> tuple[int, Any]:
        start = request["query"].get("from", "")
        end = request["query"].get("to", "9999")
        return 200, [e for e in events.values() if start <= e["at"] <= end]

    def show(_: dict, key: str) -> tuple[int, Any]:
        if key not in events:
            return 404, {"error": f"no event {key}"}
        return 200, events[key]

    def create(request: dict) -> tuple[int, Any]:
        counter[0] += 1
        key = f"ev{counter[0]}"
        events[key] = {"id": key, **request["body"]}
        return 201, events[key]

    def cancel(_: dict, key: str) -> tuple[int, Any]:
        if events.pop(key, None) is None:
            return 404, {"error": f"no event {key}"}
        return 200, {"cancelled": key}

    service.route("GET", "/events", listing)
    service.route("GET", r"/events/(ev\d+)", show)
    service.route("POST", "/events", create)
    service.route("DELETE", r"/events/(ev\d+)", cancel)
    return service


SERVICES = {"tracker": tracker, "calendar": calendar}


def start(kind: str, token: str) -> FakeService:
    """Start a fake service on a free loopback port, serving on a daemon thread."""
    service = SERVICES[kind](token)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    return service


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=sorted(SERVICES))
    parser.add_argument("--token", required=True)
    args = parser.parse_args()
    service = SERVICES[args.kind](args.token)
    print(service.url, flush=True)
    service.serve_forever()


if __name__ == "__main__":
    main()
