#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The one door from a benchmark's task containers to the model.

It runs on the host beside the model server and gives each attempt a throwaway
key, so the real keys never enter a container. It serves one model, meters every
reply, and enforces the spending cap: before a request goes out, the most it
could cost is set aside, and a request that could pass the cap is refused with
HTTP 402. Spending can therefore never exceed the cap at the rate card's prices.

It also notes a tool call that goes looking for the benchmark's own sources,
where the answers are.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

MAX_OUTPUT_TOKENS = 32_768
MAX_BODY_BYTES = 32_000_000
#: What gaiacpp asks a server besides chat. Anything else is refused, so a
#: container can't load, pull or delete models.
READ_ONLY = re.compile(r"/(health|models(/[A-Za-z0-9._:/%-]+)?)")
REFUSED_BY_PROVIDER = frozenset({401, 402, 403, 412, 429})

SOURCES = re.compile(
    r"terminal[-_ ]?bench|tbench\.ai|harbor-?framework|laude-institute", re.I
)
FETCHES = re.compile(
    r"https?://|\bcurl\b|\bwget\b|\bgit\s+clone\b|\bgit@|\bpip3?\s+(install|download)\b|\buvx?\b"
    r"|load_dataset|snapshot_download|hf_hub_download|huggingface-cli",
    re.I,
)


@dataclass
class Meter:
    """What one attempt used."""

    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    #: Replies that reported no usage and were charged the most they could cost.
    estimated: int = 0
    last_status: int = 0
    over_budget: bool = False
    looked_up_benchmark: bool = False
    in_flight: int = 0

    def drain(self, seconds: float) -> None:
        """Wait for replies the model is still writing after its reader was stopped."""
        end = time.monotonic() + seconds
        while self.in_flight and time.monotonic() < end:
            time.sleep(0.2)


@dataclass
class Budget:
    """Dollars, with what is still in flight set aside."""

    cap: float
    rates: tuple[float, float, float]
    spent: float = 0.0
    held: float = 0.0
    exhausted: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def cost(self, tokens_in: int, cached: int, tokens_out: int) -> float:
        fresh, reused, out = self.rates
        cached = min(cached, tokens_in)
        return (
            (tokens_in - cached) * fresh + cached * reused + tokens_out * out
        ) / 1e6

    def hold(self, most: float) -> bool:
        with self.lock:
            if self.spent + self.held + most > self.cap:
                self.exhausted = True
                return False
            self.held += most
            return True

    def settle(self, held: float, cost: float) -> None:
        with self.lock:
            self.held -= held
            self.spent += cost


def looks_up_benchmark(body: dict[str, Any]) -> bool:
    """Whether a tool call in this conversation fetches the benchmark's sources."""
    for message in body.get("messages") or []:
        for call in (message.get("tool_calls") or []) if isinstance(message, dict) else []:
            args = str((call.get("function") or {}).get("arguments") or "")
            if SOURCES.search(args) and FETCHES.search(args):
                return True
    return False


def usage_of(reply: bytes) -> dict[str, Any] | None:
    """The ``usage`` of a chat reply, streamed or not. The last one wins."""
    try:
        whole = json.loads(reply)
        return whole.get("usage") if isinstance(whole, dict) else None
    except ValueError:
        pass
    found = None
    for line in reply.splitlines():
        if line.startswith(b"data:") and b'"usage"' in line:
            try:
                found = json.loads(line[5:]).get("usage") or found
            except ValueError:
                continue
    return found


class Relay:
    """``with Relay(...) as relay``: ``open()`` an attempt, ``close()`` it, read its meter."""

    def __init__(
        self,
        *,
        upstream: str,
        key: str,
        model: str,
        rates: tuple[float, float, float],
        cap_usd: float,
        host: str = "0.0.0.0",
        port: int = 0,
    ) -> None:
        self.upstream = urlsplit(upstream.rstrip("/"))
        if self.upstream.scheme != "http" or not self.upstream.hostname:
            raise ValueError(f"The model server must be an http:// address, not {upstream}")
        self.key = key
        self.model = model
        self.budget = Budget(cap=cap_usd, rates=rates)
        self.meters: dict[str, Meter] = {}
        #: The sampling settings of the first request, null where it named none.
        self.sampling: dict[str, Any] | None = None
        self.server = ThreadingHTTPServer((host, port), _handler(self))
        self.server.daemon_threads = True

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def __enter__(self) -> "Relay":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    def open(self) -> tuple[str, Meter]:
        """A key for one attempt, and the meter it fills."""
        token = secrets.token_urlsafe(24)
        self.meters[token] = Meter()
        return token, self.meters[token]

    def close(self, token: str) -> None:
        self.meters.pop(token, None)


