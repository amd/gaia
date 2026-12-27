# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
OpenAI-compatible API server for GAIA

This module provides a FastAPI server that exposes GAIA agents via
OpenAI-compatible endpoints, allowing VSCode and other tools to use
GAIA agents as if they were OpenAI models.

Endpoints:
    POST /v1/chat/completions - Create chat completion (streaming and non-streaming)
    GET /v1/models - List available models (GAIA agents)
    GET /health - Health check
"""

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator, List, Set, Tuple

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from gaia.agents.base.api_agent import ApiAgent
from gaia.gaiacpp_client import GaiacppError
from gaia.listener_guard import keep_listening_after_client_resets
from gaia.this_pc import direct_mounts
from gaia.tls import client_ssl_context

from .agent_proxy import build_agent_proxy_router
from .agent_registry import registry
from .local_http import build_caller_guard, cors_config
from .native_agent import NativeApiAgent
from .schemas import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatCompletionResponseMessage,
    ChatMessage,
    ModelListResponse,
    UsageInfo,
    message_text,
)

# Configure logging
logger = logging.getLogger(__name__)
_REDACTED_LOG_VALUE = "[redacted]"
_LEMONADE_HEALTH_TIMEOUT_SECONDS = 0.35

# Set logger level based on debug flag
if os.environ.get("GAIA_API_DEBUG") == "1":
    logger.setLevel(logging.DEBUG)
    logger.info("Debug logging enabled for API server")


def _api_debug_enabled() -> bool:
    return os.environ.get("GAIA_API_DEBUG") == "1"


def _log_header_summary(headers) -> None:
    """Log header names and value sizes without persisting header values."""
    logger.debug("Headers:")
    for name, value in headers.items():
        logger.debug("  %s: %s (%d chars)", name, _REDACTED_LOG_VALUE, len(value))


def _log_message_summary(index: int, message) -> None:
    content = message.content or ""
    if isinstance(content, list):
        content_length = sum(len(part.text or "") for part in content)
    else:
        content_length = len(content)
    logger.debug("Message %d:", index)
    logger.debug("  Role: %s", message.role)
    logger.debug("  Content: %s (%d chars)", _REDACTED_LOG_VALUE, content_length)
    if message.tool_calls is not None:
        logger.debug("  Tool calls: %d", len(message.tool_calls))
    if message.tool_call_id is not None:
        logger.debug("  Tool call ID: %s", _REDACTED_LOG_VALUE)


def _log_request_parameter_summary(request: ChatCompletionRequest) -> None:
    logger.debug("Request parameters:")
    for field_name in ("temperature", "max_tokens", "top_p"):
        value = getattr(request, field_name, None)
        logger.debug("  %s: %s", field_name, "set" if value is not None else "not set")


def _split_conversation(messages: List[ChatMessage]) -> Tuple[str, list, str]:
    """Split a request into (query, prior turns, caller system text).

    The query is the final message, which must come from the user. Every
    ``system`` / ``developer`` message becomes caller system text; everything
    else before the query is history in the agent's message format.
    """
    system_texts = []
    turns = []
    for message in messages:
        if message.role in ("system", "developer"):
            text = message_text(message)
            if text:
                system_texts.append(text)
        else:
            turns.append(message)

    if not any(m.role == "user" for m in turns):
        raise HTTPException(
            status_code=400, detail="No user message found in messages array"
        )
    if turns[-1].role != "user":
        raise HTTPException(
            status_code=400,
            detail=(
                f"The last message must be a user message, got '{turns[-1].role}'. "
                "gaia api answers the final user turn."
            ),
        )
    query = message_text(turns[-1])
    if not query:
        raise HTTPException(status_code=400, detail="The last user message is empty")

    history = []
    for message in turns[:-1]:
        entry = {"role": message.role, "content": message_text(message)}
        if message.tool_calls:
            entry["tool_calls"] = message.tool_calls
        if message.tool_call_id is not None:
            entry["tool_call_id"] = message.tool_call_id
        history.append(entry)
    return query, history, "\n\n".join(system_texts)


def _prepare_agent(
    agent, request: ChatCompletionRequest, history: list, system_text: str
) -> None:
    """Load the caller's conversation and sampling settings into the agent."""
    if isinstance(agent, NativeApiAgent):
        agent.prepare(request, history, system_text)
        return
    agent.conversation_history = history
    if system_text:
        agent.set_caller_system_prompt(system_text)
    if history or system_text:
        # Caller-supplied text, not the user typing this turn.
        agent.mark_external_content()

    config = agent.chat.config
    if request.temperature is not None:
        config.temperature = request.temperature
    if request.top_p is not None:
        config.top_p = request.top_p
    if request.max_tokens is not None:
        config.max_tokens = request.max_tokens
        # The agent loop reads its own cap per call and would otherwise ignore
        # the config value, silently answering at the model default instead.
        agent.max_output_tokens = request.max_tokens


