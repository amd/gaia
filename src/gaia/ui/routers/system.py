# Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""System and health-check endpoints for GAIA Agent UI."""

import asyncio
import json
import logging
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from gaia.llm.lemonade_client import (
    DEFAULT_CONTEXT_SIZE,
    UnknownUserModelError,
    _is_local_url,
    _model_ids_match,
    cloud_model_provider,
    lemonade_auth_headers,
    preinstalled_engine_recipe,
    pull_request_body,
    registered_model_ids,
    resolve_effective_ctx_size,
    resolve_lemonade_api_key,
    resolve_lemonade_base_url,
    runs_on_npu,
)
from gaia.llm.lemonade_manager import gpu_display_info, gpu_names
from gaia.llm.model_origin import model_place
from gaia.llm.model_server_info import entry_ctx_size
from gaia.this_pc import direct_mounts
from gaia.tls import client_ssl_context

from .. import security, warmup
from ..agent_loop import resolve_agent_mode
from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import (
    DownloadProgress,
    ExperimentalBackendsRequest,
    GpuDriverStatus,
    InitTaskInfo,
    ModelServerBackendRequest,
    ModelServerInfo,
    ModelStatus,
    RunningAnswer,
    RunningIndexJob,
    SettingsResponse,
    SettingsUpdateRequest,
    SystemStatus,
    UnloadModelResponse,
    WarmUpStatus,
    WireModel,
    WorkInProgress,
)
from ..run_manager import run_manager

# "autonomous" is intentionally absent: its observation cycle is unimplemented
# (#2005) and accepting it would silently behave as "goal_driven".
_VALID_AGENT_MODES = {"manual", "goal_driven"}

logger = logging.getLogger(__name__)

# Hold references to background tasks to prevent GC
_background_tasks: set[asyncio.Task] = set()

router = APIRouter(tags=["system"])


def _default_model_name() -> str:
    """The model this machine runs: config ``default_model`` (which ``gaia init``
    sets from the hardware), else Gemma — what agents resolve to as well."""
    from gaia.llm.lemonade_client import resolve_default_chat_model

    return resolve_default_chat_model()


def _norm_model_id(model_id: str) -> str:
    """Lemonade lists a ``user.X`` model as ``X``; compare without the prefix."""
    lowered = (model_id or "").lower()
    return lowered[len("user.") :] if lowered.startswith("user.") else lowered


# Minimum context window (tokens) needed for reliable agent operation.
# Sourced from ``gaia.llm.lemonade_client`` to keep the GAIA-wide ctx
# requirement in a single module (see that module's ``DEFAULT_CONTEXT_SIZE``).
_MIN_CONTEXT_SIZE = DEFAULT_CONTEXT_SIZE


async def _pull_body(model_name: str) -> Dict[str, Any]:
    """``pull_request_body``, asking Lemonade about a ``user.`` id GAIA didn't add.

    Raises ``RuntimeError`` when the model list can't be read, and whatever
    ``pull_request_body`` raises when the model can't be pulled.
    """
    try:
        return pull_request_body(model_name)
    except UnknownUserModelError:
        pass  # Lemonade may list it by name; ask it before refusing.
    import httpx  # pylint: disable=import-outside-toplevel

    base_url = resolve_lemonade_base_url()
    headers = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))
    try:
        async with httpx.AsyncClient(
            timeout=10.0, verify=await client_ssl_context(), mounts=direct_mounts()
        ) as client:
            resp = await client.get(
                f"{base_url}/models", params={"show_all": "true"}, headers=headers
            )
            resp.raise_for_status()
            registered = registered_model_ids(resp.json())
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(
            f"Can't download '{model_name}': the local model server didn't "
            f"say whether it has this model ({exc}). Try again in a moment."
        ) from exc
    return pull_request_body(model_name, registered=registered)


# ── Download progress tracking ──────────────────────────────────────────────
#
# Lemonade's ``POST /v1/pull`` with ``stream=true`` emits SSE events:
#
#     event: progress
#     data: {"bytes_downloaded":N, "bytes_previously_downloaded":M,
#            "bytes_total":T, "file":"foo.gguf", "file_index":i,
#            "percent":p, "total_download_size":T_total, "total_files":n}
#     event: complete
#     data: {...}
#     event: error
#     data: {"error":"..."}
#
# We hold one open streaming POST per active download and stash the latest
# event in ``_download_progress`` so the frontend's existing
# ``/api/system/status`` poll loop picks it up — no second polling channel
# needed and no SSE pass-through endpoint to maintain.
#
# Why an in-memory dict instead of a per-request channel: there's only one
# UI per server, downloads are slow (minutes), and the cost of one keyed
# lookup per status poll is negligible. If we ever need to surface progress
# to multiple distinct clients we can swap this for a fan-out without
# touching callers.
_download_progress: Dict[str, Dict[str, Any]] = {}
_download_progress_lock = threading.Lock()
# A completed entry lingers this long so a poll can see 100%; a failed one
# stays until the next pull of that model, because Settings may already be
# closed and no poll was running when the failure arrived.
_DOWNLOAD_PROGRESS_TTL = 30.0


def _set_download_progress(model_name: str, payload: Dict[str, Any]) -> None:
    with _download_progress_lock:
        # Reinsert so the map is ordered oldest to newest; the status surface
        # takes the newest when no download belongs to the chat's model.
        _download_progress.pop(model_name, None)
        _download_progress[model_name] = payload


def _get_download_progress(model_name: str) -> Optional[Dict[str, Any]]:
    """Return a copy of the latest progress dict, or None.

    A pull registers a custom model as ``user.X`` and Lemonade then lists it as
    ``X``, so either name finds the download.
    """
    with _download_progress_lock:
        entry = _download_progress.get(model_name) or next(
            (
                v
                for k, v in _download_progress.items()
                if _model_ids_match(k, model_name)
            ),
            None,
        )
        return dict(entry) if entry else None


async def _evict_progress_after_ttl(model_name: str) -> None:
    """Retire a finished entry so a completed download doesn't linger.

    A failed entry stays until the next pull of that model replaces it: the
    failure has to outlive Settings closing and a hidden window's stopped poll,
    and a retry then overwrites it with a fresh ``starting``. Only ``complete``
    is retired, so an old eviction or a cancelled one can never erase a live
    retry's progress.
    """
    try:
        await asyncio.sleep(_DOWNLOAD_PROGRESS_TTL)
    finally:
        with _download_progress_lock:
            entry = _download_progress.get(model_name)
            if entry and entry.get("state") == "complete":
                _download_progress.pop(model_name, None)


def _surface_download_progress(
    target_model: Optional[str],
) -> Optional[Dict[str, Any]]:
    """The pull the app chrome should show: one in flight, else a failure.

    A download started from Settings is for a model the chat may not be using,
    so looking only at ``target_model`` hides it and its failure. Prefer the
    chat's own pull, then the most recent other one. A completed entry has
    nothing to show; the model list carries that state.
    """
    with _download_progress_lock:
        entries = list(_download_progress.items())
    for states in (("starting", "downloading"), ("error",)):
        candidates = [
            (name, entry) for name, entry in entries if entry.get("state") in states
        ]
        if not candidates:
            continue
        if target_model:
            for name, entry in reversed(candidates):
                if _model_ids_match(name, target_model):
                    return dict(entry)
        return dict(candidates[-1][1])
    return None


def _parse_pull_event_block(block: str) -> Optional[Dict[str, Any]]:
    """Convert one ``event:/data:`` block from Lemonade's pull stream into
    ``{"event": <name>, "data": <parsed-json>}``.

    Lemonade sends ``event: <name>`` then ``data: <json>`` then a blank
    line.  Any malformed lines are skipped — pull streams are best-effort
    and a single garbled block shouldn't tank the whole UI.
    """
    event_name: Optional[str] = None
    data_payload: Optional[Dict[str, Any]] = None
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            try:
                data_payload = json.loads(line.split(":", 1)[1].strip())
            except json.JSONDecodeError:
                continue
    if event_name is None:
        return None
    return {"event": event_name, "data": data_payload or {}}


async def _auto_load_after_download(model_name: str) -> None:
    """Issue a Lemonade ``/v1/load`` for ``model_name`` at the window chat uses.

    Called from ``_stream_lemonade_pull`` only when the requester opts in
    with ``load_after``. The window is ``resolve_ctx_size(model_name)``, the
    one the chat pre-flight asks for, so the first chat doesn't reload it.

    Skipped while a chat is answering, so a download never cuts an answer
    off. A failed load is logged and shows in ``/api/system/status``.
    """
    logger.info("Auto-load after download: %s", model_name)
    # A chat answering on another model keeps it: the new one loads next turn.
    if _chats_answering():
        logger.info("Auto-load of %s skipped: a chat is answering", model_name)
        return
    await asyncio.to_thread(
        _load_through_the_slot, model_name, None, f"Auto-load {model_name}"
    )


def _install_npu_backend(model_name: str) -> None:
    from gaia.llm.lemonade_client import LemonadeClient

    LemonadeClient(verbose=False).ensure_npu_backend(model_name)


def _install_engine_backend(model_name: str) -> None:
    from gaia.llm.lemonade_client import LemonadeClient

    LemonadeClient(verbose=False).ensure_engine_backend(model_name)


def _interrupted_reason(exc: BaseException) -> str:
    """A readable reason when the transport's own message is empty.

    A dropped stream often raises ``ReadError`` or ``RemoteProtocolError``
    with no text, which used to render as ``Download stream interrupted: ``.
    """
    detail = str(exc).strip()
    if detail:
        return detail
    if type(exc).__name__ in {"ReadError", "RemoteProtocolError", "ConnectError"}:
        return "the connection to the model server closed"
    return type(exc).__name__


