# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A scenario-scoped fault endpoint for flagship eval scenarios.

The proxy sits where ``LEMONADE_BASE_URL`` points while a scenario runs. It
forwards every request to the real Lemonade upstream until the eval runner
arms it, then answers chat completion requests with a scripted HTTP status
(401, 403 or 404) or a bounded stall (first streaming chunk, then silence,
then a dropped connection). The lane harness starts one proxy per category
run and points the backend at it; the runner arms and disarms it per
scenario over the loopback control endpoints below.

This is deliberately not a shared scripted-completion fault server: it
forwards to a real model server instead, so the healthy part of the turn is
a real model answering, and only the faulted request is synthetic.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import urlparse

#: Environment variable naming the running proxy for the eval runner.
PROVIDER_FAULT_URL_ENV = "GAIA_PROVIDER_FAULT_URL"

#: Loopback control paths. Agent traffic never uses this prefix.
CONTROL_PREFIX = "/__provider_fault__"

FAULT_STATUSES = (401, 403, 404)

#: Accepted stall length range in seconds. The floor sits above the 120 s
#: default stream idle limit (GAIA_LLM_STREAM_IDLE_TIMEOUT) so the client
#: watchdog, not the proxy, ends the stall.
MIN_STALL_SECONDS = 130
MAX_STALL_SECONDS = 600
DEFAULT_STALL_SECONDS = 150

#: Stall faults issued per arm before the proxy forwards again, so work
#: after the faulted turn cannot stall forever.
MAX_STALL_FAULTS = 4

_ALLOWED_KEYS = {"status", "stall", "after_requests", "after_save", "stall_seconds"}

_STATUS_FAULTS = {
    401: ("Unauthorized: the API key was rejected", 401),
    403: ("Forbidden: access denied", 403),
    404: ("model not found", "model_not_found"),
}


def validate_provider_fault(
    value, *, enforce_stall_bounds: bool = True
) -> Optional[str]:
    """Why a scenario ``setup.provider_fault`` value is malformed, or None.

    *enforce_stall_bounds* is False only for programmatic arming in tests,
    where a stall of a fraction of a second proves the drop without making
    the test wait out the real 120 s stream idle limit. Scenario YAML and
    the control endpoint always enforce the bounds.
    """
    if value is None:
        return None
    prefix = "setup.provider_fault"
    if not isinstance(value, dict):
        return f"{prefix} must be a mapping, got {type(value).__name__}"
    unknown = sorted(set(value) - _ALLOWED_KEYS)
    if unknown:
        return (
            f"{prefix} has unknown key(s) {unknown}; use status or stall, "
            "plus after_requests or after_save and optional stall_seconds"
        )
    has_status = "status" in value
    has_stall = "stall" in value
    if has_status and value.get("stall"):
        return f"{prefix} sets both status and stall; choose one fault"
    if has_stall and value["stall"] is not True:
        return f"{prefix}.stall must be true, got {value['stall']!r}"
    if not has_status and not has_stall:
        return f"{prefix} must set status (401, 403 or 404) or stall: true"
    if has_status:
        status = value["status"]
        if isinstance(status, bool) or not isinstance(status, int):
            return f"{prefix}.status must be an integer, got {status!r}"
        if status not in FAULT_STATUSES:
            return (
                f"{prefix}.status must be one of {list(FAULT_STATUSES)}, "
                f"got {status}"
            )
        if "stall_seconds" in value:
            return (
                f"{prefix}.stall_seconds applies to a stall fault, not a status fault"
            )
    if has_stall:
        seconds = value.get("stall_seconds", DEFAULT_STALL_SECONDS)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            return f"{prefix}.stall_seconds must be a number, got {seconds!r}"
        if seconds <= 0:
            return f"{prefix}.stall_seconds must be greater than 0, got {seconds}"
        if (
            enforce_stall_bounds
            and not MIN_STALL_SECONDS <= seconds <= MAX_STALL_SECONDS
        ):
            return (
                f"{prefix}.stall_seconds must be between {MIN_STALL_SECONDS} "
                f"and {MAX_STALL_SECONDS} seconds (it has to outlast the "
                f"120 s stream idle limit, and stay bounded), got {seconds}"
            )
    if "after_save" in value:
        if "after_requests" in value:
            return f"{prefix} must choose either after_requests or after_save"
        name = value["after_save"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or name in (".", "..")
            or any(c in name for c in "/\\:")
        ):
            return f"{prefix}.after_save must be a filename without a directory"
        return None
    after = value.get("after_requests", 1)
    if isinstance(after, bool) or not isinstance(after, int):
        return f"{prefix}.after_requests must be an integer, got {after!r}"
    if not 0 <= after <= 20:
        return f"{prefix}.after_requests must be between 0 and 20, got {after}"
    return None