def _close_agent(agent) -> None:
    """Release the per-request agent's handles now; a failure is logged, not raised."""
    try:
        agent.close()
    except Exception:  # noqa: BLE001 - cleanup must not replace the reply
        logger.error("Closing the request's agent failed", exc_info=True)


def _close_agent_when_done(task, agent) -> None:
    """Close *agent* once *task*, which is still driving it, has finished."""
    task.add_done_callback(
        lambda _t: threading.Thread(
            target=_close_agent, args=(agent,), daemon=True
        ).start()
    )


async def _close_agent_now(agent) -> None:
    """Close *agent* off the event loop; a cancelled caller can't stop the close."""
    await asyncio.shield(asyncio.to_thread(_close_agent, agent))


def _prepend_tool_denials(agent, content: str) -> str:
    """Prefix ``content`` with any confirmation refusals the agent hit.

    The streaming path relays ``tool_confirm_denied`` events as they happen; the
    non-streaming path returns only the final answer, so without this the caller
    is told a tool "was denied by the user" with no user and no explanation.
    """
    content = content if isinstance(content, str) else str(content)
    handler = getattr(agent, "output_handler", None) or getattr(agent, "console", None)
    queue = getattr(handler, "queue", None)
    if queue is None:
        logger.warning(
            "Output handler %s exposes no event queue; a refused tool would "
            "reach the caller without its reason.",
            type(handler).__name__,
        )
        return content

    # Read without draining — the queue is not this function's to consume. An
    # agent re-attempts a denied tool across steps, so dedupe per tool rather
    # than repeating the same paragraph once per attempt.
    denials = {}
    for event in list(queue):
        if event.get("type") == "tool_confirm_denied":
            data = event["data"]
            denials.setdefault(data["tool"], data["message"])

    if not denials:
        return content
    return "\n".join(list(denials.values()) + ([content] if content else []))


@asynccontextmanager
async def _lifespan(_app):
    # A client resetting a queued connection must not close the listener.
    keep_listening_after_client_resets(asyncio.get_running_loop())
    yield


# Initialize FastAPI app
app = FastAPI(
    title="GAIA OpenAI-Compatible API",
    description="OpenAI-compatible API for GAIA agents",
    version="1.0.0",
    lifespan=_lifespan,
)

# Cross-origin and caller-auth policy live in one place for every GAIA local
# HTTP server -- see gaia/api/local_http.py.
app.add_middleware(CORSMiddleware, **cors_config())

#: Routes OpenAI clients call. The agent relay keeps FastAPI's error body.
_OPENAI_PATHS = frozenset({"/v1/chat/completions", "/v1/models"})

_ERROR_TYPES = {401: "authentication_error", 403: "permission_error"}
_ERROR_CODES = {401: "invalid_api_key", 404: "model_not_found"}


def _openai_error(status: int, message: str, detail, headers=None) -> JSONResponse:
    """An OpenAI error body; ``detail`` stays for clients that already read it."""
    error_type = _ERROR_TYPES.get(
        status, "server_error" if status >= 500 else "invalid_request_error"
    )
    error = {"message": message, "type": error_type, "code": _ERROR_CODES.get(status)}
    return JSONResponse(
        status_code=status,
        content={"error": error, "detail": jsonable_encoder(detail)},
        headers=headers,
    )


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path not in _OPENAI_PATHS:
        return await http_exception_handler(request, exc)
    return _openai_error(exc.status_code, str(exc.detail), exc.detail, exc.headers)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    if request.url.path not in _OPENAI_PATHS:
        return await request_validation_exception_handler(request, exc)
    message = "; ".join(
        f"{'.'.join(str(part) for part in error['loc'][1:]) or 'body'}: {error['msg']}"
        for error in exc.errors()
    )
    return _openai_error(422, message, exc.errors())