async def _stream_lemonade_pull(
    model_name: str, force: bool, load_after: bool = False
) -> None:
    """Issue ``POST /v1/pull?stream=true`` and feed the SSE event stream
    into ``_download_progress[model_name]``.

    Handles three terminal cases (success, server error, connection
    blowup) and always leaves the entry in a state the frontend can
    interpret; an unhandled exception that left ``state="downloading"``
    would peg the UI's spinner forever.
    """
    import httpx  # pylint: disable=import-outside-toplevel

    base_url = resolve_lemonade_base_url()
    starting = {
        "state": "starting",
        "model_name": model_name,
        "percent": 0,
        "file": None,
        "file_index": 0,
        "total_files": 0,
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "message": None,
    }
    # Track files we've already finished so the running ``downloaded_bytes``
    # advances monotonically across the multi-file pull. Lemonade's progress
    # events carry per-file counters; we synthesise an overall counter by
    # adding each file's ``bytes_total`` once it transitions away.
    completed_bytes_total = 0
    last_file: Optional[str] = None
    last_bytes_total = 0

    # Connect timeout 10 s (network quirks); read timeout disabled because the
    # download itself can take many minutes between progress events on a slow
    # link, and we'd rather hold open than wrongly bail.
    client_timeout = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
    headers = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))
    from gaia.llm.lemonade_client import LemonadeClientError

    try:
        try:
            payload = await _pull_body(model_name)
        except (RuntimeError, ValueError) as exc:
            _set_download_progress(
                model_name,
                {**starting, "state": "error", "message": str(exc)},
            )
            logger.error("Pull refused for %s: %s", model_name, exc)
            return
        payload["stream"] = True
        if force:
            payload["force"] = True

        _set_download_progress(model_name, starting)
        logger.info("Pull stream starting: %s (force=%s)", model_name, force)
        if runs_on_npu(model_name):
            # A first install downloads a release and can take minutes.
            _set_download_progress(
                model_name,
                {**starting, "message": "Getting the NPU backend ready…"},
            )
            await asyncio.to_thread(_install_npu_backend, model_name)
        elif engine := preinstalled_engine_recipe(model_name):
            _set_download_progress(
                model_name,
                {**starting, "message": f"Getting the {engine} backend ready…"},
            )
            await asyncio.to_thread(_install_engine_backend, model_name)
        async with httpx.AsyncClient(
            timeout=client_timeout,
            verify=await client_ssl_context(),
            mounts=direct_mounts(),
        ) as client:
            async with client.stream(
                "POST", f"{base_url}/pull", json=payload, headers=headers
            ) as resp:
                # 401 must be handled BEFORE the generic non-200 branch —
                # response body could carry a reflected Authorization header
                # from a misconfigured reverse proxy, leaking the key into
                # the SSE progress channel and the server log. Matches the
                # pattern used at the five LemonadeClient chokepoints.
                if resp.status_code == 401:
                    _set_download_progress(
                        model_name,
                        {
                            "state": "error",
                            "model_name": model_name,
                            "percent": 0,
                            "file": None,
                            "file_index": 0,
                            "total_files": 0,
                            "downloaded_bytes": 0,
                            "total_bytes": 0,
                            "message": (
                                "Lemonade /pull returned 401 Unauthorized. "
                                "Verify LEMONADE_API_KEY is correct."
                            ),
                        },
                    )
                    logger.error("Pull stream HTTP 401 for %s", model_name)
                    return

                if resp.status_code != 200:
                    body = await resp.aread()
                    snippet = body.decode("utf-8", errors="replace")[:300]
                    _set_download_progress(
                        model_name,
                        {
                            "state": "error",
                            "model_name": model_name,
                            "percent": 0,
                            "file": None,
                            "file_index": 0,
                            "total_files": 0,
                            "downloaded_bytes": 0,
                            "total_bytes": 0,
                            "message": (
                                f"Lemonade /pull returned {resp.status_code}: {snippet}"
                            ),
                        },
                    )
                    logger.error(
                        "Pull stream HTTP %d for %s: %s",
                        resp.status_code,
                        model_name,
                        snippet,
                    )
                    return

                buffer = ""
                async for chunk in resp.aiter_text():
                    buffer += chunk
                    # SSE blocks are separated by a blank line.
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        parsed = _parse_pull_event_block(block)
                        if parsed is None:
                            continue
                        ev = parsed["event"]
                        data = parsed["data"]

                        if ev == "progress":
                            file_name = data.get("file") or ""
                            current_bytes = int(data.get("bytes_downloaded") or 0)
                            file_total = int(data.get("bytes_total") or 0)
                            total_size = int(data.get("total_download_size") or 0)

                            # When the file changes, the previous file's full
                            # ``bytes_total`` becomes part of the cumulative
                            # downloaded count. Using the last seen total
                            # (rather than the new event's reported total)
                            # avoids underflow when files have skipped bytes.
                            if last_file is not None and file_name != last_file:
                                completed_bytes_total += last_bytes_total

                            last_file = file_name
                            last_bytes_total = file_total

                            overall_bytes = completed_bytes_total + current_bytes
                            overall_percent = (
                                int(min(100, overall_bytes * 100 / total_size))
                                if total_size > 0
                                else int(data.get("percent") or 0)
                            )

                            _set_download_progress(
                                model_name,
                                {
                                    "state": "downloading",
                                    "model_name": model_name,
                                    "percent": overall_percent,
                                    "file": file_name,
                                    "file_index": int(data.get("file_index") or 0),
                                    "total_files": int(data.get("total_files") or 0),
                                    "downloaded_bytes": overall_bytes,
                                    "total_bytes": total_size,
                                    "message": None,
                                },
                            )
                        elif ev == "complete":
                            _set_download_progress(
                                model_name,
                                {
                                    "state": "complete",
                                    "model_name": model_name,
                                    "percent": 100,
                                    "file": None,
                                    "file_index": int(data.get("file_index") or 0),
                                    "total_files": int(data.get("total_files") or 0),
                                    "downloaded_bytes": completed_bytes_total
                                    + last_bytes_total,
                                    "total_bytes": completed_bytes_total
                                    + last_bytes_total,
                                    "message": None,
                                },
                            )
                            logger.info("Pull stream complete: %s", model_name)
                            if load_after:
                                # The missing-model banner opts in because
                                # there is no active model for the pull to
                                # displace. Settings downloads deliberately
                                # leave the current model untouched until the
                                # user chooses it.
                                load_task = asyncio.create_task(
                                    _auto_load_after_download(payload["model_name"])
                                )
                                _background_tasks.add(load_task)
                                load_task.add_done_callback(_background_tasks.discard)
                        elif ev == "error":
                            err_msg = (
                                data.get("error")
                                or data.get("message")
                                or "Download failed"
                            )
                            _set_download_progress(
                                model_name,
                                {
                                    "state": "error",
                                    "model_name": model_name,
                                    "percent": 0,
                                    "file": None,
                                    "file_index": 0,
                                    "total_files": 0,
                                    "downloaded_bytes": 0,
                                    "total_bytes": 0,
                                    "message": err_msg,
                                },
                            )
                            logger.error(
                                "Pull stream error for %s: %s", model_name, err_msg
                            )
                # Only "complete" retires, so a stream that just ends must not
                # leave the download showing as running forever.
                current = _get_download_progress(model_name)
                if current and current.get("state") in ("starting", "downloading"):
                    logger.error("Pull stream ended early for %s", model_name)
                    _set_download_progress(
                        model_name,
                        {
                            **current,
                            "state": "error",
                            "message": (
                                "Download stream interrupted: the model server "
                                "ended the download before it finished"
                            ),
                        },
                    )
    except LemonadeClientError as exc:
        logger.error("Backend not ready for %s: %s", model_name, exc)
        _set_download_progress(
            model_name,
            {
                "state": "error",
                "model_name": model_name,
                "percent": 0,
                "file": None,
                "file_index": 0,
                "total_files": 0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "message": str(exc),
            },
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.error("Pull stream blew up for %s: %s", model_name, exc, exc_info=True)
        _set_download_progress(
            model_name,
            {
                "state": "error",
                "model_name": model_name,
                "percent": 0,
                "file": None,
                "file_index": 0,
                "total_files": 0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "message": f"Download stream interrupted: {_interrupted_reason(exc)}",
            },
        )
    finally:
        # Schedule TTL-bounded eviction so the next download (potentially with
        # the same model_name on retry) starts from a clean ``starting`` state.
        evict_task = asyncio.create_task(_evict_progress_after_ttl(model_name))
        _background_tasks.add(evict_task)
        evict_task.add_done_callback(_background_tasks.discard)


# Last message logged per probe; the UI polls status, so repeats log at debug.
_last_probe_warning: Dict[str, str] = {}


def _probe_failed(status: SystemStatus, probe: str, message: str) -> None:
    """Record a status probe that could not run, so the UI can show it."""
    if _last_probe_warning.get(probe) != message:
        _last_probe_warning[probe] = message
        logger.warning("system status: %s", message)
    else:
        logger.debug("system status: %s", message)
    status.probe_warnings.append(message)


def _probe_ok(probe: str) -> None:
    """Re-arm the warning, so a failure that returns after recovery warns again."""
    _last_probe_warning.pop(probe, None)


def _catalog_entries(body: Any) -> List[Dict[str, Any]]:
    """The model entries of a Lemonade ``/models`` answer.

    Raises:
        ValueError: The answer is not a list of model objects.
    """
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or not all(isinstance(m, dict) for m in data):
        raise ValueError(
            "Lemonade's model list came back in an unexpected shape (it answers, "
            "but not with a list of models). Check that the model server URL in "
            "Settings > Advanced > Model server points at Lemonade."
        )
    return data


def _loaded_chat_entry(
    health: Dict[str, Any],
    loaded: List[Dict[str, Any]],
    expected: Optional[str],
) -> Optional[Dict[str, Any]]:
    """The loaded chat model: the expected one, else the root's, else the first.

    The root ``model_loaded`` names the most recent load, which on a shared
    server is often a speech or embedding model; those never count.
    """
    from gaia.llm.model_server_info import is_chat_model_entry

    chat = [m for m in loaded if is_chat_model_entry(m)]
    for wanted in (expected, health.get("model_loaded")):
        if not wanted:
            continue
        for m in chat:
            if _norm_model_id(m.get("model_name") or "") == _norm_model_id(wanted):
                return m
    return chat[0] if chat else None


# Most the Lemonade probes in /api/system/status may take together.
_STATUS_PROBE_BUDGET_S = 20.0

# Addresses a model server answered at since this backend started.
_answered_urls: set = set()

# The daemon start of GAIA's own stopped server that a status poll asked for.
_own_server_restart: Optional[threading.Thread] = None
_own_server_restart_failed_at: Optional[float] = None
# How long a failed start waits before a poll asks again.
_OWN_SERVER_RESTART_RETRY_S = 30.0


def _gaia_lemonade_is_stopped() -> bool:
    """True when this install runs GAIA's own server and it is not running.

    Its address is then not probed: only its recorded, running server is it.
    """
    from gaia.llm.lemonade_client import running_embedded_lemonade_url
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    return gaia_runs_lemonade() and running_embedded_lemonade_url() is None


def _restart_gaia_lemonade() -> None:
    """Have the daemon start GAIA's own server again, one start at a time."""
    global _own_server_restart
    if _own_server_restart is not None and _own_server_restart.is_alive():
        return
    failed_at = _own_server_restart_failed_at
    if (
        failed_at is not None
        and time.monotonic() - failed_at < _OWN_SERVER_RESTART_RETRY_S
    ):
        return

    def _start() -> None:
        global _own_server_restart_failed_at
        from gaia.daemon.errors import DaemonError
        from gaia.llm.lemonade_manager import LemonadeManager

        try:
            LemonadeManager.start_embedded_if_stopped()
        except DaemonError as exc:
            _own_server_restart_failed_at = time.monotonic()
            logger.warning("Could not restart GAIA's model server: %s", exc)
        except Exception:
            _own_server_restart_failed_at = time.monotonic()
            raise
        else:
            _own_server_restart_failed_at = None

    logger.warning("GAIA's model server has stopped; asking the daemon to start it")
    _own_server_restart = threading.Thread(
        target=_start, name="gaia-lemonade-restart", daemon=True
    )
    _own_server_restart.start()


def _gpu_driver_status(system_info) -> Optional[GpuDriverStatus]:
    """The GPU-driver report; None when the config or the test override is
    unreadable (``config_error`` and the log say which)."""
    from gaia.config import GaiaConfigError
    from gaia.llm.gpu_drivers import DriverVersionError, current_driver_report

    try:
        return GpuDriverStatus(**current_driver_report(system_info).to_json())
    except (GaiaConfigError, DriverVersionError) as exc:
        logger.warning("system status: GPU driver check skipped: %s", exc)
        return None


def _set_vulkan_coopmat(value: str) -> None:
    """Save ``vulkan_coopmat`` and restart GAIA's server if that changes it."""
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.llm.gpu_drivers import apply_vulkan_coopmat
    from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

    try:
        GaiaConfig.save_key("vulkan_coopmat", value)
        restarted = apply_vulkan_coopmat()
    except (GaiaConfigError, EmbeddedLemonadeError) as e:
        raise HTTPException(
            status_code=500,
            detail=f"The GPU setting was not applied: {e}",
        ) from e
    logger.info("vulkan_coopmat set to %s (server restarted: %s)", value, restarted)


@router.get("/api/system/status", response_model=SystemStatus)
async def system_status(request: Request, db: ChatDatabase = Depends(get_db)):
    """Check system readiness (Lemonade, models, disk space)."""
    from gaia.config import GaiaConfigError
    from gaia.installer.model_choice import download_size_gb
    from gaia.llm.lemonade_choice import LemonadeChoiceError

    # The config names the Lemonade server, so a broken one is reported, not raised.
    config_errors = (GaiaConfigError, LemonadeChoiceError)
    try:
        status = SystemStatus()
    except config_errors as exc:
        logger.warning("system status: %s", exc)
        status = SystemStatus(lemonade_url=None, config_error=str(exc))
    status.warm_up = WarmUpStatus(**warmup.warm_up_status())
    if db.db_path != ":memory:":
        status.data_dir = str(Path(db.db_path).parent)

    # Resolve how to start Lemonade on THIS host once, here, so every surface
    # renders the same answer. Never fatal: a banner losing its hint is far
    # better than the status endpoint failing.
    try:
        from gaia.llm.lemonade_launcher import (
            NOT_INSTALLED_START_HINT,
            describe_chosen_server_hint,
            describe_start_hint,
            gaia_runs_lemonade,
        )

        # GAIA starts its own server by itself; the app has nothing to tell
        # the user to run, so its own "it starts on its own" line shows.
        if not gaia_runs_lemonade():
            # Resolve WITH the required ctx so the rendered command carries it;
            # callers must print it verbatim, never append their own flag.
            hint = describe_start_hint(_MIN_CONTEXT_SIZE)
            status.start_instruction = hint.instruction
            status.start_command = hint.command
            status.start_hint_key = hint.key
            status.start_hint_params = dict(hint.params)
            status_url = resolve_lemonade_base_url()
            # A server that answered here before is installed, just stopped.
            if (
                hint.instruction == NOT_INSTALLED_START_HINT
                and status_url in _answered_urls
            ):
                chosen_hint = describe_chosen_server_hint(status_url)
                status.start_instruction = chosen_hint.instruction
                status.start_command = None
                status.start_hint_key = chosen_hint.key
                status.start_hint_params = dict(chosen_hint.params)
    except Exception as exc:  # noqa: BLE001
        logger.warning("system status: could not resolve the start hint: %s", exc)

    # Resolved outside the probe below: its catch-all would report a corrupt
    # config as "Lemonade not running".
    default_model: Optional[str]
    try:
        default_model = _default_model_name()
    except GaiaConfigError as exc:
        # The model is unknown until the config is fixed; the UI shows config_error.
        logger.warning("system status: %s", exc)
        status.config_error = str(exc)
        default_model = None
    # Always named, not only once a model is loaded: the UI's load and download
    # actions target this. None only when an unreadable config hides it.
    status.default_model_name = db.get_setting("custom_model") or default_model
    from .._chat_helpers import _ui_cloud_provider

    status.default_model_is_cloud = bool(_ui_cloud_provider(status.default_model_name))

    # Check Lemonade Server. Each call has a generous timeout (the health
    # check 10 s: a busy LLM answers it slowly); _STATUS_PROBE_BUDGET_S
    # bounds them all together.
    import httpx

    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    # The /system-info body, when the probe read one; the driver check reuses it.
    system_info: list = []

    async def _probe_lemonade() -> None:
        # Failures of the supplementary probes below: transport, bad JSON, or
        # an unexpected payload shape.
        probe_errors = (httpx.HTTPError, ValueError, TypeError, AttributeError)

        if _gaia_lemonade_is_stopped():
            _restart_gaia_lemonade()
            raise httpx.ConnectError("GAIA's own model server is not running")

        async with httpx.AsyncClient(
            timeout=10.0, verify=await client_ssl_context(), mounts=direct_mounts()
        ) as client:
            base_url = resolve_lemonade_base_url()
            _auth = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))

            # Use /health endpoint to get the actually loaded model
            # (not /models which returns the full catalog of available models)
            health_resp = await client.get(f"{base_url}/health", headers=_auth)
            if health_resp.status_code == 200:
                status.lemonade_running = True
                _answered_urls.add(base_url)
                health_data = health_resp.json()
                status.lemonade_version = health_data.get("version")
                loaded_models = [
                    m
                    for m in health_data.get("all_models_loaded") or []
                    if isinstance(m, dict)
                ]
                if any(m.get("type") == "embedding" for m in loaded_models):
                    status.embedding_model_loaded = True
                chat_entry = _loaded_chat_entry(
                    health_data, loaded_models, status.default_model_name
                )
                if chat_entry is not None:
                    status.model_loaded = chat_entry.get("model_name") or None
                    status.model_device = chat_entry.get("device")
                    # recipe_options.ctx_size is a config echo, not a
                    # measurement: clamp it to the model's real window (#2992).
                    # A reported 0 stays 0: "not measured yet" (#2400).
                    ctx = entry_ctx_size(chat_entry) or (
                        chat_entry.get("recipe_options") or {}
                    ).get("ctx_size")
                    # A cloud entry's ctx_size is a 4096 placeholder, not
                    # the provider's window: leave it unknown, never "too small".
                    if chat_entry.get("recipe") == "cloud":
                        ctx = None
                    if ctx is not None:
                        status.model_context_size = resolve_effective_ctx_size(
                            ctx, chat_entry.get("max_context_window")
                        )

                # Catalog for size and labels; its ctx_size is the saved option,
                # not the loaded window.
                model_list_malformed = False
                try:
                    models_resp = await client.get(f"{base_url}/models", headers=_auth)
                    if models_resp.status_code == 200:
                        for m in _catalog_entries(models_resp.json()):
                            if m.get("id") == status.model_loaded:
                                status.model_size_gb = download_size_gb(
                                    status.model_loaded, m.get("size")
                                )
                                status.model_labels = m.get("labels")
                            if "embed" in (m.get("id") or "").lower():
                                status.embedding_model_loaded = True
                        _probe_ok("models")
                    else:
                        _probe_failed(
                            status,
                            "models",
                            "Could not read Lemonade's model list: it returned "
                            f"HTTP {models_resp.status_code}.",
                        )
                except probe_errors as exc:
                    model_list_malformed = isinstance(exc, ValueError)
                    _probe_failed(
                        status, "models", f"Could not read Lemonade's model list: {exc}"
                    )

                # Validate that the loaded model matches what GAIA Chat (or any
                # registered agent) expects. A custom_model override wins over
                # everything; otherwise the loaded model is "expected" if it
                # matches the baseline default *or* any registered agent's
                # preferred model list. This stops Gaia Lite's 4B (or any other
                # non-default agent model) from tripping a "Wrong model" banner.
                # With the expected model unknown (config_error) neither check runs.
                if status.model_loaded and status.default_model_name:
                    custom_model = db.get_setting("custom_model")
                    loaded_lower = _norm_model_id(status.model_loaded)
                    if custom_model:
                        status.expected_model_loaded = loaded_lower == _norm_model_id(
                            custom_model
                        )
                    else:
                        acceptable = {_norm_model_id(default_model)}
                        registry = getattr(request.app.state, "agent_registry", None)
                        if registry is not None:
                            for reg in registry.list():
                                for m in reg.models:
                                    if m:
                                        acceptable.add(_norm_model_id(m))
                        status.expected_model_loaded = loaded_lower in acceptable
                    # Surface the actual expected name in the response so the
                    # frontend can name it precisely in the warning banner.
                    status.default_model_name = custom_model or default_model

                # When the expected model isn't loaded, check if it is downloaded.
                # Respects the custom_model override.
                # Uses show_all=true to see models that are in the catalog but not
                # yet pulled to disk. A list already named malformed above
                # would only warn twice.
                expected_missing = (
                    not status.model_loaded or not status.expected_model_loaded
                )
                if (
                    expected_missing
                    and status.default_model_name
                    and not status.default_model_is_cloud
                    and not model_list_malformed
                ):
                    _target = status.default_model_name
                    try:
                        catalog_resp = await client.get(
                            f"{base_url}/models",
                            params={"show_all": "true"},
                            timeout=5.0,
                            headers=_auth,
                        )
                        if catalog_resp.status_code != 200:
                            _probe_failed(
                                status,
                                "catalog",
                                f"Could not check whether {_target} is downloaded: "
                                f"Lemonade's model catalog returned HTTP "
                                f"{catalog_resp.status_code}.",
                            )
                        else:
                            default_lower = _norm_model_id(_target)
                            for m in _catalog_entries(catalog_resp.json()):
                                if _norm_model_id(m.get("id") or "") == default_lower:
                                    status.model_downloaded = m.get("downloaded", False)
                                    # Capture the catalog size so the
                                    # "not downloaded" banner can show an
                                    # accurate hint instead of a hard-coded
                                    # number that drifts with model changes.
                                    status.default_model_size_gb = download_size_gb(
                                        _target, m.get("size")
                                    )
                                    break
                            # Not in the catalog → not downloaded, unless it may
                            # be a cloud model whose provider is gone.
                            if status.model_downloaded is None and model_place(_target):
                                status.model_downloaded = False
                            _probe_ok("catalog")
                    except probe_errors as exc:
                        _probe_failed(
                            status,
                            "catalog",
                            f"Could not check whether {_target} is downloaded: {exc}",
                        )

                # Validate context size sufficiency only when we have a real,
                # positive reading. A ctx of 0 means "not yet measured" —
                # Lemonade reports 0/absent until the model's real context is
                # populated — so treat it as unknown and keep the safe default
                # (don't warn) rather than firing a false "too small" alarm on
                # load. Once a genuine ctx arrives, the next poll re-evaluates.
                # Another model's window says nothing about chat: indexing loads
                # a small vision model, and chat reloads its own at the right size.
                if status.model_context_size and status.expected_model_loaded:
                    status.context_size_sufficient = (
                        status.model_context_size >= _MIN_CONTEXT_SIZE
                    )
                    logger.debug(
                        "Context size: %d tokens (required: %d, sufficient: %s)",
                        status.model_context_size,
                        _MIN_CONTEXT_SIZE,
                        status.context_size_sufficient,
                    )

                # Fetch last inference stats (short timeout — supplementary info)
                try:
                    stats_resp = await client.get(
                        f"{base_url}/stats", timeout=3.0, headers=_auth
                    )
                    if stats_resp.status_code == 200:
                        stats_data = stats_resp.json()
                        tps = stats_data.get("tokens_per_second")
                        if tps:
                            status.tokens_per_second = round(tps, 1)
                        ttft = stats_data.get("time_to_first_token")
                        if ttft:
                            status.time_to_first_token = round(ttft, 3)
                        _probe_ok("stats")
                    else:
                        _probe_failed(
                            status,
                            "stats",
                            "Could not read inference stats: Lemonade returned "
                            f"HTTP {stats_resp.status_code}.",
                        )
                except probe_errors as exc:
                    _probe_failed(
                        status, "stats", f"Could not read inference stats: {exc}"
                    )

                # GPU/NPU/device info. Shared with chat turns: this poll must not
                # queue requests of its own on a Lemonade slow to answer them.
                try:
                    hardware = await asyncio.to_thread(
                        LemonadeClient(verbose=False).get_hardware_info, first_wait=3.0
                    )
                    system_info.append(hardware)
                    devices = hardware.get("devices", {})
                    # Build detected_devices list for multi-device support
                    # (#1220). CPU and GPU are always available — llamacpp
                    # works on both via cpu/vulkan backends. NPU requires
                    # explicit hardware detection.
                    detected = ["cpu", "gpu"]
                    status.gpu_name, status.gpu_vram_gb = gpu_display_info(devices)
                    status.gpu_names = gpu_names(devices)
                    for key, dev in devices.items():
                        if "npu" in key.lower() and isinstance(dev, dict):
                            if dev.get("available"):
                                detected.append("npu")
                    status.detected_devices = detected
                    _probe_ok("devices")
                except (*probe_errors, LemonadeClientError) as exc:
                    _probe_failed(
                        status, "devices", f"Could not read device info: {exc}"
                    )
            else:
                # Fall back to /models if /health isn't available
                resp = await client.get(f"{base_url}/models", headers=_auth)
                if resp.status_code == 200:
                    status.lemonade_running = True
                    data = resp.json()
                    models = data.get("data", [])
                    if models:
                        status.model_loaded = models[0].get("id", "unknown")
                    for m in models:
                        if "embed" in m.get("id", "").lower():
                            status.embedding_model_loaded = True
                            break
                else:
                    status.lemonade_error = "Lemonade health query failed"

    # The probes run one after another, each with its own timeout; this
    # bounds them together so the endpoint always answers.
    try:
        await asyncio.wait_for(_probe_lemonade(), _STATUS_PROBE_BUDGET_S)
        status.lemonade_probe = "ok" if status.lemonade_running else "error"
        if status.lemonade_running:
            _probe_ok("lemonade")
    except asyncio.TimeoutError:
        if status.lemonade_running:
            # Health answered; only the extra probes ran out of time.
            status.lemonade_probe = "ok"
            _probe_failed(
                status,
                "lemonade",
                f"Some model-server details took over {_STATUS_PROBE_BUDGET_S:g} s "
                "and were skipped",
            )
        else:
            logger.warning(
                "system status: Lemonade did not answer within %gs",
                _STATUS_PROBE_BUDGET_S,
            )
            status.lemonade_probe = "timed_out"
            status.lemonade_error = (
                f"Lemonade did not answer within {_STATUS_PROBE_BUDGET_S:g} s; "
                "it may be busy loading a model."
            )
    except httpx.ConnectError as exc:
        # Refused: nothing is listening, a confirmed outage, so keep the
        # actionable "not responding" banner rather than an ambiguous probe.
        logger.debug("system status: Lemonade is not running: %s", exc)
        status.lemonade_running = False
        status.lemonade_probe = "down"
    except httpx.ConnectTimeout as exc:
        status.lemonade_running = False
        if _is_local_url(resolve_lemonade_base_url()):
            # A local server that is up but not accepting (full backlog,
            # wedged) times out the same way; say busy, never "start it".
            logger.warning("system status: local Lemonade is not accepting: %s", exc)
            status.lemonade_probe = "timed_out"
            status.lemonade_error = "Lemonade is not accepting connections right now"
        else:
            logger.debug("system status: remote Lemonade is not reachable: %s", exc)
            status.lemonade_probe = "down"
    except httpx.TimeoutException as exc:
        # Connected, then no answer in time: busy, not down.
        logger.warning("system status: Lemonade did not answer in time: %s", exc)
        status.lemonade_running = False
        status.lemonade_probe = "timed_out"
        status.lemonade_error = "Lemonade did not answer in time"
    except config_errors as exc:
        # Which server to probe is unknown until the config is fixed.
        status.config_error = str(exc)
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("system status: Lemonade health query failed: %s", exc)
        status.lemonade_running = False
        status.lemonade_probe = "error"
        status.lemonade_error = "Lemonade health query failed"

    status.gpu_driver = await asyncio.to_thread(
        _gpu_driver_status, system_info[-1] if system_info else None
    )

    # Active profile from persistent config (#1220)
    # GaiaConfigError already imported above, in this same function.
    from gaia.config import GaiaConfig

    try:
        status.active_profile = GaiaConfig.load().profile
    except GaiaConfigError as exc:
        logger.warning("system status: %s", exc)
        status.config_error = str(exc)

    # The last Settings or post-download load, if it failed.
    if _last_load_failure:
        _probe_failed(status, "load", _last_load_failure)
    else:
        _probe_ok("load")

    # Disk space
    # Access shutil through gaia.ui.server so test patches on
    # "gaia.ui.server.shutil.disk_usage" take effect correctly.
    try:
        _shutil = sys.modules.get("gaia.ui.server", sys.modules[__name__])
        _shutil_mod = getattr(_shutil, "shutil", shutil)
        usage = _shutil_mod.disk_usage(Path.home())
        # Decimal GB, the unit setup and the model sizes use.
        status.disk_space_gb = round(usage.free / 1e9, 1)
        _probe_ok("disk")
    except OSError as exc:
        _probe_failed(status, "disk", f"Could not read free disk space: {exc}")

    # Memory
    try:
        import psutil

        mem = psutil.virtual_memory()
        status.memory_available_gb = round(mem.available / (1024**3), 1)
    except ImportError:
        pass
    except Exception as exc:
        # psutil is installed but the syscall failed — seen in containers
        # under tight seccomp policies, on read-only /proc, etc. Leaving the
        # field as None (rather than aborting the whole status endpoint) lets
        # the modal suppress its memory-warning banner instead of rendering
        # a misleading "0 GB available" panel. Logged loudly so the cause is
        # traceable rather than silently degraded.
        logger.warning(
            "psutil.virtual_memory() failed (%s); memory_available_gb stays None",
            exc,
        )

    # Initialized check
    from gaia.ui.setup_runner import desktop_setup_error, is_initialized

    status.initialized = is_initialized()
    status.setup_error = desktop_setup_error()

    from gaia.device import get_processor_name

    status.processor_name = await asyncio.to_thread(get_processor_name) or None

    # Boot-time initialization tracking from the DispatchQueue.
    queue = getattr(request.app.state, "dispatch_queue", None)
    if queue:
        from ..dispatch import JobStatus

        visible = queue.get_visible_jobs()
        any_pending = any(
            j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in visible
        )
        any_failed = any(j.status == JobStatus.FAILED for j in visible)
        if any_pending:
            status.init_state = "initializing"
        elif any_failed:
            status.init_state = "degraded"
        else:
            status.init_state = "ready"
        status.init_tasks = [
            InitTaskInfo(name=j.name, step=j.step, status=j.status.value)
            for j in visible
        ]

    # ── Live download progress ──────────────────────────────────────────
    # Surface a download the user can see anywhere: the chat's own pull when
    # one runs, else the most recent pull, such as the one Settings started
    # for another model. A failure stays until that model's next pull.
    target_model = db.get_setting("custom_model") or default_model
    progress_dict = _surface_download_progress(target_model)
    if progress_dict:
        status.download_progress = DownloadProgress(**progress_dict)

    return status