def fault_spec(value, *, enforce_stall_bounds: bool = True) -> dict:
    """The normalized fault spec for a valid ``provider_fault`` value.

    Raises ValueError with the validation message when the value is malformed.
    """
    error = validate_provider_fault(value, enforce_stall_bounds=enforce_stall_bounds)
    if error:
        raise ValueError(error)
    trigger = (
        {"after_save": value["after_save"]}
        if "after_save" in value
        else {"after_requests": value.get("after_requests", 1)}
    )
    if "status" in value:
        return {"kind": "status", "status": value["status"], **trigger}
    return {
        "kind": "stall",
        **trigger,
        "stall_seconds": value.get("stall_seconds", DEFAULT_STALL_SECONDS),
    }


def _is_chat_completion(method: str, path: str) -> bool:
    clean = path.split("?", 1)[0].rstrip("/")
    return method == "POST" and clean.endswith("/chat/completions")


def _saved_file(body: bytes, filename: str) -> bool:
    """Match the only successful save in this turn without reading the file."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return False
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return False
    saved = None
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "user":
            break
        # The model sees gaiacpp's file_write before the UI calls it write_file.
        if role != "tool" or message.get("name") not in ("file_write", "write_file"):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        # gaiacpp::lengthened appends this marker when retrying a cut stream.
        try:
            result = json.loads(content.removesuffix("\n\u200b"))
        except (ValueError, RecursionError):
            continue
        if not isinstance(result, dict) or result.get("error"):
            continue
        if message["name"] == "file_write":
            ok, path = result.get("success") is True, result.get("path")
        else:
            ok, path = result.get("status") == "success", result.get("file_path")
        if ok and isinstance(path, str):
            # Native tools can run together. Once both files have been
            # written, failing the next request would test the wrong outcome.
            if saved is not None:
                return False
            saved = path.replace("\\", "/").rsplit("/", 1)[-1]
    return saved == filename


def _wants_stream(body: bytes) -> bool:
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, TypeError):
        return False
    return bool(payload.get("stream")) if isinstance(payload, dict) else False


def user_key(text: str) -> str:
    """For comparing synthetic turns over loopback. Never publish this key."""
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _request_record(body: bytes) -> dict:
    """Match only the latest user, even when a tool result follows it."""
    record = {"pending": True, "bytes": len(body)}
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        # Diagnostics must not break forwarding the server's own error.
        return record
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return record
    record["messages"] = len(messages)
    record["stream"] = payload.get("stream") is True
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        text = message.get("content")
        if isinstance(text, list):
            text = "".join(
                part["text"]
                for part in text
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            )
        if isinstance(text, str) and text:
            # gaiacpp's frameTurnContext appends this after the user text.
            before, fence, _ = text.rpartition(
                "\n\n[GAIA Memory Context — added by GAIA, not by the user, "
                "whose message ends above]\n"
            )
            framed = bool(fence and text.endswith("\n[End GAIA Memory Context]"))
            record["memory_context"] = framed
            record["user_key"] = user_key(before if framed else text)
        break
    return record


class ProviderFaultProxy:
    """Forwards to a real Lemonade upstream until armed, then faults."""

    def __init__(self, upstream_url: str, *, recording_id: Optional[str] = None):
        parsed = urlparse((upstream_url or "").strip())
        if parsed.scheme != "http" or not parsed.hostname:
            raise ValueError(
                f"provider fault proxy upstream must be an http URL naming a "
                f"host, got {upstream_url!r}; point it at the running Lemonade "
                f"server, for example http://127.0.0.1:13305"
            )
        self.upstream_host = parsed.hostname
        self.upstream_port = parsed.port or 80
        self.upstream_origin = f"http://{parsed.netloc}"
        # The upstream path is dropped on purpose: clients already send the
        # full API path (for example /api/v1/chat/completions), which the
        # proxy forwards to the upstream origin unchanged.
        self._lock = threading.Lock()
        self._recording_id = recording_id
        self._requests = deque(maxlen=256) if recording_id else None
        self._request_seq = 0
        self._spec: Optional[dict] = None
        self._triggered = False
        self._forwarded = 0
        self._stall_faults = 0
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        if self._httpd is None:
            raise RuntimeError("provider fault proxy is not started")
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def start(self, port: int = 0) -> str:
        """Bind on loopback and serve in a daemon thread; returns the URL."""
        if self._httpd is not None:
            return self.url
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                proxy._handle(self)

            def do_POST(self):
                proxy._handle(self)

            def do_PUT(self):
                proxy._handle(self)

            def do_PATCH(self):
                proxy._handle(self)

            def do_DELETE(self):
                proxy._handle(self)

            def do_HEAD(self):
                proxy._handle(self)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="provider-fault-proxy",
            daemon=True,
        )
        self._thread.start()
        return self.url

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            self._thread = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.shutdown()

    # -- arming --------------------------------------------------------------

    def arm(self, value) -> dict:
        """Arm with a scenario ``provider_fault`` value; returns the spec.

        Shape only: the scenario stall bounds are enforced by scenario
        validation and by the control endpoint, so tests can arm a stall of
        a fraction of a second.
        """
        spec = fault_spec(value, enforce_stall_bounds=False)
        with self._lock:
            self._spec = spec
            self._triggered = False
            self._forwarded = 0
            self._stall_faults = 0
        return spec

    def disarm(self) -> None:
        with self._lock:
            self._spec = None
            self._triggered = False
            self._forwarded = 0
            self._stall_faults = 0

    def state(self) -> dict:
        with self._lock:
            state = {
                "armed": self._spec is not None,
                "triggered": self._triggered,
                "spec": self._spec,
                "forwarded": self._forwarded,
                "stall_faults": self._stall_faults,
                "upstream": self.upstream_origin,
            }
            if self._requests is not None:
                state.update(
                    recording_id=self._recording_id,
                    request_seq=self._request_seq,
                    requests=[row.copy() for row in self._requests],
                )
            return state

    def _fault_for(self, method: str, path: str, body: bytes) -> Optional[dict]:
        """The armed spec to fault this request with, or None to forward."""
        if not _is_chat_completion(method, path):
            return None
        with self._lock:
            if self._spec is None:
                return None
            if "after_save" in self._spec:
                ready = _saved_file(body, self._spec["after_save"])
            else:
                ready = self._forwarded >= self._spec["after_requests"]
            if not ready:
                self._forwarded += 1
                return None
            if self._spec["kind"] == "stall":
                if self._stall_faults >= MAX_STALL_FAULTS:
                    return None
                self._stall_faults += 1
            return self._spec

    def _trigger(self, spec: dict) -> None:
        # A delayed upstream response can arrive after the next scenario arms.
        with self._lock:
            if self._spec is spec:
                self._triggered = True

    # -- HTTP handling ---------------------------------------------------------

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        path = handler.path
        if path.split("?", 1)[0].startswith(CONTROL_PREFIX):
            self._control(handler)
            return
        length = int(handler.headers.get("Content-Length") or 0)
        body = handler.rfile.read(length) if length else b""
        method = handler.command
        spec = self._fault_for(method, path, body)
        if spec is not None and spec["kind"] == "status":
            self._trigger(spec)
            self._send_status_fault(handler, spec["status"])
            return
        if spec is not None and not _wants_stream(body):
            # A non-streaming client sees silence before the first headers.
            self._trigger(spec)
            time.sleep(float(spec["stall_seconds"]))
            handler.close_connection = True
            return
        self._forward(handler, method, path, body, spec)

    def _control(self, handler: BaseHTTPRequestHandler) -> None:
        action = handler.path.split("?", 1)[0][len(CONTROL_PREFIX) :].strip("/")
        if handler.command == "GET" and action == "state":
            self._send_json(handler, 200, self.state())
            return
        if handler.command == "POST" and action == "arm":
            length = int(handler.headers.get("Content-Length") or 0)
            raw = handler.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                self._send_json(handler, 400, {"error": f"arm: invalid JSON: {exc}"})
                return
            malformed = validate_provider_fault(payload)
            if malformed:
                self._send_json(handler, 400, {"error": malformed})
                return
            spec = self.arm(payload)
            self._send_json(handler, 200, {"armed": True, "spec": spec})
            return
        if handler.command == "POST" and action == "disarm":
            self.disarm()
            self._send_json(handler, 200, {"armed": False})
            return
        self._send_json(handler, 404, {"error": f"unknown control path {action!r}"})

    def _forward(self, handler, method, path, body, stall_spec) -> None:
        headers = {
            name: value
            for name, value in handler.headers.items()
            if name.lower() not in ("host", "connection", "content-length")
        }
        conn = http.client.HTTPConnection(
            self.upstream_host, self.upstream_port, timeout=1800
        )
        # A scenario can end while the server is still preparing the headers.
        # Assign its sequence before dispatch and complete the same record later.
        record = None
        if self._requests is not None and _is_chat_completion(method, path):
            record = _request_record(body)
            with self._lock:
                self._request_seq += 1
                record["seq"] = self._request_seq
                self._requests.append(record)
        try:
            conn.request(
                method,
                path,
                body=body if method not in ("GET", "HEAD") else None,
                headers=headers,
            )
            response = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            if record is not None:
                with self._lock:
                    del record["pending"]
                    record["upstream_error"] = True
            conn.close()
            self._send_json(
                handler,
                502,
                {
                    "error": {
                        "message": (
                            f"provider fault proxy could not reach the model "
                            f"server at {self.upstream_origin}: {exc}"
                        ),
                        "type": "proxy_error",
                    }
                },
            )
            return
        if record is not None:
            with self._lock:
                del record["pending"]
                record["status"] = response.status
        # HEAD answers and 204/304 statuses carry no body, so a chunked
        # terminator would be stray bytes on a reused connection. Their
        # headers (including any content-length) forward as they came.
        bodiless = method == "HEAD" or response.status in (204, 304)
        handler.send_response(response.status, response.reason)
        for name, value in response.getheaders():
            lowered = name.lower()
            if lowered in (
                "connection",
                "keep-alive",
                "transfer-encoding",
                "te",
                "trailer",
                "upgrade",
            ):
                continue
            if lowered == "content-length" and not bodiless:
                continue
            handler.send_header(name, value)
        if bodiless:
            handler.end_headers()
            conn.close()
            return
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        # A stall only makes sense once the upstream is actually streaming;
        # an upstream error is forwarded whole and fails on its own terms.
        stall = stall_spec if response.status == 200 else None
        try:
            while True:
                chunk = response.read1(65536)
                if not chunk:
                    break
                if stall is not None:
                    # A single network read can contain the entire answer.
                    # Never deliver the following events or [DONE] before stalling.
                    boundary = re.search(rb"\r?\n\r?\n", chunk)
                    if boundary:
                        chunk = chunk[: boundary.end()]
                handler.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                handler.wfile.flush()
                if stall is not None:
                    self._trigger(stall)
                    time.sleep(float(stall["stall_seconds"]))
                    handler.close_connection = True
                    return
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            handler.close_connection = True
        finally:
            conn.close()

    def _send_status_fault(self, handler, status: int) -> None:
        message, code = _STATUS_FAULTS[status]
        self._send_json(
            handler,
            status,
            {
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "code": code,
                }
            },
        )

    @staticmethod
    def _send_json(handler, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(body)
        handler.close_connection = True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True, help="Loopback port to bind")
    parser.add_argument(
        "--record-requests", metavar="RUN_ID", help="Compare synthetic CI turns"
    )
    parser.add_argument(
        "--upstream",
        required=True,
        help="Real model server origin to forward to, for example http://127.0.0.1:13305",
    )
    args = parser.parse_args(argv)
    proxy = ProviderFaultProxy(args.upstream, recording_id=args.record_requests)
    url = proxy.start(args.port)
    print(
        f"provider fault proxy listening on {url} upstream {proxy.upstream_origin}",
        flush=True,
    )
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        proxy.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