@app.exception_handler(Exception)
async def _unhandled_error(request: Request, _exc: Exception):
    # Starlette re-raises after this response, so the traceback is still logged.
    if request.url.path not in _OPENAI_PATHS:
        return PlainTextResponse("Internal Server Error", status_code=500)
    # The exception's own text can hold local paths or URLs, so it stays in the log.
    message = (
        "The agent failed before it replied. The gaia api server log has the cause."
    )
    return _openai_error(500, message, message)


# Raw request logging middleware (debug mode only)
@app.middleware("http")
async def log_raw_requests(request: Request, call_next):
    """
    Middleware to log raw HTTP requests when debug mode is enabled.
    For streaming endpoints, only log headers to avoid breaking SSE.
    """
    if _api_debug_enabled():
        logger.debug("=" * 80)
        logger.debug("📥 RAW HTTP REQUEST")
        logger.debug("=" * 80)
        logger.debug(f"Path: {request.url.path}")
        logger.debug(f"Method: {request.method}")
        _log_header_summary(request.headers)

        # DON'T read body for streaming endpoints - it breaks ASGI message flow
        # Per FastAPI docs: "Never read the request body in middleware for streaming responses"
        # Covers /v1/chat/completions AND the agent /query relay (#2178), whose
        # POST bodies feed a StreamingResponse.
        _p = request.url.path
        _is_streaming_post = request.method == "POST" and (
            _p == "/v1/chat/completions"
            or (_p.startswith("/v1/") and _p.endswith("/query"))
        )
        if _is_streaming_post:
            logger.debug(
                "Body: [Skipped for streaming endpoint - prevents ASGI message flow disruption]"
            )
        else:
            # Safe to read body for non-streaming endpoints
            body_bytes = await request.body()
            logger.debug(f"Body (raw bytes length): {len(body_bytes)}")
            if body_bytes:
                try:
                    body_bytes.decode("utf-8")
                    logger.debug("Body (decoded UTF-8): %s", _REDACTED_LOG_VALUE)
                except UnicodeDecodeError:
                    logger.debug("Body contains non-UTF-8 data")

        logger.debug("=" * 80)

    response = await call_next(request)
    return response


#: Foreign browser origins are refused; the API key is enforced when set and
#: warned about once when not (mandatory would break every consumer at once).
_chat_completions_guard = build_caller_guard(
    "POST /v1/chat/completions", public_paths=frozenset()
)