@router.post("/api/system/warm-up", response_model=WarmUpStatus)
async def request_warm_up(fresh: bool = False):
    """Load a new chat's local model and return the warm-up state.

    The UI calls it only with ``?fresh=true``. Debounced and single-flight, so
    a repeat call while one runs, or just after one finished, changes nothing.
    ``?fresh=true`` retries a picked model's load: it skips the debounce and
    runs after a warm-up already under way.
    """
    if fresh:
        warmup.request_warm_up("model pick retry", fresh=True)
    else:
        warmup.request_warm_up("new chat")
    return WarmUpStatus(**warmup.warm_up_status())


@router.get("/api/system/warm-up", response_model=WarmUpStatus)
async def get_warm_up():
    """The warm-up state alone, cheap enough to poll while one runs."""
    return WarmUpStatus(**warmup.warm_up_status())


async def _check_model_status(model_name: str) -> ModelStatus:
    """Check if a model is found, downloaded, and loaded on Lemonade server.

    ``checked`` stays False when the model list couldn't be read, so "not
    found" is never claimed for a server that didn't answer.
    """
    status = ModelStatus()
    if not model_name:
        return status
    import httpx

    try:
        base_url = resolve_lemonade_base_url()
        _auth = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))
        async with httpx.AsyncClient(
            timeout=5.0, verify=await client_ssl_context(), mounts=direct_mounts()
        ) as client:
            # Check catalog: is model known and downloaded?
            models_resp = await client.get(
                f"{base_url}/models",
                params={"show_all": "true"},
                headers=_auth,
            )
            listed: Optional[List[Dict[str, Any]]] = None
            if models_resp.status_code == 200:
                try:
                    listed = _catalog_entries(models_resp.json())
                except ValueError as e:
                    logger.info("Model list for %s unreadable: %s", model_name, e)
            if listed is not None:
                status.checked = True
                model_name_lower = model_name.lower()
                for m in listed:
                    mid = str(m.get("id") or "")
                    mname = str(m.get("name") or "").lower()
                    if _model_ids_match(mid, model_name) or model_name_lower == mname:
                        status.found = True
                        status.downloaded = bool(m.get("downloaded", False))
                        break

            # Check health: is model currently loaded?
            health_resp = await client.get(f"{base_url}/health", headers=_auth)
            health_data = health_resp.json() if health_resp.status_code == 200 else None
            if isinstance(health_data, dict):
                loaded_model = health_data.get("model_loaded")
                if isinstance(loaded_model, str) and _model_ids_match(
                    loaded_model, model_name
                ):
                    status.found = True
                    status.downloaded = True
                    status.loaded = True
                # Also check all_models_loaded list
                loaded_list = health_data.get("all_models_loaded")
                for m in loaded_list if isinstance(loaded_list, list) else []:
                    if isinstance(m, dict) and _model_ids_match(
                        str(m.get("model_name") or ""), model_name
                    ):
                        status.found = True
                        status.downloaded = True
                        status.loaded = True
                        break
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        # Unchecked, which Settings says in words; InvalidURL isn't an HTTPError.
        logger.info("Could not check model %s on the model server: %s", model_name, e)

    logger.debug(
        "Model status for %s: found=%s, downloaded=%s, loaded=%s, checked=%s",
        model_name,
        status.found,
        status.downloaded,
        status.loaded,
        status.checked,
    )
    return status


