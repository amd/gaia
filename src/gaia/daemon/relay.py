# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Streaming reverse-proxy for agent routes — the daemon's data plane
(``ANY /v1/<agent>/*``, issue #2150 / V2-7).

Clients present only the DAEMON client token; the daemon swaps it for the
per-agent sidecar bearer server-side (via ``SidecarRegistry.connection``), so
sidecar credentials never leave the daemon for relayed traffic. The
``/daemon/v1/*`` control plane is untouched — this router is the second,
data-plane mount over the same registry.

Request bodies pass through unchanged, with two additions, both as the Agent
UI sends them: a ``/query`` for a local model with no ``ctx_size``, to an agent
that lists ``capabilities.ctx_size``, gets the window GAIA sized for that model
(``resolve_ctx_size``); and a ``/query`` naming a model with neither
``vision_model`` nor ``vision_unavailable``, to an agent that lists
``capabilities.vision_model``, gets the model that reads its pictures, or why
none can (``vision_reader``).

Behavior by upstream response type:

- ``text/event-stream`` — relayed UNBUFFERED (``httpx.AsyncClient(stream=True)``
  chunks → ``StreamingResponse``): each upstream chunk is forwarded the moment
  it arrives. A passive :class:`_SSEWatcher` observes the bytes (never altering
  them) to learn the ``run_id`` and whether the frozen 7-event contract's
  single terminal ``final``/``error`` event has passed.
- anything else — buffered passthrough with status, headers, and body
  preserved (fixed-function routes; per V2-7 the buffered path is fine there).

Crash semantics (§0.13): if the stream ends — EOF or transport error — WITHOUT
a terminal event, the relay appends one synthetic terminal error frame::

    data: {"type": "error", "detail": "<actionable message>", "source": "daemon_relay"}

and ends the response cleanly. The shape is the canonical contract's own
``error`` event plus an additive ``source`` marker so downstream front-doors
(V2-8 CLI, V2-17 ``gaia api``) can tell a relay-synthesized terminal from a
sidecar-authored one.

Cancel semantics: a client disconnect (or a non-terminal stream end) triggers a
best-effort ``POST /v1/<agent>/query/<run_id>/cancel`` upstream — mirroring
``gaia.ui.sidecar.relay``'s crash/cancel handling — so an abandoned run
stops occupying the single-tenant LLM slot. Best-effort by design: the sidecar
may already be dead, so transport failures are logged, never raised.

Loud errors, no silent fallbacks: unknown agent → 404 naming the registered
ids; registered-but-not-running, being started, stopped or installed, or
alive but no longer answering its own ``/health`` → 503 naming the remedy; upstream unreachable mid-flight → 502
carrying the transport error. The one restart: a sidecar whose process died on
its own before a request reached it is started again and the request sent once
more; a response that has begun is never resent.
"""

from __future__ import annotations

import asyncio
import json
import threading
import weakref
from typing import Callable, Optional, Tuple

# Module-level on purpose (matches sidecars/routes.py): this module is itself
# imported lazily from create_app, and the endpoint annotations below must be
# resolvable from module globals under PEP 563 (`request: Request`).
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from gaia.config import GaiaConfigError, gaia_agents_dir
from gaia.daemon.chat_caches import reported_chat_tokens
from gaia.daemon.sidecars.errors import (
    SidecarError,
    SidecarNotRunningError,
    SidecarUnresponsiveError,
    UnknownAgentError,
)
from gaia.daemon.timeouts import agent_read_timeout
from gaia.llm.lemonade_choice import LemonadeChoiceError
from gaia.logger import get_logger
from gaia.utils.background_tasks import spawn_background

logger = get_logger(__name__)

#: Connect timeout — a dead sidecar should fail fast on TCP connect.
CONNECT_TIMEOUT = 10.0
#: Cancel POST timeout — best-effort cleanup must never wait out the read timeout.
CANCEL_TIMEOUT = 10.0

#: Canonical event types that terminate a ``/query`` stream (frozen 7-event
#: contract, spec #2015/#2016).
TERMINAL_TYPES = frozenset({"final", "error"})

#: Methods the relay accepts — everything a sidecar route can serve.
RELAY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# Hop-by-hop headers never forwarded in either direction (RFC 9110 §7.6.1).
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
# Request headers the relay owns: host (rewritten by httpx), authorization
# (client token swapped for the sidecar bearer), content-length (recomputed),
# accept-encoding (forced to identity so relayed bytes stay uncompressed and
# the SSE watcher can read them).
_REQUEST_DROP = _HOP_BY_HOP | {
    "host",
    "authorization",
    "content-length",
    "accept-encoding",
}
# Response headers the relay owns: length/encoding are recomputed for the
# (decoded) body; date/server would duplicate uvicorn's own.
_RESPONSE_DROP = _HOP_BY_HOP | {"content-length", "content-encoding", "date", "server"}

# Cap on the watcher's partial-frame buffer: a stream that never frames (not
# SSE-shaped after all) must not grow memory without bound. Far above any
# plausible single canonical event — a frame this size means the stream is not
# SSE-shaped, and the watcher degrades to "terminal unknown" rather than
# misclassifying a valid oversized final as a crash.
_WATCHER_BUFFER_CAP = 16 << 20


class RelayTurns:
    """How many relayed agent requests are open right now.

    A request counts from the moment the relay accepts it, and a stream stays
    open while its turn waits on a tool or an approval, so this is what tells a
    client the daemon still has a turn in flight.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open = 0
        self._by_agent: "dict[str, int]" = {}

    @property
    def count(self) -> int:
        with self._lock:
            return self._open

    def count_for(self, agent_id: str) -> int:
        """Open turns relayed to *agent_id*."""
        with self._lock:
            return self._by_agent.get(agent_id, 0)

    def opened(self) -> None:
        with self._lock:
            self._open += 1

    def closed(self) -> None:
        with self._lock:
            self._open -= 1

    def hold(self, agent_id: Optional[str] = None) -> Callable[[], None]:
        """Count one open turn (to *agent_id*, when named); the returned call ends it, once."""
        ended = threading.Event()

        def _end() -> None:
            with self._lock:
                if ended.is_set():
                    return
                ended.set()
                self._open -= 1
                if agent_id is not None:
                    self._by_agent[agent_id] -= 1

        with self._lock:
            self._open += 1
            if agent_id is not None:
                self._by_agent[agent_id] = self._by_agent.get(agent_id, 0) + 1
        return _end


def _agent_name(agent_id: str) -> str:
    return "GAIA's agent" if agent_id == "gaia" else f"GAIA's '{agent_id}' agent"


def stream_ended_unexpectedly_detail(agent_id: str) -> str:
    """Detail for the synthetic terminal error frame (§0.13).

    Plain words: the next message starts the agent again, so that is the remedy.
    """
    return (
        f"{_agent_name(agent_id)} stopped unexpectedly before it finished this "
        "reply. Send your message again. Its log is in "
        f"{gaia_agents_dir() / agent_id / 'logs'}."
    )


def _no_answer_detail(agent_id: str, exc: BaseException) -> str:
    # The TUI matches "sidecar for agent" and "did not answer" in this text.
    return (
        f"{_agent_name(agent_id)} stopped unexpectedly before it could answer: "
        f"the sidecar for agent '{agent_id}' did not answer "
        f"({exc.__class__.__name__}: {exc}). Send your message again. Its log is "
        f"in {gaia_agents_dir() / agent_id / 'logs'}."
    )


def _synthetic_error_frame(detail: str, *, terminate_partial: bool) -> bytes:
    """One canonical terminal ``error`` SSE frame, relay-authored.

    *terminate_partial* prepends a frame separator so a half-forwarded upstream
    frame can never concatenate with (and corrupt) the synthetic one.
    """
    frame = (
        b"data: "
        + json.dumps(
            {"type": "error", "detail": detail, "source": "daemon_relay"}
        ).encode("utf-8")
        + b"\n\n"
    )
    return (b"\n\n" + frame) if terminate_partial else frame


def _turn_model_is_local(model: str) -> bool:
    """Whether *model* loads on this PC's Lemonade, so a window applies to it."""
    from gaia.llm.hybrid import is_hybrid_model
    from gaia.llm.lemonade_client import cloud_model_provider, is_cloud_model

    if is_hybrid_model(model):
        return False  # routed per turn, maybe off the PC
    metadata = {"recipe": "cloud"} if is_cloud_model(model) else None
    return cloud_model_provider(model, metadata) is None


async def _sidecar_capabilities(agent_id: str, base_url: str, bearer: str) -> dict:
    """What the sidecar lists under ``capabilities`` on its ``/version``.

    An agent that doesn't list a field would 422 on it. A sidecar that doesn't
    answer, or answers oddly, lists nothing: the body goes unchanged, sending
    the turn then reports it, and a crashed one is restarted and asked again.
    """
    client = httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_TIMEOUT))
    try:
        reply = await client.get(
            f"{base_url}/v1/{agent_id}/version",
            headers={"Authorization": f"Bearer {bearer}"},
        )
    except httpx.HTTPError as e:
        logger.info("daemon relay: agent '%s' /version did not answer: %s", agent_id, e)
        return {}
    finally:
        await client.aclose()
    if reply.status_code != 200:
        return {}
    try:
        version = reply.json()
    except ValueError:
        return {}
    capabilities = version.get("capabilities") if isinstance(version, dict) else None
    return capabilities if isinstance(capabilities, dict) else {}


async def _with_turn_window(
    agent_id: str, path: str, method: str, body: bytes, base_url: str, bearer: str
) -> bytes:
    """*body* with what the Agent UI adds to a gaiacpp turn and a terminal-app
    turn lacks: the context window GAIA sized for its model, and the model that
    reads its pictures.

    Without the window, a model unloaded while idle came back at the agent's
    small launch window; without the reader, pictures went to a chat model that
    can't see them. Only for a model the body names, never over a field the
    body already carries, and only to an agent that lists the capability.

    Raises:
        HTTPException: 502 when either can't be worked out.
    """
    if method != "POST" or path != "query":
        return body
    try:
        payload = json.loads(body)
    except ValueError:
        return body
    if not isinstance(payload, dict):
        return body
    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return body
    wants_window = "ctx_size" not in payload and _turn_model_is_local(model)
    wants_reader = "vision_model" not in payload and "vision_unavailable" not in payload
    if not (wants_window or wants_reader):
        return body
    capabilities = await _sidecar_capabilities(agent_id, base_url, bearer)
    wants_window = wants_window and capabilities.get("ctx_size") is True
    wants_reader = wants_reader and capabilities.get("vision_model") is True
    if not (wants_window or wants_reader):
        return body
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        resolve_ctx_size,
        vision_reader,
    )
    from gaia.llm.model_fit import ModelFitError

    if wants_window:
        try:
            payload["ctx_size"] = await run_in_threadpool(resolve_ctx_size, model)
        except (LemonadeClientError, ModelFitError, GaiaConfigError) as e:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Could not work out the context window for {model}, so the "
                    f"message was not sent: {e}"
                ),
            ) from e
    if wants_reader:
        try:
            reader, why = await run_in_threadpool(
                lambda: vision_reader(model, LemonadeClient(verbose=False))
            )
        except (LemonadeClientError, GaiaConfigError) as e:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Could not work out which model reads pictures for {model}, "
                    f"so the message was not sent: {e}"
                ),
            ) from e
        if reader:
            payload["vision_model"] = reader
        elif why:
            payload["vision_unavailable"] = why
    return json.dumps(payload).encode("utf-8")


def _run_id_from_body(body: bytes) -> Optional[str]:
    """``run_id`` from a JSON request body, if it carries one (host-minted per
    the /query contract). A non-JSON or run_id-less body legitimately has none."""
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict):
        rid = payload.get("run_id")
        if isinstance(rid, str) and rid:
            return rid
    return None


class _SSEWatcher:
    """Passive observer of the relayed SSE byte stream.

    Feeds on the exact bytes forwarded to the client (never altering them) and
    tracks two facts the crash/cancel semantics depend on: whether a terminal
    ``final``/``error`` event has passed, and the current ``run_id`` (seeded
    from the request body, updated from any event that carries one). A
    malformed ``data:`` payload is logged loudly but does not fail the relay —
    the bytes reach the client verbatim either way; only the daemon-side
    crash classification would degrade.
    """

    def __init__(self, run_id: Optional[str] = None):
        self._buf = b""
        self._pending_cr = b""
        self._overflowed = False
        # Sticky: once bytes were dropped on overflow, a terminal event may
        # have passed unseen — terminal classification is unknown from then on.
        self.degraded = False
        self.terminal_seen = False
        #: See :func:`gaia.daemon.chat_caches.reported_chat_tokens`.
        self.chat_tokens: Optional[int] = None
        self.run_id = run_id

    @property
    def mid_frame(self) -> bool:
        """True when the last forwarded byte was inside an unterminated frame."""
        return bool(self._buf) or bool(self._pending_cr) or self._overflowed

    def feed(self, chunk: bytes) -> None:
        # Normalize CRLF incrementally (a trailing '\r' may pair with the next
        # chunk's '\n') so '\r\n\r\n'-framed streams still detect frames. The
        # normalization is watcher-internal — forwarded bytes are untouched.
        data = self._pending_cr + chunk
        self._pending_cr = b""
        if data.endswith(b"\r"):
            self._pending_cr = b"\r"
            data = data[:-1]
        self._buf += data.replace(b"\r\n", b"\n")
        while True:
            frame, sep, rest = self._buf.partition(b"\n\n")
            if not sep:
                break
            self._buf = rest
            self._overflowed = False
            self._scan_frame(frame)
        if len(self._buf) > _WATCHER_BUFFER_CAP:
            if not self._overflowed:
                logger.warning(
                    "daemon relay: SSE watcher buffer exceeded %d bytes without "
                    "a frame separator — upstream is not emitting SSE frames; "
                    "terminal-event detection is degraded for this stream",
                    _WATCHER_BUFFER_CAP,
                )
            self._overflowed = True
            self.degraded = True
            self._buf = b""

    def _scan_frame(self, frame: bytes) -> None:
        for raw_line in frame.split(b"\n"):
            line = raw_line.strip(b"\r")
            if not line.startswith(b"data:"):
                continue
            payload = line[len(b"data:") :].strip()
            if not payload:
                continue
            try:
                event = json.loads(payload)
            except (ValueError, UnicodeDecodeError):
                logger.warning(
                    "daemon relay: unparseable SSE data payload (%.120r) — "
                    "forwarded verbatim, but terminal/run_id tracking cannot "
                    "read it",
                    payload,
                )
                continue
            if not isinstance(event, dict):
                continue
            rid = event.get("run_id")
            if isinstance(rid, str) and rid:
                self.run_id = rid
            if event.get("type") in TERMINAL_TYPES:
                self.terminal_seen = True
                self.chat_tokens = reported_chat_tokens(event)


async def _with_chat_cache(
    caches,
    agent_id: str,
    path: str,
    method: str,
    body: bytes,
    base_url: str,
    bearer: str,
    tokens: Callable[[], Optional[int]],
) -> Tuple[bytes, Callable[[], None]]:
    """*body* with the ``chat_cache`` its model slot needs, and what to call once
    the turn ends. Unchanged for a turn :class:`ChatCaches` doesn't manage.
    *tokens* says what the agent reported its last request left in the slot."""

    def _nothing() -> None:
        return None

    if caches is None or method != "POST" or path != "query":
        return body, _nothing
    try:
        payload = json.loads(body)
    except ValueError:
        return body, _nothing
    if not isinstance(payload, dict) or "chat_cache" in payload:
        return body, _nothing
    model = payload.get("model")
    if not isinstance(model, str) or not _turn_model_is_local(model):
        return body, _nothing
    capabilities = await _sidecar_capabilities(agent_id, base_url, bearer)
    if capabilities.get("chat_cache") is not True:
        return body, _nothing
    session_id = payload.get("session_id")
    if payload.get("memory") == "private" or not isinstance(session_id, str):
        session_id = None
    try:
        turn_id, chat_cache = await run_in_threadpool(
            caches.begin_turn, model, session_id
        )
    except (GaiaConfigError, LemonadeChoiceError, OSError) as e:
        logger.error("daemon relay: a turn runs without its saved chat: %s", e)
        return body, _nothing
    if turn_id is None:
        return body, _nothing
    if chat_cache is not None:
        payload["chat_cache"] = chat_cache
        body = json.dumps(payload).encode("utf-8")
    return body, lambda: caches.end_turn(turn_id, tokens(), wait=False)


def build_relay_router(
    token: str, registry, turns: Optional[RelayTurns] = None, chat_caches=None
):
    """Token-guarded APIRouter relaying ``ANY /v1/{agent_id}/*`` to the
    agent's running sidecar (same guard as the ``/daemon/v1/*`` control
    plane — ``build_require_token`` — so the 401 contract never forks).
    *turns* counts the event streams open through it; *chat_caches* keeps what
    a local model has read of each chat."""
    from gaia.daemon.app import build_require_token

    require_token = build_require_token(token)
    router = APIRouter(dependencies=[Depends(require_token)])

    async def _restart_if_crashed(agent_id: str, cause: BaseException) -> bool:
        """Start a crashed sidecar again; ``False`` if it had not crashed."""
        try:
            return await run_in_threadpool(registry.restart_if_crashed, agent_id)
        except SidecarError as e:
            raise HTTPException(
                status_code=502,
                # The TUI matches "sidecar for agent" in this text.
                detail=(
                    f"{_agent_name(agent_id)} stopped unexpectedly and could not "
                    f"start again: the sidecar for agent '{agent_id}' did not "
                    f"answer a restart ({e.__class__.__name__}: {e})."
                ),
            ) from cause

    @router.api_route("/v1/{agent_id}/{path:path}", methods=RELAY_METHODS)
    async def relay(agent_id: str, path: str, request: Request):
        end_turn: Callable[[], None] = lambda: None
        if turns is not None:
            # Counted under the agent's lock, so an idle stop either sees this
            # turn or has finished before it reaches the agent.
            held: list = []
            try:
                await run_in_threadpool(
                    registry.open_turn,
                    agent_id,
                    lambda: held.append(turns.hold(agent_id)),
                )
            except UnknownAgentError as e:
                raise HTTPException(status_code=404, detail=str(e)) from e
            except SidecarNotRunningError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e
            end_turn = held[0]
        # Each is called once, however often the turn is said to have ended.
        ends = [end_turn]

        def end_turn_once() -> None:
            while True:
                try:
                    end = ends.pop()
                except IndexError:
                    return
                end()

        streaming = False
        try:
            response = await _relay(agent_id, path, request, end_turn_once, ends)
            streaming = isinstance(response, StreamingResponse)
            return response
        finally:
            if not streaming:
                end_turn_once()

    async def _relay(
        agent_id: str,
        path: str,
        request: Request,
        end_turn: Callable[[], None],
        ends: list,
    ):
        body = await request.body()
        try:
            read_timeout = agent_read_timeout()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        # A sidecar that crashed before this request reached it is started
        # again and the request sent once more; once a response has begun,
        # nothing is resent.
        restarted = False
        while True:
            try:
                # Off-loop: connection() probes the sidecar's /health, and a
                # blocking probe here would wedge the daemon like the sidecar.
                base_url, bearer = await run_in_threadpool(
                    registry.connection, agent_id
                )
            except UnknownAgentError as e:
                raise HTTPException(status_code=404, detail=str(e)) from e
            except SidecarNotRunningError as e:
                if not restarted and await _restart_if_crashed(agent_id, e):
                    restarted = True
                    continue
                raise HTTPException(status_code=503, detail=str(e)) from e
            except SidecarUnresponsiveError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e

            content = await _with_turn_window(
                agent_id, path, request.method, body, base_url, bearer
            )
            watcher = _SSEWatcher(run_id=_run_id_from_body(body))
            content, end_cache = await _with_chat_cache(
                chat_caches,
                agent_id,
                path,
                request.method,
                content,
                base_url,
                bearer,
                lambda: watcher.chat_tokens,
            )
            ends.append(end_cache)
            upstream_headers = {
                k: v
                for k, v in request.headers.items()
                if k.lower() not in _REQUEST_DROP
            }
            upstream_headers["Authorization"] = f"Bearer {bearer}"
            upstream_headers["Accept-Encoding"] = "identity"
            url = f"{base_url}/v1/{agent_id}/{path}"
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(read_timeout, connect=CONNECT_TIMEOUT)
            )
            try:
                upstream = await client.send(
                    client.build_request(
                        request.method,
                        url,
                        content=content,
                        headers=upstream_headers,
                        params=request.url.query or None,
                    ),
                    stream=True,
                )
            except httpx.HTTPError as e:
                await client.aclose()
                # Resend only a request the sidecar never received: one that
                # reached it may have run a tool before the crash.
                if (
                    not restarted
                    and isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                    and await _restart_if_crashed(agent_id, e)
                ):
                    end_cache()  # sent again as a new turn
                    restarted = True
                    continue
                raise HTTPException(
                    status_code=502, detail=_no_answer_detail(agent_id, e)
                ) from e
            break

        content_type = upstream.headers.get("content-type", "")
        response_headers = {
            k: v for k, v in upstream.headers.items() if k.lower() not in _RESPONSE_DROP
        }

        if not content_type.lower().startswith("text/event-stream"):
            # Fixed-function route: buffered passthrough, verbatim envelope.
            try:
                payload = await upstream.aread()
            except httpx.HTTPError as e:
                raise HTTPException(
                    status_code=502, detail=_no_answer_detail(agent_id, e)
                ) from e
            finally:
                await upstream.aclose()
                await client.aclose()
            return Response(
                content=payload,
                status_code=upstream.status_code,
                headers=response_headers,
            )

        async def _finalize(reason: str) -> None:
            """Propagate cancel upstream if the run never terminated, then
            close the upstream response + client. Cancel is best-effort by
            design (the sidecar may be the thing that just died)."""
            try:
                if not watcher.terminal_seen:
                    rid = watcher.run_id
                    if rid:
                        cancel_url = f"{base_url}/v1/{agent_id}/query/{rid}/cancel"
                        try:
                            resp = await client.post(
                                cancel_url,
                                headers={"Authorization": f"Bearer {bearer}"},
                                timeout=CANCEL_TIMEOUT,
                            )
                            logger.info(
                                "daemon relay: %s — cancel for agent '%s' "
                                "run_id=%s answered HTTP %s",
                                reason,
                                agent_id,
                                rid,
                                resp.status_code,
                            )
                        except httpx.HTTPError as exc:
                            logger.warning(
                                "daemon relay: %s — best-effort cancel for "
                                "agent '%s' run_id=%s failed at transport "
                                "level: %s",
                                reason,
                                agent_id,
                                rid,
                                exc,
                            )
                    else:
                        logger.warning(
                            "daemon relay: %s for agent '%s' with no run_id "
                            "observed — cannot propagate cancel upstream",
                            reason,
                            agent_id,
                        )
            finally:
                await upstream.aclose()
                await client.aclose()

        async def _relay_sse():
            disconnected = False
            try:
                try:
                    async for chunk in upstream.aiter_bytes():
                        watcher.feed(chunk)
                        yield chunk
                except (GeneratorExit, asyncio.CancelledError):
                    # Client went away mid-stream. This generator is being
                    # torn down and can no longer await safely, so cleanup +
                    # cancel-propagation move to a detached task.
                    disconnected = True
                    spawn_background(
                        _finalize("client disconnected"),
                        log=logger,
                        owner="daemon relay",
                        task_kind="cancel/cleanup",
                    )
                    raise
                except httpx.HTTPError as exc:
                    # Upstream transport died mid-stream (crash/reset/timeout).
                    if not watcher.terminal_seen:
                        logger.warning(
                            "daemon relay: agent '%s' stream broke before its "
                            "terminal event (%s: %s) — emitting synthetic "
                            "terminal error",
                            agent_id,
                            exc.__class__.__name__,
                            exc,
                        )
                        yield _synthetic_error_frame(
                            stream_ended_unexpectedly_detail(agent_id),
                            terminate_partial=watcher.mid_frame,
                        )
                else:
                    # Clean EOF — but the contract requires exactly one
                    # terminal event; a silent early EOF is a crash (§0.13).
                    # A degraded watcher (buffer overflow dropped bytes) cannot
                    # know whether a terminal passed — appending a synthetic
                    # error then could double-terminate a completed run, so it
                    # only logs; cancel below stays best-effort either way.
                    if not watcher.terminal_seen:
                        if watcher.degraded:
                            logger.warning(
                                "daemon relay: agent '%s' stream hit EOF with "
                                "terminal state UNKNOWN (watcher buffer "
                                "overflowed earlier) — not appending a "
                                "synthetic error; propagating best-effort "
                                "cancel only",
                                agent_id,
                            )
                        else:
                            logger.warning(
                                "daemon relay: agent '%s' stream hit EOF "
                                "before its terminal event — emitting "
                                "synthetic terminal error",
                                agent_id,
                            )
                            yield _synthetic_error_frame(
                                stream_ended_unexpectedly_detail(agent_id),
                                terminate_partial=watcher.mid_frame,
                            )
            finally:
                end_turn()
                if not disconnected:
                    await _finalize("stream finished")

        stream = _relay_sse()
        # A stream the server never starts never runs its finally.
        weakref.finalize(stream, end_turn)
        return StreamingResponse(
            stream,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    return router