@app.post("/v1/chat/completions", dependencies=[Depends(_chat_completions_guard)])
async def create_chat_completion(request: ChatCompletionRequest):
    """
    Create chat completion (OpenAI-compatible endpoint).

    Supports both streaming (SSE) and non-streaming responses.

    Args:
        request: Chat completion request with model, messages, and options

    Returns:
        For non-streaming: ChatCompletionResponse
        For streaming: StreamingResponse with SSE chunks

    Raises:
        HTTPException 404: Model not found
        HTTPException 400: No user message, the last message is not from the
            user, or a content part is not text

    Example:
        Non-streaming:
        ```
        POST /v1/chat/completions
        {
            "model": "gaia",
            "messages": [{"role": "user", "content": "Write hello world"}],
            "stream": false
        }
        ```

        Streaming:
        ```
        POST /v1/chat/completions
        {
            "model": "gaia",
            "messages": [{"role": "user", "content": "Write hello world"}],
            "stream": true
        }
        ```
    """
    # Debug logging: trace incoming request
    if _api_debug_enabled():
        logger.debug("=" * 80)
        logger.debug("📥 INCOMING CHAT COMPLETION REQUEST")
        logger.debug("=" * 80)
        logger.debug(f"Model: {request.model}")
        logger.debug(f"Stream: {request.stream}")
        logger.debug(f"Message count: {len(request.messages)}")
        logger.debug("-" * 80)

        for i, msg in enumerate(request.messages):
            _log_message_summary(i, msg)
            logger.debug("-" * 40)

        _log_request_parameter_summary(request)
        logger.debug("=" * 80)

    # Validate model exists
    if not registry.model_exists(request.model):
        raise HTTPException(
            status_code=404, detail=f"Model '{request.model}' not found"
        )

    user_message, history, system_text = _split_conversation(request.messages)

    # Debug logging: show what we're passing to the agent
    if _api_debug_enabled():
        logger.debug("🔄 EXTRACTED FOR AGENT:")
        logger.debug(
            "Passing to agent: %s (%d chars)",
            _REDACTED_LOG_VALUE,
            len(user_message),
        )
        logger.debug("=" * 80)

    # Get agent instance for this model
    try:
        agent = registry.get_agent(request.model)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    try:
        _prepare_agent(agent, request, history, system_text)
    except BaseException:
        await _close_agent_now(agent)
        raise

    # Handle streaming vs non-streaming
    if request.stream:
        # Debug logging for streaming mode
        if _api_debug_enabled():
            logger.debug("🌊 Using STREAMING mode")

        return StreamingResponse(
            create_sse_stream(agent, user_message, request.model),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # Disable proxy buffering
            },
        )
    else:
        # Debug logging for non-streaming mode
        if _api_debug_enabled():
            logger.debug("📦 Using NON-STREAMING mode")

        # Keep synchronous agent work from blocking health checks and other
        # requests handled by the event loop.
        turn = asyncio.get_running_loop().run_in_executor(
            None, agent.process_query, user_message
        )
        try:
            # Shielded: a cancelled request must not close the agent mid-turn.
            result = await asyncio.shield(turn)
        except asyncio.CancelledError:
            if isinstance(agent, NativeApiAgent):
                agent.cancel()
            _close_agent_when_done(turn, agent)
            raise
        except GaiacppError as exc:
            await _close_agent_now(agent)
            logger.error("The native API request failed: %s", exc)
            raise HTTPException(
                status_code=502,
                detail="gaiacpp could not complete the request. Check the API server logs and engine version.",
            ) from exc
        except BaseException:
            await _close_agent_now(agent)
            raise
        await _close_agent_now(agent)

        # Debug logging: show what agent returned
        if _api_debug_enabled():
            logger.debug("=" * 80)
            logger.debug("📤 AGENT RESPONSE (NON-STREAMING)")
            logger.debug("=" * 80)
            logger.debug(f"Result type: {type(result)}")
            logger.debug(
                "Result key count: %s",
                len(result.keys()) if isinstance(result, dict) else "N/A",
            )
            logger.debug(
                f"Status: {result.get('status') if isinstance(result, dict) else 'N/A'}"
            )
            logger.debug(
                f"Steps taken: {result.get('steps_taken') if isinstance(result, dict) else 'N/A'}"
            )
            result_length = (
                len(str(result.get("result", "")))
                if isinstance(result, dict)
                else len(str(result))
            )
            logger.debug(
                "Result preview: %s (%d chars)",
                _REDACTED_LOG_VALUE,
                result_length,
            )
            logger.debug("=" * 80)

        # Extract content from result
        content = result.get("result", str(result))

        # Non-streaming drops the event queue, so a refused tool would only
        # reach the caller as the agent's opaque "denied" tool result. Surface
        # the actionable reason instead (SWSPLAT-37449).
        content = _prepend_tool_denials(agent, content)

        # Estimate tokens
        prompt_text = "\n".join(
            [system_text, *(m["content"] for m in history), user_message]
        )
        if isinstance(agent, NativeApiAgent) and result.get("usage"):
            usage = result["usage"]
            prompt_tokens = usage.get("input_tokens", 0)
            completion_tokens = usage.get("tokens", 0)
        elif isinstance(agent, ApiAgent):
            prompt_tokens = agent.estimate_tokens(prompt_text)
            completion_tokens = agent.estimate_tokens(content)
        else:
            prompt_tokens = len(prompt_text) // 4
            completion_tokens = len(content) // 4

        return ChatCompletionResponse(
            id=f"chatcmpl-{uuid.uuid4().hex[:24]}",
            object="chat.completion",
            created=int(time.time()),
            model=request.model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChatCompletionResponseMessage(
                        role="assistant",
                        content=content,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=UsageInfo(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )


def _drain_content_chunks(
    output_handler, completion_id: str, created: int, model: str, seen: Set[str]
) -> List[str]:
    """SSE content chunks for the events the output handler has queued so far.

    ``gaia_event`` names what a chunk's text is (``tool_usage``, ``final_answer``,
    ...), so a client can tell a status line from the answer; others ignore it.
    The types drained are added to *seen*.
    """
    if not (hasattr(output_handler, "has_events") and output_handler.has_events()):
        return []
    chunks = []
    for event in output_handler.get_events():
        event_type = event.get("type", "message")
        seen.add(event_type)
        if not output_handler.should_stream_as_content(event_type):
            if _api_debug_enabled():
                logger.debug(f"📝 Skipping event: {event_type}")
            continue
        content_text = output_handler.format_event_as_content(event)
        if not content_text:
            continue
        content_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "gaia_event": event_type,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": content_text},
                    "finish_reason": None,
                }
            ],
        }
        if _api_debug_enabled():
            logger.debug(
                "📤 Streaming event: %s -> %s (%d chars)",
                event_type,
                _REDACTED_LOG_VALUE,
                len(content_text),
            )
        chunks.append(f"data: {json.dumps(content_chunk)}\n\n")
    return chunks