def _flagship_agent_setting() -> tuple[str, bool]:
    """``(flagship_agent, gaiacpp_available)`` for the settings response."""
    from gaia.daemon.sidecars import fetch

    return fetch.saved_flagship(), fetch.native_flagship() is not None


def _busy_chats(db: ChatDatabase) -> List[Dict[str, Any]]:
    """The chats with a turn in flight, each with its title and whether it waits on the user."""
    chats = []
    for sid in run_manager.active_sessions():
        run = run_manager.get(sid)
        handler = run.handler if run is not None else None
        session = db.get_session(sid) or {}
        chats.append(
            {
                "id": sid,
                "title": session.get("title") or "",
                "waiting": bool(handler is not None and handler.waiting_on()),
            }
        )
    return chats


def _chat_busy_message(chats: List[Dict[str, Any]]) -> str:
    """Words the refusal to switch agents while *chats* are in flight."""
    names = ", ".join(f"\u201c{c['title'] or 'New Chat'}\u201d" for c in chats)
    if all(c["waiting"] for c in chats):
        return (
            f"GAIA is waiting for your answer in {names}, and switching agents now "
            "would cut that off. Answer or stop it, then switch."
        )
    return (
        "GAIA is answering in a chat, and switching agents now would cut "
        f"that answer off. Let it finish or stop it, then switch. In flight: {names}."
    )