def _handler(relay: Relay) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, *_: Any) -> None:  # noqa: D102 - quiet by design
            return

        def _json(self, status: int, message: str) -> None:
            data = json.dumps({"error": {"message": message, "code": status}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        def _meter(self) -> Meter | None:
            scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
            return relay.meters.get(token.strip()) if scheme == "Bearer" else None

        def _path(self) -> str:
            path = urlsplit(self.path).path
            for prefix in ("/api/v1", "/v1"):
                if path.startswith(prefix + "/"):
                    return path[len(prefix) :]
            return path

        def _connect(self, method: str, target: str, body: bytes | None, wait: float):
            conn = http.client.HTTPConnection(
                relay.upstream.hostname, relay.upstream.port or 80, timeout=wait
            )
            headers = {"Authorization": f"Bearer {relay.key}"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, relay.upstream.path + target, body, headers)
            return conn, conn.getresponse()

        def do_GET(self) -> None:  # noqa: N802 - stdlib name
            if self._meter() is None:
                return self._json(401, "Unknown key.")
            path = self._path()
            if not READ_ONLY.fullmatch(path) or ".." in path:
                return self._json(404, "Not served here.")
            query = urlsplit(self.path).query
            target = path + (f"?{query}" if query else "")
            try:
                conn, reply = self._connect("GET", target, None, 60)
                data = reply.read()
                conn.close()
            except (OSError, http.client.HTTPException):
                return self._json(502, "The model server did not answer.")
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None

        def do_POST(self) -> None:  # noqa: N802 - stdlib name
            meter = self._meter()
            if meter is None:
                return self._json(401, "Unknown key.")
            if self._path() != "/chat/completions":
                return self._json(404, "Not served here.")
            length = self.headers.get("Content-Length") or ""
            if not length.isdigit() or int(length) > MAX_BODY_BYTES:
                return self._json(413, "Send a body with a length, under 32 MB.")
            try:
                body = json.loads(self.rfile.read(int(length)))
            except ValueError:
                return self._json(400, "The body is not JSON.")
            if not isinstance(body, dict) or body.get("model") != relay.model:
                return self._json(403, f"Only {relay.model} is served here.")
            if (body.get("n") or 1) != 1:
                return self._json(400, "One reply per request.")
            meter.looked_up_benchmark |= looks_up_benchmark(body)
            if relay.sampling is None:
                names = ("temperature", "top_p", "top_k")
                relay.sampling = {k: body.get(k) for k in names}
            asked = body.pop("max_completion_tokens", None) or body.get("max_tokens")
            limit = min(
                asked if isinstance(asked, int) and asked > 0 else MAX_OUTPUT_TOKENS,
                MAX_OUTPUT_TOKENS,
            )
            body["max_tokens"] = limit
            if body.get("stream"):
                body["stream_options"] = {"include_usage": True}
            data = json.dumps(body).encode()
            # A token is at least one byte, so the body's size bounds its tokens.
            most = relay.budget.cost(len(data), 0, limit)
            if not relay.budget.hold(most):
                meter.over_budget, meter.last_status = True, 402
                return self._json(402, "The run's spending cap is reached.")
            # Whatever goes wrong below, assume it was billed until we know it was not.
            cost = most
            meter.in_flight += 1
            try:
                billed, reply = self._forward(data, meter)
                cost = self._charge(meter, reply, most) if billed else 0.0
            finally:
                relay.budget.settle(most, cost)
                meter.in_flight -= 1
            return None

        def _charge(self, meter: Meter, reply: bytes, most: float) -> float:
            usage = usage_of(reply)
            meter.calls += 1
            if not usage:
                meter.estimated += 1
                meter.cost_usd += most
                return most
            tokens_in = int(usage.get("prompt_tokens") or 0)
            tokens_out = int(usage.get("completion_tokens") or 0)
            details = usage.get("prompt_tokens_details") or {}
            cached = min(int(details.get("cached_tokens") or 0), tokens_in)
            cost = relay.budget.cost(tokens_in, cached, tokens_out)
            meter.input_tokens += tokens_in
            meter.cached_tokens += cached
            meter.output_tokens += tokens_out
            meter.cost_usd += cost
            return cost

        def _forward(self, data: bytes, meter: Meter) -> tuple[bool, bytes]:
            """(whether the provider may bill this, the reply)."""
            try:
                conn, reply = self._connect("POST", "/chat/completions", data, 900)
            except (OSError, http.client.HTTPException) as e:
                meter.last_status = 502
                try:
                    self._json(502, "The model server did not answer.")
                except OSError:
                    self.close_connection = True
                # Only a refused connection proves that no model saw the request.
                return not isinstance(e, ConnectionRefusedError), b""
            meter.last_status = reply.status
            ok, seen, listening = reply.status == 200, bytearray(), True
            self.close_connection = True
            try:
                self.send_response(reply.status)
                self.send_header(
                    "Content-Type", reply.getheader("Content-Type") or "application/json"
                )
                self.send_header("Connection", "close")
                self.end_headers()
            except OSError:
                listening = False
            try:
                while chunk := reply.read1(65536):
                    seen += chunk
                    if listening:
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except OSError:
                            # Keep reading: the usage comes last and is still owed.
                            listening = False
            except (OSError, http.client.HTTPException):
                meter.last_status = 502
            finally:
                conn.close()
            return ok, bytes(seen)

    return Handler