async def create_sse_stream(agent, query: str, model: str) -> AsyncGenerator[str, None]:
    """
    Create Server-Sent Events stream for chat completion.

    This function processes the agent query in a thread pool (to avoid blocking)
    and streams agent progress events in real-time via the SSEOutputHandler.

    If the client disconnects, the agent is told to stop. If the agent raises,
    the stream ends with an ``{"error": ...}`` chunk and ``data: [DONE]``.

    Args:
        agent: Agent instance (with SSEOutputHandler)
        query: User query string
        model: Model ID

    Yields:
        SSE-formatted chunks with "data: " prefix

    Example output:
        data: {"id":"chatcmpl-123","object":"chat.completion.chunk",...}
        data: {"id":"chatcmpl-123","object":"chat.completion.chunk",...}
        data: [DONE]
    """
    # Debug logging - FIRST LINE to confirm generator starts
    if _api_debug_enabled():
        logger.debug("🎬 Generator started! Client is consuming the stream.")

    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    # First chunk with role
    first_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": ""},
                "finish_reason": None,
            }
        ],
    }
    if _api_debug_enabled():
        logger.debug(f"📤 Sending first chunk: {json.dumps(first_chunk)}")
    yield f"data: {json.dumps(first_chunk)}\n\n"

    # Debug logging
    if _api_debug_enabled():
        logger.debug("🔄 Starting agent query processing in thread pool...")

    # Process query in thread pool to avoid blocking event loop
    loop = asyncio.get_running_loop()

    # Get the SSEOutputHandler from the agent (try output_handler first, fall back to console)
    output_handler = getattr(agent, "output_handler", None) or getattr(
        agent, "console", None
    )

    cancel_event = threading.Event()
    agent._cancel_event = cancel_event
    task = None
    failed = False
    seen_events: Set[str] = set()

    try:
        # Start processing in background
        task = loop.run_in_executor(None, lambda: agent.process_query(query))

        # Stream events as they are generated
        while not task.done():
            for chunk in _drain_content_chunks(
                output_handler, completion_id, created, model, seen_events
            ):
                yield chunk

            # Small delay to avoid busy waiting
            await asyncio.sleep(0.1)

        # Get the final result
        result = await task

        for chunk in _drain_content_chunks(
            output_handler, completion_id, created, model, seen_events
        ):
            yield chunk

        # Some failures only return their explanation; without it the reply is empty.
        if (
            isinstance(result, dict)
            and result.get("status") == "failed"
            and result.get("result")
            and "final_answer" not in seen_events
        ):
            output_handler.print_final_answer(result["result"])
            for chunk in _drain_content_chunks(
                output_handler, completion_id, created, model, seen_events
            ):
                yield chunk

        # Debug logging: show what agent returned
        if _api_debug_enabled():
            logger.debug("=" * 80)
            logger.debug("📤 AGENT RESPONSE (STREAMING)")
            logger.debug("=" * 80)
            logger.debug(f"Result type: {type(result)}")
            logger.debug(
                "Result key count: %s",
                len(result.keys()) if isinstance(result, dict) else "N/A",
            )
            logger.debug(
                f"Status: {result.get('status') if isinstance(result, dict) else 'N/A'}"
            )
            logger.debug(
                f"Steps taken: {result.get('steps_taken') if isinstance(result, dict) else 'N/A'}"
            )
            result_length = (
                len(str(result.get("result", "")))
                if isinstance(result, dict)
                else len(str(result))
            )
            logger.debug(
                "Result preview: %s (%d chars)",
                _REDACTED_LOG_VALUE,
                result_length,
            )
            logger.debug("=" * 80)

    except Exception:  # noqa: BLE001 - report the failed stream in-band below
        logger.exception("Agent query processing failed")
        failed = True
    finally:
        # A client disconnect cancels this generator; the worker thread keeps
        # running unless told to stop.
        if task is not None and not task.done():
            logger.info("Stream %s ended early; stopping the agent", completion_id)
            cancel_event.set()
            if isinstance(agent, NativeApiAgent):
                agent.cancel()
            handler_cancelled = getattr(output_handler, "cancelled", None)
            if handler_cancelled is not None:
                handler_cancelled.set()
            _close_agent_when_done(task, agent)
        else:
            await _close_agent_now(agent)

    if failed:
        # Headers have already gone out. Keep local paths and URLs in the log.
        error_chunk = {
            "error": {
                "message": "The agent could not finish the reply. The gaia api server log has the cause.",
                "type": "server_error",
            }
        }
        yield f"data: {json.dumps(error_chunk)}\n\n"
        yield "data: [DONE]\n\n"
        return

    # Final chunk with finish_reason
    final_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    if _api_debug_enabled():
        logger.debug("📤 Sending final chunk with finish_reason=stop")
    yield f"data: {json.dumps(final_chunk)}\n\n"

    # Done marker
    if _api_debug_enabled():
        logger.debug("✅ SSE stream complete. Sending [DONE] marker.")
    yield "data: [DONE]\n\n"