def _set_flagship_agent(choice: str, db: ChatDatabase) -> None:
    """Save the agent choice and stop the running agent so the next message starts the new one."""
    from gaia.config import GaiaConfig
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import ProgramBusyError, SidecarError
    from gaia.harnesses import canonical_harness, default_harness
    from gaia.ui.routers.agent_programs import running_program
    from gaia.ui.security import FLAGSHIP_AGENT_ID
    from gaia.ui.sidecar import daemon_client

    choice = canonical_harness(choice)
    saved = GaiaConfig.load().flagship_agent
    # A terminal session may have moved the agent onto the other program.
    other_runs = running_program() not in (None, choice)
    if choice == saved and not other_runs:
        return
    if choice == fetch.NATIVE_FLAGSHIP and fetch.native_flagship() is None:
        looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
        raise HTTPException(
            status_code=422,
            detail={
                "status": "gaiacpp_not_installed",
                "message": (
                    "gaiacpp is not installed on this PC, so it cannot be the agent "
                    f"yet (looked in: {looked}). Download it first."
                ),
            },
        )
    if saved is None and choice == default_harness() and not other_runs:
        # Already what runs here; saving it makes the terminal UI use it too.
        GaiaConfig.save_key("flagship_agent", choice)
        return
    from gaia.ui.setup_runner import runner as setup_runner

    setup = setup_runner.status() or {}
    if setup.get("state") in ("running", "verifying"):
        # Setup's own test chat runs on the agent; stopping it fails setup.
        raise HTTPException(
            status_code=409,
            detail={
                "status": "agent_switch_setup_busy",
                "message": (
                    "GAIA is still setting up and testing the agent. Switch once "
                    "setup has finished."
                ),
            },
        )
    chats = _busy_chats(db)
    if chats:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "agent_switch_chat_busy",
                "message": _chat_busy_message(chats),
                "chats": chats,
            },
        )
    try:
        # The daemon also sees a terminal's answer, which _busy_chats can't.
        daemon_client.stop_sidecar(FLAGSHIP_AGENT_ID, switch_to=choice)
    except ProgramBusyError as e:
        raise HTTPException(
            status_code=409,
            detail={"status": "agent_switch_terminal_busy", "message": str(e)},
        ) from e
    except SidecarError as e:
        _save_flagship_choice(choice)
        raise HTTPException(
            status_code=500,
            detail={
                "status": "agent_stop_failed",
                "agent": choice,
                "error": str(e),
                "message": (
                    f"The agent choice was saved as {choice}, but the agent that is "
                    f"running could not be stopped: {e} Restart GAIA to switch."
                ),
            },
        ) from e
    _save_flagship_choice(choice)


def _save_flagship_choice(choice: str) -> None:
    from gaia.config import GaiaConfig
    from gaia.daemon.sidecars import fetch

    GaiaConfig.save_key("flagship_agent", choice)
    # Drops a terminal's pin, even one the daemon (not running now) could not.
    fetch.pin_flagship(choice)
    logger.info("Flagship agent set: %s", choice)


def _developer_mode_fields(db: ChatDatabase, flagship_agent: str) -> Dict[str, Any]:
    """Developer mode for the settings response, judged for a new chat."""
    from gaia import developer_mode
    from gaia.config import GaiaConfigError
    from gaia.llm.hybrid import HybridConfigError

    from ..database import resolved_default_model

    try:
        asked, locked = developer_mode.requested()
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    chosen = (db.get_setting("custom_model") or "").strip()
    try:
        model: Optional[str] = chosen or resolved_default_model()
    except (GaiaConfigError, HybridConfigError):
        # No model a new chat could start on, so none that developer mode fits.
        model = None
    state = developer_mode.resolve(model, flagship_agent, asked=asked)
    import os

    from gaia.agents.base.model_features import TIERS
    from gaia.config import GaiaConfig
    from gaia.engineering import coder

    # A hand-edited value GAIA cannot use is shown with its reason, so the pane
    # still opens and choosing again repairs it.
    problems = []
    try:
        chosen_coder = developer_mode.saved_coder()
    except ValueError as e:
        chosen_coder = developer_mode.DEFAULT_CODER
        problems.append(str(e))
    try:
        coder_model = developer_mode.saved_coder_model()
    except ValueError as e:
        coder_model = developer_mode.RECOMMENDED_MODEL
        problems.append(str(e))
    env_tier = os.environ.get("GAIA_FEATURE_TIER", "").strip().lower()
    tier, tier_locked = (
        (env_tier, True) if env_tier else (GaiaConfig.load().feature_tier or "", False)
    )
    if tier not in ("", *TIERS):
        problems.append(
            f"The saved tool set {tier!r} is not one GAIA has; choose one below."
            if not tier_locked
            else f"GAIA_FEATURE_TIER={tier!r} is not a tool set GAIA has; "
            f"set it to one of {', '.join(sorted(TIERS))} or unset it."
        )
        tier = ""
    return {
        "developer_settings_error": " ".join(problems),
        "feature_tier": tier,
        "feature_tier_locked": tier_locked,
        "developer_coder": chosen_coder,
        "developer_coder_model": coder_model,
        "developer_coder_models": list(developer_mode.CODER_MODELS),
        "developer_coder_claude_code_installed": coder.claude_code_installed(),
        "developer_mode": asked,
        "developer_mode_locked": locked,
        "developer_mode_blocked_by": state.blocked_by,
        "developer_mode_chat_model": model,
        "developer_mode_recommended_model": developer_mode.RECOMMENDED_MODEL,
    }


def _set_developer_coder(name: str) -> None:
    """Save who does a fix; the next fix reads it, so nothing restarts."""
    from gaia import developer_mode
    from gaia.config import GaiaConfig
    from gaia.engineering import coder

    if name == developer_mode.CODER_CLAUDE_CODE and not coder.claude_code_installed():
        raise HTTPException(
            status_code=409,
            detail=(
                "The Claude Code CLI (`claude`) is not on this PC's PATH. Install "
                "it from https://claude.com/claude-code and sign in, then choose "
                "it again."
            ),
        )
    GaiaConfig.save_key(developer_mode.CODER_CONFIG_KEY, name)
    logger.info("Developer coder saved: %s", name)


def _set_feature_tier(tier: str) -> None:
    """Save the forced tier and stop the idle agent so the next message picks it up."""
    from gaia import developer_mode
    from gaia.agents.base.model_features import TIER_CONFIG_KEY
    from gaia.config import GaiaConfig

    wanted = tier or None
    if GaiaConfig.load().feature_tier == wanted:
        return
    if wanted and not developer_mode.is_requested():
        raise HTTPException(
            status_code=409,
            detail=(
                "Forcing a tool set is a developer-mode setting. Turn on "
                "Developer mode first, then choose it again."
            ),
        )
    GaiaConfig.save_key(TIER_CONFIG_KEY, wanted)
    logger.info("Feature tier saved: %s", wanted or "follow the model")
    _stop_idle_flagship(f"The feature tier was saved as {wanted or 'follow the model'}")


def _set_developer_coder_model(model_id: str) -> None:
    from gaia import developer_mode
    from gaia.config import GaiaConfig

    try:
        developer_mode.check_coder_model(model_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    GaiaConfig.save_key(developer_mode.CODER_MODEL_CONFIG_KEY, model_id)
    logger.info("Developer coder model saved: %s", model_id)


def _stop_idle_flagship(saved: str) -> None:
    """Stop the flagship agent so the next message builds one with the new setting.

    *saved* words the setting for the error, e.g. "Developer mode was saved as on".
    """
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.security import FLAGSHIP_AGENT_ID
    from gaia.ui.sidecar import daemon_client

    if run_manager.active_sessions():
        # Stopping the agent now would cut that answer off; new chats read the
        # saved value, and the chat that is answering keeps its own.
        return
    try:
        daemon_client.stop_sidecar(FLAGSHIP_AGENT_ID)
    except SidecarError as e:
        raise HTTPException(
            status_code=500,
            detail={
                "status": "agent_stop_failed",
                "message": (
                    f"{saved}, but the agent that is running could not be "
                    f"stopped: {e} Restart GAIA to apply it."
                ),
            },
        ) from e


def _set_developer_mode(enabled: bool) -> None:
    """Save the switch and stop the idle agent so the next message picks it up."""
    from gaia import developer_mode
    from gaia.config import GaiaConfig

    if GaiaConfig.load().developer_mode == enabled:
        return
    GaiaConfig.save_key(developer_mode.CONFIG_KEY, enabled)
    logger.info("Developer mode saved: %s", enabled)
    _stop_idle_flagship(f"Developer mode was saved as {'on' if enabled else 'off'}")


def _resolve_dynamic_tools_setting() -> tuple[bool, bool]:
    """Return ``(effective, locked)`` for dynamic tool loading.

    ``GAIA_DYNAMIC_TOOLS`` wins when set (``locked=True`` ⇒ the frontend
    reflects the effective value and disables the toggle, never a silent
    no-op); otherwise ``dynamic_tools`` in ``~/.gaia/config.json`` decides, the
    one place every agent process reads, the flagship's sidecar included.
    Delegates the env parse to ``dynamic_tools_env_override`` so the UI and
    ``ChatAgent._resolve_dynamic_tools_enabled`` share one truthy set.
    """
    # Function-local import keeps the agents layer off the router's import path
    # (no cycle, no module-load cost). The helper lives in the core tool_loader
    # (not an agent wheel) so this core UI setting works without one installed.
    from gaia.agents.base.tool_loader import dynamic_tools_env_override
    from gaia.config import GaiaConfig

    override = dynamic_tools_env_override()
    if override is not None:
        return override, True
    return GaiaConfig.load().dynamic_tools, False


def _history_compaction_fields() -> Dict[str, bool]:
    """The summarize-older-turns switch as the Settings pane shows it.

    ``GAIA_HISTORY_COMPACTION`` decides when set (the switch is then locked);
    otherwise the saved setting.
    """
    from gaia.agents.base.history_compaction import (
        CONFIG_KEY,
        compaction_env_override,
    )
    from gaia.config import GaiaConfig

    try:
        override = compaction_env_override()
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {
        "history_compaction": (
            override
            if override is not None
            else bool(getattr(GaiaConfig.load(), CONFIG_KEY))
        ),
        "history_compaction_locked": override is not None,
    }


@router.get("/api/settings", response_model=SettingsResponse)
async def get_settings(db: ChatDatabase = Depends(get_db)):
    """Get current user settings with model status."""
    from .providers import custom_model_override

    custom_model = custom_model_override(db)
    agent_mode = resolve_agent_mode(db)
    dynamic_tools, dynamic_tools_locked = _resolve_dynamic_tools_setting()
    logger.debug(
        "Settings loaded: custom_model=%s, agent_mode=%s, "
        "dynamic_tools=%s (locked=%s)",
        custom_model,
        agent_mode,
        dynamic_tools,
        dynamic_tools_locked,
    )
    model_status = await _check_model_status(custom_model) if custom_model else None
    from gaia.llm.local_only import cloud_blocked

    flagship_agent, gaiacpp_available = _flagship_agent_setting()
    return SettingsResponse(
        custom_model=custom_model or None,
        model_status=model_status,
        agent_mode=agent_mode,
        dynamic_tools=dynamic_tools,
        dynamic_tools_locked=dynamic_tools_locked,
        **_history_compaction_fields(),
        flagship_agent=flagship_agent,
        gaiacpp_available=gaiacpp_available,
        **_developer_mode_fields(db, flagship_agent),
        network_policy="local_ai_only" if cloud_blocked() else "cloud_allowed",
    )


def _load_newly_selected_model(db: ChatDatabase) -> None:
    """Load the model new turns now run; nothing else would until the next message."""
    from gaia.config import GaiaConfigError

    from .providers import LOCAL, provider_of

    try:
        model = (db.get_setting("custom_model") or "").strip() or _default_model_name()
    except GaiaConfigError as e:
        # The setting is saved; the next message reports the config and loads.
        logger.warning("Not loading the newly selected model: %s", e)
        return
    if provider_of(model) == LOCAL:
        warmup.request_warm_up("model setting", fresh=True, model=model)


def _pick_local_under_local_only(db: ChatDatabase) -> Optional[Dict[str, Any]]:
    """Pick the Local model for the user, as if they chose Local in the model menu.

    Only a pick overrides the model a chat was saved on, so without one an open
    cloud chat would keep its cloud model. A local pick is kept. Returns a
    notice when the switch can't happen; the message is then refused instead.
    """
    from .._chat_helpers import _ui_cloud_provider
    from . import providers

    custom = (db.get_setting("custom_model") or "").strip()
    if custom and not (
        _ui_cloud_provider(custom) or custom.lower().startswith("claude")
    ):
        return None
    db.set_setting("custom_model", None)
    local = providers._active_view(db)
    server_down = False
    try:
        if local["model"]:
            providers.select_model(
                providers.SelectModelRequest(model=local["model"]), db
            )
            return None
        reason = local["config_error"]
    except HTTPException as e:
        reason = e.detail
        # 503 is the providers router's "model server not answering".
        server_down = e.status_code == 503
    return {
        "code": "saved_models_not_checked",
        "severity": "warning",
        "reason": f"the local model could not be picked: {reason}",
        "cause": "model_server_down" if server_down else None,
    }


def _apply_network_policy(db: ChatDatabase, policy: str) -> Dict[str, Any]:
    """Keep the policy, its cleanup and the resulting pick together in one worker."""
    from gaia.llm import local_only

    from .providers import model_choice_lock

    with model_choice_lock:
        try:
            result = local_only.apply_policy(policy)
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if result["policy"] is local_only.NetworkPolicy.LOCAL_AI_ONLY:
            notice = _pick_local_under_local_only(db)
            if notice:
                result["notices"].append(notice)
                result["warnings"].append(notice["reason"])
        return result


def _set_custom_model(db: ChatDatabase, model: str, expected: Optional[str]) -> None:
    from gaia.config import GaiaConfig, GaiaConfigError

    from ..database import resolved_default_model
    from .providers import (
        PICKED_MODEL_SETTING,
        ProviderError,
        _active_view,
        _save_pick,
        clear_restore_notice,
        custom_model_override,
        model_after_clearing_custom,
        model_choice_lock,
        refuse_blocked_cloud_model,
    )

    with model_choice_lock:
        if expected is not None and custom_model_override(db) != expected:
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "custom_model_changed",
                    "message": "The custom model ID has changed. Nothing was cleared.",
                },
            )
        value = model.strip() or None
        clearing = value is None
        if value:
            refuse_blocked_cloud_model(value)
            logger.info("Custom model override set: %s", value)
        else:
            # Back to the model chosen under Model, as the field says.
            value = model_after_clearing_custom(db)
        # last_model is what the flagship sidecar warms and the next start restores;
        # a model saved here also moves the run mode, as a pick under Model does.
        try:
            # A manual clear can keep a cloud-only user's current model. A
            # failed turn must not keep that ID through a pick or the default.
            if expected is not None and (value or resolved_default_model()) == expected:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "status": "custom_model_needs_pick",
                        "message": "Choose another model first. Clearing this ID would keep the same model.",
                    },
                )
            if value:
                _save_pick(value, _active_view(db)["model"])
            else:
                GaiaConfig.save_keys({"last_model": None, "last_provider": None})
        except (GaiaConfigError, ProviderError) as e:
            raise HTTPException(
                status_code=500,
                detail=f"The custom model was not saved: {e} Then save it again.",
            ) from e
        previous = (db.get_setting("custom_model") or "").strip() or None
        changed = (value is None) != (previous is None) or (
            value is not None and not _model_ids_match(value, previous)
        )
        if clearing and value:
            db.set_setting(PICKED_MODEL_SETTING, value)
        db.set_setting("custom_model", value)
        if clearing:
            logger.info("Custom model override cleared; running %s", value or "default")
        clear_restore_notice()
        if changed:
            _load_newly_selected_model(db)