# Sync, so sizing the window (which asks Lemonade) runs off the event loop.
@app.get("/v1/models")
def list_models() -> ModelListResponse:
    """
    List available models (OpenAI-compatible endpoint).

    Note: These are GAIA agents exposed as "models", not LLM models.
    Lemonade manages the actual LLM models underneath.

    Returns:
        ModelListResponse with list of available agent "models"

    Example:
        ```
        GET /v1/models
        {
            "object": "list",
            "data": [
                {
                    "id": "gaia",
                    "object": "model",
                    "created": 1234567890,
                    "owned_by": "amd-gaia"
                },
                ...
            ]
        }
        ```
    """
    return ModelListResponse(object="list", data=registry.list_models())


@app.get("/health")
async def health_check():
    """
    Report API and backing-service health.

    Returns:
        Overall status, service name, and component-level status

    Example:
        ```
        GET /health
        {
            "status": "ok",
            "service": "gaia-api",
            "components": {
                "api": {"status": "ready"},
                "llm": {
                    "status": "ready",
                    "backend": "lemonade",
                    "model": "Gemma-4-E4B-it-GGUF",
                    "url": "http://localhost:<port>/api/v1"
                }
            }
        }
        ```
    """
    llm = await _lemonade_health()
    return {
        "status": "ok" if llm["status"] == "ready" else "degraded",
        "service": "gaia-api",
        "components": {
            "api": {"status": "ready"},
            "llm": llm,
        },
    }


async def _lemonade_health():
    from gaia.llm.lemonade_client import (
        resolve_lemonade_api_key,
        resolve_lemonade_base_url,
    )

    base_url = resolve_lemonade_base_url().rstrip("/")
    if not base_url.endswith("/api/v1"):
        base_url = f"{base_url}/api/v1"

    component = {
        "status": "unavailable",
        "backend": "lemonade",
        "model": None,
        "url": base_url,
    }
    api_key = resolve_lemonade_api_key(base_url=base_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    try:
        async with httpx.AsyncClient(
            timeout=_LEMONADE_HEALTH_TIMEOUT_SECONDS,
            verify=await client_ssl_context(),
            mounts=direct_mounts(),
        ) as client:
            response = await client.get(f"{base_url}/health", headers=headers)
        response.raise_for_status()
    except httpx.HTTPStatusError:
        component["status"] = "error"
        return component
    except httpx.RequestError:
        return component

    try:
        payload = response.json()
    except ValueError:
        component["status"] = "error"
        return component

    if not isinstance(payload, dict) or payload.get("status") != "ok":
        component["status"] = "error"
        return component

    model = _loaded_llm_model(payload)
    if model is None:
        return component

    component["status"] = "ready"
    component["model"] = model
    return component


def _loaded_llm_model(payload):
    loaded = payload.get("all_models_loaded")
    if isinstance(loaded, list):
        model = next(
            (
                item.get("model_name") or item.get("checkpoint")
                for item in loaded
                if isinstance(item, dict) and item.get("type") in (None, "llm")
            ),
            None,
        )
        if model is not None:
            return model
    return payload.get("model_loaded")


# Agent /v1/<agent>/* surface (#2178 / V2-17, #2176): the /query loop streams
# through the always-on daemon relay (#2150); an agent's fixed-function routes
# relay buffered.
# Mounted after the OpenAI-compatible routes are declared; the router refuses the
# reserved chat/models ids at routing time, so it never shadows
# /v1/chat/completions or /v1/models (nor their 404/405). The API server stays a
# thin client — it forwards only the daemon client token, never a sidecar
# bearer. Gated by GAIA_API_KEY (§0.33).
app.include_router(build_agent_proxy_router())