@router.put("/api/settings", response_model=SettingsResponse)
async def update_settings(
    request: SettingsUpdateRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Update user settings.

    Setting ``custom_model`` to an **empty string** clears the override
    and reverts to the model picked under Model (the default model when
    there is no pick; see ``model_after_clearing_custom``). Sending
    ``null`` (or omitting the field) is a no-op — by GAIA convention only explicit ``""`` clears.
    Pydantic *can* distinguish an explicit ``null`` from an unset field
    via ``model_fields_set``; we don't lean on that distinction here so
    clients have a single, simple rule (omit to keep, ``""`` to clear).
    A clear with ``expected_custom_model`` must be the only change. It returns
    409 if the override changed or clearing it would keep the same failed ID.

    Setting ``agent_mode`` controls background behaviour:
    'manual' | 'goal_driven' (default). 'autonomous' is rejected until its
    observation cycle ships (#2005) — it would silently behave as
    'goal_driven'.
    """
    if request.custom_model is not None:
        await run_in_threadpool(
            _set_custom_model, db, request.custom_model, request.expected_custom_model
        )

    if "agent_mode" in request.model_fields_set and request.agent_mode is not None:
        mode = request.agent_mode.strip()
        if mode == "autonomous":
            raise HTTPException(
                status_code=400,
                detail=(
                    "agent_mode 'autonomous' is not implemented yet: its "
                    "observation cycle (docs/spec/autonomous-agent-mode.md "
                    "§6.7) has not shipped, so it would behave identically "
                    "to 'goal_driven'. Use 'goal_driven' instead. Tracked in "
                    "https://github.com/amd/gaia/issues/2005."
                ),
            )
        if mode not in _VALID_AGENT_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"agent_mode must be one of: {sorted(_VALID_AGENT_MODES)}",
            )
        db.set_setting("agent_mode", mode)
        logger.info("Agent mode set: %s", mode)

    if (
        "dynamic_tools" in request.model_fields_set
        and request.dynamic_tools is not None
    ):
        # Persist the user's intent even while GAIA_DYNAMIC_TOOLS locks the
        # effective value — so their choice applies once the env var is unset.
        from gaia.config import GaiaConfig

        GaiaConfig.save_key("dynamic_tools", request.dynamic_tools)
        logger.info("Dynamic tools setting persisted: %s", request.dynamic_tools)

    if (
        "history_compaction" in request.model_fields_set
        and request.history_compaction is not None
    ):
        # Saved even while GAIA_HISTORY_COMPACTION decides, so it applies once unset.
        from gaia.agents.base.history_compaction import CONFIG_KEY
        from gaia.config import GaiaConfig

        GaiaConfig.save_key(CONFIG_KEY, request.history_compaction)
        logger.info("Chat summaries setting saved: %s", request.history_compaction)

    if (
        "developer_mode" in request.model_fields_set
        and request.developer_mode is not None
    ):
        # Changes what the agent on this PC may do, so only someone at it may ask.
        security.require_local_pc(http_request)
        await run_in_threadpool(_set_developer_mode, request.developer_mode)

    if (
        "developer_coder" in request.model_fields_set
        and request.developer_coder is not None
    ):
        # Picks a program that runs with this user's permissions.
        security.require_local_pc(http_request)
        await run_in_threadpool(_set_developer_coder, request.developer_coder)

    if "feature_tier" in request.model_fields_set and request.feature_tier is not None:
        # Changes which tools the agent on this PC gets.
        security.require_local_pc(http_request)
        await run_in_threadpool(_set_feature_tier, request.feature_tier)

    if (
        "developer_coder_model" in request.model_fields_set
        and request.developer_coder_model is not None
    ):
        security.require_local_pc(http_request)
        await run_in_threadpool(
            _set_developer_coder_model, request.developer_coder_model
        )

    if (
        "vulkan_coopmat" in request.model_fields_set
        and request.vulkan_coopmat is not None
    ):
        # Restarts this PC's model server, so only someone at it may ask.
        security.require_local_pc(http_request)
        await run_in_threadpool(_set_vulkan_coopmat, request.vulkan_coopmat)

    if (
        "flagship_agent" in request.model_fields_set
        and request.flagship_agent is not None
    ):
        # Changes the program this PC runs, so only someone at this PC may ask.
        security.require_local_pc(http_request)
        await run_in_threadpool(_set_flagship_agent, request.flagship_agent, db)

    policy_warnings: List[str] = []
    policy_notices: List[Dict[str, Any]] = []
    if (
        "network_policy" in request.model_fields_set
        and request.network_policy is not None
    ):
        security.require_local_pc(http_request)
        result = await run_in_threadpool(
            _apply_network_policy, db, request.network_policy
        )
        policy_warnings = result["warnings"]
        policy_notices = result["notices"]
        logger.info("Network policy set: %s", result["policy"].value)

    from .providers import custom_model_override

    custom_model = custom_model_override(db)
    agent_mode = resolve_agent_mode(db)
    dynamic_tools, dynamic_tools_locked = _resolve_dynamic_tools_setting()
    model_status = await _check_model_status(custom_model) if custom_model else None
    from gaia.llm.local_only import cloud_blocked

    flagship_agent, gaiacpp_available = _flagship_agent_setting()
    return SettingsResponse(
        custom_model=custom_model or None,
        model_status=model_status,
        agent_mode=agent_mode,
        dynamic_tools=dynamic_tools,
        dynamic_tools_locked=dynamic_tools_locked,
        **_history_compaction_fields(),
        flagship_agent=flagship_agent,
        gaiacpp_available=gaiacpp_available,
        **_developer_mode_fields(db, flagship_agent),
        network_policy="local_ai_only" if cloud_blocked() else "cloud_allowed",
        policy_warnings=policy_warnings,
        policy_notices=policy_notices,
    )


class AgentUiHealthResponse(WireModel):
    """The server is up."""

    status: Literal["ok"]
    service: Literal["gaia-agent-ui"]


@router.get(
    "/api/health",
    response_model=AgentUiHealthResponse,
    response_model_exclude_unset=True,
)
async def health():
    """Liveness probe. Needs no token, so it returns nothing about the user."""
    return {"status": "ok", "service": "gaia-agent-ui"}


def _read_model_server(custom_model: Optional[str]) -> ModelServerInfo:
    """Read Lemonade's /health and /system-info into the Model server panel.

    Unreachable is an answer, not an exception: the panel shows one line.
    ``custom_model`` is the user's chat model override, if any.
    """
    from gaia.config import GaiaConfig
    from gaia.credential_shapes import redact_url_userinfo
    from gaia.llm.backend_support import llamacpp_backend_untested
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        gaia_lemonade_port,
    )
    from gaia.llm.model_server_info import describe_model_server, server_owner

    config = GaiaConfig.load()
    preferred = config.llamacpp_backend
    client = LemonadeClient(verbose=False)
    base_url = client.base_url
    owner = server_owner(base_url, gaia_lemonade_port())
    try:
        health = client.health_check(timeout=5)
    except LemonadeClientError as exc:
        shown = redact_url_userinfo(base_url)
        logger.info("model server: %s did not answer: %s", shown, exc)
        return ModelServerInfo(
            reachable=False,
            error=f"Lemonade is not answering at {shown}.",
            base_url=shown,
            owner=owner,
            preferred_backend=preferred,
            preferred_backend_tested=not llamacpp_backend_untested(preferred),
            experimental_backends=config.experimental_backends,
        )
    system_info = None
    system_info_error = None
    try:
        system_info = client.get_system_info(timeout=5)
    except LemonadeClientError as exc:
        system_info_error = f"Could not read Lemonade's system info: {exc}"
        logger.warning("model server: %s", system_info_error)
    info = describe_model_server(
        base_url=base_url,
        owner=owner,
        health=health if isinstance(health, dict) else {},
        system_info=system_info if isinstance(system_info, dict) else None,
        preferred_backend=preferred,
        is_cloud_model=cloud_model_provider,
        chat_model_id=custom_model or _default_model_name(),
        experimental=config.experimental_backends,
    )
    return ModelServerInfo(**info, system_info_error=system_info_error)


def _config_http_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=500, detail=str(exc))


@router.get("/api/system/model-server", response_model=ModelServerInfo)
async def model_server(db: ChatDatabase = Depends(get_db)):
    """Which Lemonade GAIA uses, where, and what backend each loaded model runs on."""
    from gaia.config import GaiaConfigError

    try:
        return await asyncio.to_thread(
            _read_model_server, db.get_setting("custom_model")
        )
    except GaiaConfigError as exc:
        raise _config_http_error(exc) from exc


@router.put("/api/system/model-server/backend", response_model=ModelServerInfo)
async def set_model_server_backend(
    body: ModelServerBackendRequest, db: ChatDatabase = Depends(get_db)
):
    """Save the llama.cpp backend for chat models; it applies on the next load.

    Only a backend this panel offers is accepted: one Lemonade can run on this
    machine, and GAIA has tested unless Experimental backends is on.
    """
    from gaia.config import GaiaConfig, GaiaConfigError

    choice = body.backend.strip().lower()
    custom_model = db.get_setting("custom_model")
    try:
        if choice != "auto":
            current = await asyncio.to_thread(_read_model_server, custom_model)
            if not current.reachable:
                raise HTTPException(status_code=503, detail=current.error)
            usable = sorted(b.name for b in current.available_backends)
            if choice not in usable:
                offered = ", ".join(usable) if usable else "none on this machine"
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"llama.cpp's '{choice}' backend isn't one GAIA offers here "
                        f"({offered}). GAIA offers only backends this machine can "
                        "run, and only ones it has tested unless Experimental "
                        "backends is on."
                    ),
                )
        await asyncio.to_thread(GaiaConfig.save_key, "llamacpp_backend", choice)
        return await asyncio.to_thread(_read_model_server, custom_model)
    except GaiaConfigError as exc:
        raise _config_http_error(exc) from exc


@router.put("/api/system/model-server/experimental", response_model=ModelServerInfo)
async def set_experimental_backends(
    body: ExperimentalBackendsRequest, db: ChatDatabase = Depends(get_db)
):
    """Turn Experimental backends on or off; a backend already chosen stays chosen."""
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        await asyncio.to_thread(
            GaiaConfig.save_key, "experimental_backends", body.enabled
        )
        return await asyncio.to_thread(
            _read_model_server, db.get_setting("custom_model")
        )
    except GaiaConfigError as exc:
        raise _config_http_error(exc) from exc


class LoadModelRequest(BaseModel):
    model_name: str
    # ctx_size must be positive. Lemonade silently accepts 0 or negative values
    # and then fails deep in the backend with no actionable error — enforce at
    # the boundary so callers get a 422 immediately.
    ctx_size: Optional[int] = Field(None, gt=0)
    # Load even while a chat is answering (the user confirmed the interruption).
    force: bool = False


# The last background model load's failure, until a load succeeds.
_last_load_failure: Optional[str] = None


def _load_through_the_slot(
    model_name: str, ctx_size: Optional[int], log_context: str
) -> None:
    """Load a model the way a chat turn does: broker lease, then the load lock.

    ``LemonadeClient.load_model`` takes the lease, checks free memory and adds
    the chosen llama.cpp backend; ``model_load_lock`` keeps it from racing a
    chat's own pre-flight load in this process. A ``ctx_size`` of None loads
    at ``resolve_ctx_size(model_name)``.
    """
    from gaia.config import GaiaConfigError
    from gaia.daemon.broker_client import BrokerUnavailableError, model_lease
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        resolve_ctx_size,
    )
    from gaia.ui._chat_helpers import model_load_lock, note_model_loaded

    try:
        if ctx_size is None:
            ctx_size = resolve_ctx_size(model_name)
        logger.info("%s at ctx_size=%d", log_context, ctx_size)
        # The order every load in this process uses: lease, then the lock.
        with model_lease(model_name, priority="interactive"), model_load_lock:
            LemonadeClient(verbose=False).load_model(
                model_name, ctx_size=ctx_size, prompt=False, timeout=600
            )
            note_model_loaded(model_name)
    except (
        LemonadeClientError,
        BrokerUnavailableError,
        GaiaConfigError,
        OSError,
    ) as exc:
        global _last_load_failure  # pylint: disable=global-statement
        logger.error("%s failed: %s", log_context, exc)
        # Shown by /api/system/status until a load succeeds.
        _last_load_failure = f"{log_context} failed: {exc}"
        return
    _clear_load_failure()
    logger.info("%s succeeded", log_context)


def _clear_load_failure() -> None:
    global _last_load_failure  # pylint: disable=global-statement
    _last_load_failure = None


def _chats_answering() -> list:
    """Chats with a turn in flight in this server right now."""
    from gaia.ui.run_manager import run_manager

    return run_manager.active_sessions()


class LoadModelResponse(WireModel):
    """The load started in the background."""

    status: Literal["loading"]
    model: str
    ctx_size: int


@router.post(
    "/api/system/load-model",
    status_code=202,
    response_model=LoadModelResponse,
    response_model_exclude_unset=True,
)
async def load_model_endpoint(body: LoadModelRequest):
    """Trigger loading a model on Lemonade server (non-blocking).

    Returns 202 immediately; loading proceeds in the background.
    Poll /api/system/status to detect when loading completes.
    """
    model_name = body.model_name.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="model_name must not be empty")

    answering = _chats_answering()
    if answering and not body.force:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{len(answering)} chat(s) are answering right now. Loading "
                f"{model_name} now competes with them for memory and the "
                "model, and can slow or stop their answers. Wait for them to "
                "finish, or load anyway (force=true)."
            ),
        )
    ctx_size = body.ctx_size
    if ctx_size is None:
        from gaia.config import GaiaConfigError
        from gaia.llm.lemonade_client import LemonadeClientError, resolve_ctx_size

        # The window a chat on this model asks for, so its first turn doesn't reload.
        try:
            ctx_size = await asyncio.to_thread(resolve_ctx_size, model_name)
        except (LemonadeClientError, GaiaConfigError) as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Could not size the context window for {model_name}: {exc}",
            ) from exc
    task = asyncio.create_task(
        asyncio.to_thread(
            _load_through_the_slot, model_name, ctx_size, f"Load {model_name}"
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"status": "loading", "model": model_name, "ctx_size": ctx_size}


def _running_index_ids(request: Request) -> List[str]:
    """Documents being indexed now: uploads in the background and monitor re-indexes."""
    ids = list(request.app.state.indexing_tasks)
    monitor = getattr(request.app.state, "document_monitor", None)
    if monitor is not None:
        ids.extend(d for d in monitor.reindexing_docs if d not in ids)
    return ids


class WindowVisibility(BaseModel):
    """Whether the desktop app's window is out of sight."""

    hidden: bool


@router.post(
    "/api/system/window-visibility",
    response_model=WindowVisibility,
    dependencies=[
        Depends(security.require_ui_header),
        Depends(security.require_local_pc),
    ],
)
def window_visibility(body: WindowVisibility) -> WindowVisibility:
    """The desktop app's window went to the tray or was minimised, or came back.

    GAIA's daemon unloads the models of an app that has sat hidden and unused
    (``hidden_idle_unload_minutes``); the next message loads them again. Only
    the desktop app calls this: a browser tab never reports, so it always
    counts as showing.
    """
    from gaia.llm.lemonade_service import set_window_hidden

    set_window_hidden(body.hidden)
    return body


@router.get("/api/system/work-in-progress", response_model=WorkInProgress)
async def work_in_progress(request: Request, db: ChatDatabase = Depends(get_db)):
    """Answers still being written, documents still being indexed, and setup still downloading.

    The desktop app asks this before it quits or frees the model's memory,
    so it can warn that the work will be lost.
    """
    from gaia.ui.setup_runner import runner as setup_runner

    setup_status = setup_runner.status() or {}
    answers = []
    for sid in run_manager.active_sessions():
        session = db.get_session(sid)
        answers.append(
            RunningAnswer(session_id=sid, title=session["title"] if session else None)
        )
    indexing = []
    for doc_id in _running_index_ids(request):
        doc = db.get_document(doc_id)
        indexing.append(
            RunningIndexJob(
                document_id=doc_id, filename=doc["filename"] if doc else None
            )
        )
    # A folder still being added: quitting leaves the rest marked interrupted.
    for job in request.app.state.index_jobs.running():
        indexing.append(
            RunningIndexJob(
                document_id=f"folder-job:{job.id}",
                filename=Path(job.folder).name or job.folder,
            )
        )
    return WorkInProgress(
        answers=answers,
        indexing=indexing,
        # A model download started from Retry or Settings runs outside a setup run.
        setup=setup_status.get("state") in ("running", "verifying")
        or any(
            m.get("state") in ("queued", "downloading", "verifying")
            for m in setup_status.get("models") or []
        ),
    )


class UnloadModelRequest(BaseModel):
    model_name: str = Field(min_length=1)


@router.post("/api/system/unload-model", response_model=UnloadModelResponse)
async def unload_model_endpoint(body: UnloadModelRequest, request: Request):
    """Unload one model from the model server to free its memory.

    Only the named model: the embedder and any other loaded model stay. The
    next message loads it again. Refused with ``409`` while an answer is
    running or a document or folder is indexing in this app.
    """
    if run_manager.active_sessions():
        raise HTTPException(
            status_code=409,
            detail="An answer is still being written. Stop it or wait for it "
            "to finish, then free memory.",
        )
    if _running_index_ids(request) or request.app.state.index_jobs.running():
        raise HTTPException(
            status_code=409,
            detail="A document is still being indexed. Wait for it to finish, "
            "then free memory.",
        )
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    try:
        await asyncio.to_thread(
            lambda: LemonadeClient(verbose=False).unload_model(body.model_name)
        )
    except (GaiaConfigError, LemonadeClientError) as exc:
        raise HTTPException(
            status_code=502,
            detail=f"The model server did not unload {body.model_name}: {exc}",
        ) from exc
    logger.info("Unloaded %s from the model server on request", body.model_name)
    return UnloadModelResponse(status="unloaded")


class DownloadModelRequest(BaseModel):
    model_name: str
    force: bool = False
    load_after: bool = False
    acknowledge_low_disk: bool = False


def _dismiss_download_failure(model_name: str) -> int:
    """Drop the failed entry for `model_name`; return how many were dropped.

    Only ``error`` entries go: an active download for the same model, and every
    other model's entry, must survive a dismissal.
    """
    with _download_progress_lock:
        stale = [
            name
            for name, entry in _download_progress.items()
            if entry.get("state") == "error" and _model_ids_match(name, model_name)
        ]
        for name in stale:
            _download_progress.pop(name, None)
    return len(stale)


class DismissDownloadRequest(BaseModel):
    model_name: str


@router.post("/api/system/download-progress/dismiss")
async def dismiss_download_failure(body: DismissDownloadRequest):
    """Forget a failed download so its warning stays gone after a reload."""
    model_name = body.model_name.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="model_name must not be empty")
    cleared = _dismiss_download_failure(model_name)
    return {
        "status": "dismissed" if cleared else "unchanged",
        "model": model_name,
    }


class DownloadModelResponse(WireModel):
    """The download started in the background."""

    status: Literal["downloading"]
    model: str


@router.post(
    "/api/system/download-model",
    status_code=202,
    response_model=DownloadModelResponse,
    response_model_exclude_unset=True,
)
async def download_model_endpoint(body: DownloadModelRequest):
    """Trigger downloading a model via Lemonade server (non-blocking).

    Returns 202 immediately; the actual download runs in a background task
    that streams Lemonade's ``POST /v1/pull`` SSE events into an in-memory
    progress map. Frontend polls ``/api/system/status`` to read the latest
    ``download_progress`` snapshot — no separate progress endpoint to
    maintain.

    Set ``force=True`` to re-download even if the file already exists
    (repairs corrupted or incomplete downloads). A 409 with ``low_disk``
    asks for ``acknowledge_low_disk`` before starting this model.
    """
    from gaia.ui import setup_plan

    model_name = body.model_name.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="model_name must not be empty")
    try:
        await _pull_body(model_name)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not body.acknowledge_low_disk:
        try:
            warning = await asyncio.to_thread(
                setup_plan.provider_download_warning, model_name, body.force
            )
        except setup_plan.SetupPlanError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if warning:
            raise HTTPException(status_code=409, detail=warning)

    task = asyncio.create_task(
        _stream_lemonade_pull(model_name, body.force, body.load_after)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"status": "downloading", "model": model_name}
