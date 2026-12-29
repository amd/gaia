# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA Init Command

Main entry point for `gaia init` command that:
1. Installs and starts GAIA's embedded Lemonade Server (or checks the one
   LEMONADE_BASE_URL names)
2. Downloads required models for the selected profile
3. Verifies setup is working

Verification sizes each chat model for this PC. A model already running on
the user's own server keeps its window.
"""

import base64
import functools
import importlib.util
import json
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zlib
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

# Rich imports for better CLI formatting
try:
    from rich.console import Console
    from rich.markup import escape as rich_escape
    from rich.panel import Panel

    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False

from gaia.agents.base.console import AgentConsole
from gaia.agents.install_hints import (
    PackageInstallerUnavailableError,
    format_command,
    gaia_extra_requirements,
    resolve_pip_frontend,
)
from gaia.credential_shapes import redact_url_userinfo
from gaia.frozen import is_frozen
from gaia.installer import model_choice
from gaia.installer._stdin import stdin_is_tty
from gaia.llm.model_fit import MachineCapacity, format_gb, with_app_headroom
from gaia.logger import get_logger
from gaia.ui.build import WebuiBuildStatus
from gaia.utils.download_tally import DownloadTally

log = get_logger(__name__)

# The terminal UI ships only with the GAIA installer, never with the wheel.
_INSTALLER_HINT = (
    "irm https://amd-gaia.ai/install.ps1 | iex"
    if sys.platform == "win32"
    else "curl -fsSL https://amd-gaia.ai/install.sh | sh"
)


def is_embedding_model_id(model_id: str) -> bool:
    """Whether a model id names an embedding model rather than a chat LLM.

    Centralized so the Claude-backend skip (models required for RAG/memory
    embeddings only) and the existing verify/test-inference branches agree
    on the same rule instead of each re-deriving it.
    """
    return "embed" in model_id.lower()


def is_tts_model_id(model_id: str) -> bool:
    """Whether a model id names a text-to-speech model, which takes no chat request."""
    from gaia.llm.lemonade_client import MODELS, ModelType

    return any(
        req.model_type is ModelType.TTS and req.model_id.lower() == model_id.lower()
        for req in MODELS.values()
    )


def _model_role(model_id: str) -> str:
    if is_embedding_model_id(model_id):
        return "embedding"
    if is_tts_model_id(model_id):
        return "speech"
    return "chat"


def _speak_once(base_url: str, model_id: str) -> Optional["WrongAnswer"]:
    """Synthesize one word, the request the text-to-speech tool makes.

    Returns:
        None when audio came back; a :class:`WrongAnswer` when it was silent,
        which says nothing is wrong with the model's file.

    Raises:
        ConnectionError: Lemonade Server is not reachable.
        LemonadeTTSError: The server refused the request.
    """
    from gaia.audio.lemonade_tts import LemonadeTTSClient

    samples, _rate = LemonadeTTSClient(base_url=base_url, model=model_id).synthesize(
        "ok"
    )
    return None if len(samples) else WrongAnswer(f"{model_id} returned no audio")


_TROUBLESHOOTING_URL = "https://amd-gaia.ai/docs/reference/troubleshooting"


def hub_unreachable_message(
    agent_id: str, hub_url: str, exc: BaseException, retry: str = "gaia init"
) -> str:
    """One self-contained line: what failed, what to do, and where to look.

    One line because the Agent UI setup wizard shows the last error line as
    the reason setup failed.
    """
    from gaia.logger import configure

    log_manager = configure()

    cause = exc.__cause__ or exc
    if "CERTIFICATE_VERIFY_FAILED" in str(cause):
        remedy = (
            "Your network inspects HTTPS and Python does not trust its "
            "certificate: install your proxy's root certificate in the system "
            "certificate store, or ask IT to."
        )
    else:
        remedy = "Check your internet connection, proxy settings, or GAIA_HUB_URL."
    return (
        f"Could not install the '{agent_id}' agent: its download server at "
        f"{hub_url} could not be reached ({cause}). {remedy} Then run "
        f"`{retry}` again. Log: {log_manager.log_file}; help: "
        f"{_TROUBLESHOOTING_URL}"
    )


# Only the flagship profiles install a chat engine. Profiles for other tools
# manage their own dependencies.
NATIVE_INSTALL_AGENTS = frozenset({"gaia"})

# The agent the Agent UI and gaia-cli talk to. Profiles that don't install it
# say so in their completion message and name `gaia init`, which installs it.
FLAGSHIP_AGENT_ID = "gaia"

# Hub agent id -> the module a source/pip install of it makes importable. Every
# `gaia-agent-<id>` distribution installs `gaia_agent_<id>` except the flagship:
# `gaia-agent-gaia` ships plain `gaiapy` (hub/agents/gaia/python's
# gaia-agent.yaml `entry_module`).
_AGENT_IMPORT_NAMES = {"gaia": "gaiapy"}

_NPU_ACTIVE_NOTE = (
    "The NPU model is now the default. To go back to the GPU, run: "
    "gaia config set default_model <id> (a pick in the Agent UI or TUI model "
    "list changes only what they open on)"
)

# The profile a bare `gaia init` runs — the flagship agent's configuration.
DEFAULT_INIT_PROFILE = "gaia"

# Profile definitions mapping to agent profiles
# Note: These define which agent profile to use for each init profile
INIT_PROFILES = {
    "gaia": {
        "description": "The flagship GAIA agent — chat, documents, data, web, memory",
        # The CLI, desktop, terminal and Python SDK share gaiacpp.
        "agent": "gaia",
        "models": ["Gemma-4-E4B-it-GGUF", "user.embeddinggemma-300m-GGUF"],
        "approx_size": "~6 GB",
        "min_context_size": 32768,
        # [ui] is [rag] plus the daemon, which gaia-cli, `gaia hub install`
        # and `gaia chat --ui` all need.
        "pip_extras": ["ui"],
    },
    "minimal": {
        "description": "Fast setup with Gemma 4 E4B multimodal model",
        "agent": "minimal",
        "models": ["Gemma-4-E4B-it-GGUF"],
        "approx_size": "~6 GB",
        "min_context_size": 32768,
        "pip_extras": [],
    },
    "sd": {
        "description": "Image generation with multi-modal AI (LLM + SD)",
        "agent": "sd",
        "models": [
            "SDXL-Turbo",  # Image generation (6.5GB)
            "Gemma-4-E4B-it-GGUF",  # Agentic reasoning + VLM + prompt enhancement (~6GB)
        ],
        "approx_size": "~10 GB",
        "min_context_size": 32768,
        "pip_extras": [],
    },
    "chat": {
        "description": "Interactive chat with RAG and vision support",
        "agent": "chat",
        "models": ["Gemma-4-E4B-it-GGUF", "user.embeddinggemma-300m-GGUF"],
        "approx_size": "~6 GB",
        "min_context_size": 32768,
        "pip_extras": ["rag"],
    },
    "rag": {
        "description": "Document Q&A with retrieval",
        "agent": "rag",
        "models": ["Gemma-4-E4B-it-GGUF", "user.embeddinggemma-300m-GGUF"],
        "approx_size": "~6 GB",
        "min_context_size": 32768,
        "pip_extras": ["rag"],
    },
    "vlm": {
        "description": "Vision pipeline for document and image extraction",
        "agent": "vlm",
        "models": ["Gemma-4-E4B-it-GGUF"],
        "approx_size": "~6 GB",
        "min_context_size": 32768,
        "pip_extras": [],
    },
    "npu": {
        "description": "Ryzen AI NPU acceleration via FLM backend (requires XDNA2 NPU)",
        # Same native agent as the default profile, with a different model.
        "agent": "gaia",
        # FLM chat model, pulled by name only (no recipe — #1655), and the
        # GPU embedder: the FLM one's search isn't proven. Lemonade holds one
        # model per type, so the two stay loaded side by side.
        # The chat model is Gemma 4 E4B's NPU twin (``with_chat_model``).
        "models": ["gemma4-it-e4b-FLM", "user.embeddinggemma-300m-GGUF"],
        "approx_size": "~10 GB",
        # The floor every profile shares (issue #1745); the chat model itself
        # loads at its own window, 64K for the NPU twin.
        "min_context_size": 32768,
        # Same as the gaia profile: the daemon and Agent UI the flagship runs in.
        "pip_extras": ["ui"],
        # NPU-specific keys (not present on other profiles):
        "recipe": "flm",
        "backend": "flm:npu",
        "required_device": "amd_npu",
    },
    "all": {
        "description": "All models for all agents",
        "agent": "all",
        "models": None,
        "approx_size": "~26 GB",
        "min_context_size": 32768,  # Max requirement across all agents
        "pip_extras": ["rag"],
    },
}


@dataclass
class InitProgress:
    """Progress information for the init command."""

    step: int
    total_steps: int
    step_name: str
    message: str


@dataclass
class SetupStatus:
    """Result of a read-only `gaia init --check` readiness probe.

    ``reasons`` is empty exactly when ``ready`` is True — each entry names one
    thing `gaia init` would still have to do, in plain language, so a caller
    (the TUI's first-boot gate) can show it verbatim.
    """

    ready: bool
    reasons: list
    #: "setup" when `gaia init` still has work to do, "upgrade" when GAIA can
    #: update an existing embedded Lemonade without downloading models, "server"
    #: when the model server is installed but will not answer, "load" when
    #: everything is downloaded but a model would not load — which re-running
    #: setup cannot fix.
    stage: Optional[str] = None
    #: One ModelLoad per model the load check tried; empty unless ``load=True``.
    models: list = field(default_factory=list)
    #: The profile's GAIA agent is one of the things setup still has to do.
    agent_missing: bool = False
    #: True but worth saying, e.g. no GAIA agent build exists for this PC; never
    #: a step setup could take.
    warnings: list = field(default_factory=list)
    #: There is no native GAIA build for this PC, so chat can't run here.
    no_agent_build: bool = False
    #: The server answers but its model list could not be read, so nothing is
    #: known about which models are on disk.
    model_list_unread: bool = False
    #: The GPU and driver, and any known driver problem
    #: (:meth:`gaia.llm.gpu_drivers.DriverReport.to_json`).
    gpu_driver: Optional[dict] = None

    def to_json(self) -> dict:
        return {
            "ready": self.ready,
            "stage": self.stage,
            "reasons": list(self.reasons),
            "models": [m.__dict__ for m in self.models],
            "agent_missing": self.agent_missing,
            "warnings": list(self.warnings),
            "no_agent_build": self.no_agent_build,
            "model_list_unread": self.model_list_unread,
            "gpu_driver": self.gpu_driver,
        }


@dataclass
class ModelLoad:
    """One model the `--check --load` probe loaded, or failed to."""

    id: str
    role: str  # "chat", "embedding" or "speech"
    size_gb: Optional[float]
    loaded: bool
    error: Optional[str] = None
    #: Whether the server already has it; None when not checked.
    downloaded: Optional[bool] = None
    #: Why it failed, as :func:`kind_of_test_failure` names it; only
    #: ``broken`` says the file itself is bad.
    kind: Optional[str] = None


@dataclass
class ChatModelChoice:
    """Which chat model this machine should run, and why."""

    model_id: str
    #: True when the user set ``default_model``; False when the hardware chose.
    user_set: bool
    #: ``(model_id, reason)`` for each larger default passed over.
    skipped: list
    #: What the machine was judged against; None when the user chose.
    capacity: Optional[MachineCapacity] = None
    #: The pick on capacity alone; differs from ``model_id`` when free memory decided.
    capacity_pick: Optional[str] = None
    #: The smaller default this PC would get now, when an install that already
    #: had Gemma downloaded keeps it instead.
    kept_over: Optional[str] = None
    #: The retired large default this pick replaces as ``default_model``.
    replaces: Optional[str] = None

    @property
    def forced_by_free_memory(self) -> bool:
        """Saved as ``default_model``, or a later check expects the larger model."""
        return bool(self.capacity_pick) and self.capacity_pick != self.model_id


def resolve_init_chat_model(
    client, *, reset_corrupt: bool, enforce_fit: bool, profile: str = "gaia"
) -> ChatModelChoice:
    """The chat model `gaia init` sets up: the user's ``default_model`` when it
    is a local Lemonade model, else the downloaded local model they last
    chatted on, else the largest default that fits this machine once other
    apps keep their share of RAM (:func:`~gaia.llm.lemonade_client.ladder_verdict`),
    unless that is below Gemma and Gemma is already downloaded, which it keeps.

    ``--check`` and ``run()`` both go through here so they can never disagree
    about what "set up" means on this machine. ``reset_corrupt`` is run()'s
    policy (it rewrites a corrupt config); the read-only check raises instead.
    ``enforce_fit`` refuses a user's model that cannot fit — only run(), which
    would download it, needs that; ``--check`` just reports it missing.
    """
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_NAME,
        below_gemma,
        cloud_model_provider,
        recommend_default_chat_model,
        recommend_npu_chat_model,
        runs_on_npu,
    )

    on_npu = profile == "npu"
    try:
        config = GaiaConfig.load()
    except GaiaConfigError as e:
        if not reset_corrupt:
            raise
        log.warning("Ignoring corrupt config; gaia init rewrites it: %s", e)
        config = None
    configured = config.default_model if config else None
    # A Claude or cloud default has nothing to download; the local chat model
    # then follows the hardware, and the user's setting is left as it is.
    # `--profile npu` asks for the NPU, so a GPU default does not hold there;
    # an NPU model picked in the UI holds on every profile.
    is_local = (
        configured
        and not configured.startswith("claude-")
        and not cloud_model_provider(configured)
        and (runs_on_npu(configured) or not on_npu)
    )
    if is_local:
        upgrade = _retired_default_upgrade(client, configured)
        if upgrade is not None:
            return upgrade
        if enforce_fit:
            _refuse_if_it_does_not_fit(client, configured)
        return ChatModelChoice(model_id=configured, user_set=True, skipped=[])
    in_use = _local_model_in_use(client, config, on_npu)
    if in_use:
        return ChatModelChoice(model_id=in_use, user_set=True, skipped=[])
    recommend = recommend_npu_chat_model if on_npu else recommend_default_chat_model
    model_id, skipped, capacity = recommend(client)
    if (
        not on_npu
        and below_gemma(model_id)
        and _gemma_downloaded(client)
        and _gemma_fits(capacity)
    ):
        # Gemma was every PC's default before the ladder went below it, and
        # those installs saved no choice: an update must not take it away.
        return ChatModelChoice(
            model_id=DEFAULT_MODEL_NAME,
            user_set=False,
            skipped=[],
            capacity=capacity,
            kept_over=model_id,
        )
    capacity_pick = (
        recommend_default_chat_model(client, judge_free_memory=False)[0]
        if capacity is not None and not on_npu
        else None
    )
    return ChatModelChoice(
        model_id=model_id,
        user_set=False,
        skipped=skipped,
        capacity=capacity,
        capacity_pick=capacity_pick,
    )


def _retired_default_upgrade(client, configured: str) -> Optional[ChatModelChoice]:
    """Qwen4 for a PC whose saved ``default_model`` is the retired Qwen3.6, where
    the ladder picks Qwen4 now; else None, which keeps Qwen3.6.

    GAIA records nothing about who set ``default_model``, and `gaia init` saved
    Qwen3.6 there on every PC it picked it for, so it reads as the hardware's
    pick. A PC Qwen4 does not fit keeps Qwen3.6, which already runs there. Once
    either Qwen4 build is downloaded the move has happened, so a Qwen3.6 picked
    after it stays.
    """
    from gaia.llm.lemonade_client import (
        LARGE_DEFAULT_MODEL_NAME,
        LOOM_DEFAULT_MODEL_NAME,
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
        recommend_default_chat_model,
    )

    if not model_choice.ids_match(configured, RETIRED_LARGE_DEFAULT_MODEL_NAME):
        return None
    qwen4 = (LARGE_DEFAULT_MODEL_NAME, LOOM_DEFAULT_MODEL_NAME)
    if any(client.check_model_available(m) for m in qwen4):
        return None
    model_id, skipped, capacity = recommend_default_chat_model(client)
    if model_id not in qwen4:
        return None
    return ChatModelChoice(
        model_id=model_id,
        user_set=False,
        skipped=skipped,
        capacity=capacity,
        replaces=configured,
    )


def _gemma_downloaded(client) -> bool:
    """Whether this PC's Lemonade already has Gemma, the pre-ladder default."""
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

    return bool(client.check_model_available(DEFAULT_MODEL_NAME))


def _gemma_fits(capacity) -> bool:
    """Whether Gemma fits this PC at all, tightly included; unknown memory keeps it.

    A kept Gemma that cannot load is worse than the smaller default, so an
    update keeps it only where the setup plan would also call it a fit.
    """
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, find_model_requirement

    if capacity is None:
        return True
    mr = find_model_requirement(DEFAULT_MODEL_NAME)
    fit = model_choice.memory_fit(
        DEFAULT_MODEL_NAME, mr.size_gb if mr else None, capacity
    )
    return fit["fits"] is not False


def _floor_without_room(client, choice: "ChatModelChoice") -> bool:
    """Whether the pick is the ladder's floor on a PC with no room left for it."""
    from gaia.llm.lemonade_client import DEFAULT_MODEL_LADDER, ladder_verdict

    if choice.model_id != DEFAULT_MODEL_LADDER[-1] or choice.capacity is None:
        return False
    fits, _ = ladder_verdict(
        client,
        choice.model_id,
        choice.capacity,
        judge_free_memory=False,
        embedder_available=model_choice.embedder_available(client),
    )
    return fits is False


def _local_model_in_use(client, config, on_npu: bool) -> Optional[str]:
    """The downloaded local model last chatted on, or None.

    Someone who set up on a cloud model and then picked a local one has no
    local ``default_model``; setup must not then demand the hardware defaults.
    """
    from gaia.llm.lemonade_client import cloud_model_provider, runs_on_npu

    model = config.last_model if config else None
    if not model or config.last_provider != "local" or cloud_model_provider(model):
        return None
    if on_npu and not runs_on_npu(model):
        return None
    return model if client.check_model_available(model) else None


def _refuse_if_it_does_not_fit(client, model_id: str) -> None:
    """Raise when a user-chosen model would be downloaded but cannot fit.

    Setup must never download a model the PC cannot run. A model already on
    disk is not a download. A model whose size neither GAIA nor Lemonade knows
    cannot be judged here; Lemonade still refuses one that would not fit the
    disk.
    """
    from gaia.llm.lemonade_client import (
        TINY_DEFAULT_MODEL_NAME,
        _model_ids_match,
        find_model_requirement,
        kv_cache_for,
        listed_download_gb,
        runs_on_npu,
    )
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        check_fit,
        npu_capacity,
        npu_not_ready_reason,
    )

    size = None
    for entry in client.list_models(show_all=True).get("data", []):
        if _model_ids_match(entry.get("id"), model_id):
            if entry.get("downloaded"):
                return
            size = entry.get("size")
            break
    mr = find_model_requirement(model_id)
    size = listed_download_gb(model_id, size) or (mr.size_gb if mr else None)
    if size:
        capacity = capacity_from_system_info(client.get_system_info(timeout=15))
        if runs_on_npu(model_id):
            capacity = npu_capacity(capacity)
            if capacity is None:
                raise ModelFitError(
                    f"default_model {model_id} runs on an AMD NPU, and Lemonade "
                    "reports none on this PC. Choose a GPU model with `gaia config "
                    "set default_model <id>`, then re-run `gaia init`."
                )
            not_ready = npu_not_ready_reason(capacity)
            if not_ready:
                raise ModelFitError(
                    f"default_model {model_id} runs on the NPU. The NPU model "
                    f"{not_ready}. Then re-run `gaia init`, or choose "
                    "a GPU model with `gaia config set default_model <id>`."
                )
        verdict = check_fit(
            float(size),
            capacity,
            (
                kv_cache_for(
                    mr,
                    capacity,
                    size_gb=float(size),
                    embedder_available=mr.model_id != TINY_DEFAULT_MODEL_NAME
                    or model_choice.embedder_available(client),
                )
                if mr
                else 0.0
            ),
        )
        if not verdict.fits:
            raise ModelFitError(
                f"default_model {model_id} will not fit this PC: {verdict.reason}. "
                "Choose a smaller one with `gaia config set default_model <id>` "
                "(`/provider` in the TUI lists what fits), then re-run `gaia init`."
            )


def pending_download_sizes(client, model_ids, full: bool = False) -> dict:
    """GB each model still costs to download: 0.0 when already on disk, None
    when neither Lemonade's catalog nor GAIA's registry knows its size.

    *full* gives a downloaded model's size instead of 0.0."""
    from gaia.llm.lemonade_client import (
        _model_ids_match,
        find_model_requirement,
        listed_download_gb,
    )

    catalog = client.list_models(show_all=True).get("data", [])
    sizes = {}
    for model_id in model_ids:
        entry = next(
            (e for e in catalog if _model_ids_match(e.get("id"), model_id)), None
        )
        if entry and entry.get("downloaded") and not full:
            sizes[model_id] = 0.0
            continue
        size = listed_download_gb(model_id, entry.get("size") if entry else None)
        if not isinstance(size, (int, float)):
            mr = find_model_requirement(model_id)
            size = mr.size_gb if mr else None
        sizes[model_id] = float(size) if isinstance(size, (int, float)) else None
    return sizes


def _model_checkpoint(entry: Optional[dict], model_id: str) -> Optional[str]:
    from gaia.llm.lemonade_client import find_model_requirement

    entry = entry or {}
    checkpoint = entry.get("checkpoint") or (entry.get("checkpoints") or {}).get("main")
    if not checkpoint:
        mr = find_model_requirement(model_id)
        checkpoint = mr.checkpoint if mr else None
    return checkpoint if isinstance(checkpoint, str) and checkpoint else None


def _snapshot_bytes(snapshot: Path, variant: str = "") -> Optional[int]:
    """Bytes in one snapshot: the files its download manifest lists, finished
    or ``.partial``. None when the manifest cannot be read.

    With no manifest (a file copied in, or fetched by another tool), a whole
    ``.gguf`` named for the checkpoint's *variant* counts too: Lemonade uses it
    as it is.
    """
    manifest = snapshot / ".download_manifest.json"
    if not manifest.is_file():
        partial = sum(p.stat().st_size for p in snapshot.rglob("*.partial"))
        # The whole tag: Q4_0 must not count a Q4_0_4_4 file.
        tag = re.compile(rf"(?:^|[-.]){re.escape(variant.lower())}(?=[-.])")
        whole = (
            sum(
                p.stat().st_size
                for p in snapshot.iterdir()
                if p.is_file() and p.suffix == ".gguf" and tag.search(p.name.lower())
            )
            if variant
            else 0
        )
        return partial + whole
    try:
        files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
        names = [f["name"] for f in files]
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("Cannot read Lemonade download manifest %s: %s", manifest, e)
        return None
    total = 0
    for name in names:
        for path in (snapshot / name, snapshot / f"{name}.partial"):
            if path.is_file():
                total += path.stat().st_size
    return total


def _require_home_dir() -> Path:
    """GAIA's home folder, created if missing.

    Raises:
        GaiaConfigError: The path is a file, a symlink loop, or can't be made.
    """
    from gaia.config import GaiaConfigError, gaia_home

    home = gaia_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        is_dir = home.is_dir()
    except FileExistsError:
        is_dir = False
    except OSError as e:
        raise GaiaConfigError(
            f"GAIA keeps its settings in {home}, but can't use that folder ({e}). "
            "Fix or remove it, or set GAIA_HOME to another folder, then run "
            "`gaia init` again."
        ) from e
    if not is_dir:
        what = (
            "a link that doesn't lead to a folder"
            if home.is_symlink()
            else "a file, not a folder"
        )
        raise GaiaConfigError(
            f"GAIA keeps its settings in {home}, but that is {what}. Rename or "
            "remove it, or set GAIA_HOME to another folder, then run `gaia init` "
            "again."
        )
    return home


def _unparsable_config():
    """Why ``config.json`` isn't a JSON object, or None when it is or is absent.

    A file that can't be read at all still raises :class:`GaiaConfigError`.
    """
    from gaia.config import GaiaConfig, GaiaConfigError

    path = GaiaConfig.config_path()
    text = GaiaConfig._read_text(path)
    if text is None:
        return None
    try:
        GaiaConfig._parse_doc(text, path)
    except GaiaConfigError as e:
        return e
    return None


def _is_loopback(base_url: Optional[str]) -> bool:
    from gaia.llm.lemonade_client import _LOOPBACK_HOSTS

    if not isinstance(base_url, str) or not base_url:
        return False
    return urlparse(base_url).hostname in _LOOPBACK_HOSTS


def bytes_already_on_disk(client, model_ids, store_path: Optional[str]) -> dict:
    """Bytes of each model Lemonade's store already holds: finished files and
    the ``.partial`` ones an interrupted pull left. None for a model GAIA
    cannot look up: a store not on this PC, one this user cannot read, or no
    known checkpoint."""
    from gaia.llm.lemonade_client import _model_ids_match

    store = Path(store_path) if store_path else None
    try:
        readable = store is not None and store.is_dir()
        # A local Lemonade creates its store on the first download.
        fresh = (
            store is not None
            and not readable
            and not store.exists()
            and _is_loopback(getattr(client, "base_url", None))
        )
    except OSError as e:
        log.warning("Cannot read Lemonade's model store %s: %s", store, e)
        readable = fresh = False
    if fresh:
        return {m: 0 for m in model_ids}
    if not readable:
        return {m: None for m in model_ids}
    catalog = client.list_models(show_all=True).get("data", [])
    found = {}
    for model_id in model_ids:
        entry = next(
            (e for e in catalog if _model_ids_match(e.get("id"), model_id)), None
        )
        checkpoint = _model_checkpoint(entry, model_id)
        if not checkpoint:
            found[model_id] = None
            continue
        repo, _, variant = checkpoint.partition(":")
        snapshots = store / ("models--" + repo.replace("/", "--")) / "snapshots"
        try:
            counted = (
                [_snapshot_bytes(s, variant) for s in snapshots.iterdir() if s.is_dir()]
                if snapshots.is_dir()
                else []
            )
        except OSError as e:
            log.warning("Cannot read Lemonade's model store %s: %s", snapshots, e)
            found[model_id] = None
            continue
        found[model_id] = None if None in counted else sum(counted)
    return found


def _size_note(size_gb) -> str:
    if size_gb is None:
        return ""
    if size_gb == 0:
        return " (already downloaded)"
    return f" ({size_gb:.1f} GB)"


# Profiles whose chat model follows the hardware. ``minimal`` promises a small
# setup, and the vlm and sd agents pin Gemma themselves.
HARDWARE_CHAT_PROFILES = frozenset({"gaia", "chat", "rag", "all"})


def _pins_gemma(profile: str) -> bool:
    """Minimal, VLM and SD use Gemma even on a PC that can run a larger model."""
    return profile not in HARDWARE_CHAT_PROFILES and profile != "npu"


def with_chat_model(profile: str, model_ids, resolve_chat) -> list:
    """``model_ids`` plus the chat model ``profile`` needs on this machine.

    ``resolve_chat`` returns a :class:`ChatModelChoice`, and is only called for
    hardware-chosen profiles, so the others never probe Lemonade. A chat model
    the hardware picked is added beside Gemma, which the image tools load by
    name, except on a PC too small for Gemma, whose own model reads images. A
    ``default_model`` the user chose replaces Gemma: the image tools then ask
    the user to download Gemma first (:func:`skipped_gemma`).
    """
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_NAME,
        NPU_DEFAULT_MODEL_NAME,
        VISION_CHAT_MODELS,
        _model_ids_match,
        below_gemma,
    )

    ids = list(model_ids)
    if profile == "sd":
        return ids
    if profile == "npu":
        # The pick replaces the floor model; no second model loads beside the NPU.
        chat = resolve_chat().model_id
        ids = [m for m in ids if not _model_ids_match(m, NPU_DEFAULT_MODEL_NAME)]
        return [chat, *(m for m in ids if not _model_ids_match(m, chat))]
    if _pins_gemma(profile):
        chat = DEFAULT_MODEL_NAME
    else:
        choice = resolve_chat()
        chat = choice.model_id
        reads_images_itself = below_gemma(chat) and chat in VISION_CHAT_MODELS
        if reads_images_itself or (
            choice.user_set and not _model_ids_match(chat, DEFAULT_MODEL_NAME)
        ):
            ids = [m for m in ids if not _model_ids_match(m, DEFAULT_MODEL_NAME)]
    if chat not in ids:
        ids.append(chat)
    return ids


def skipped_gemma(profile: str, model_ids) -> bool:
    """Whether *profile* lists Gemma but *model_ids* left it to download on use."""
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

    return DEFAULT_MODEL_NAME in INIT_PROFILES[profile]["models"] and (
        DEFAULT_MODEL_NAME not in model_ids
    )


def configured_server_too_old(health: object, url: str) -> Optional[str]:
    """Why a user-chosen server cannot serve GAIA, or None if it can.

    Shared by `gaia init` and `gaia init --check` so they can never disagree,
    and the same check the client runs before loading a model: a server below
    ``LEMONADE_MIN_VERSION``, or one reporting no version GAIA can read, is
    refused.
    """
    from gaia.llm.lemonade_client import LemonadeVersionError, check_lemonade_version

    version = health.get("version") if isinstance(health, dict) else None
    try:
        check_lemonade_version(version, url)
    except LemonadeVersionError as e:
        return str(e)
    return None


def check_setup_status(
    profile: str = DEFAULT_INIT_PROFILE,
    skip_chat_model: bool = False,
    remote: bool = False,
    load: bool = False,
    chat_model: Optional[str] = None,
) -> SetupStatus:
    """:func:`_check_setup_status`, plus the GPU and driver on every answer."""
    clients: list = []
    status = _check_setup_status(
        profile, skip_chat_model, remote, load, chat_model, _clients=clients
    )
    status.gpu_driver = gpu_driver_report(clients[0] if clients else None).to_json()
    return status


def gpu_driver_report(client):
    """This install's :class:`~gaia.llm.gpu_drivers.DriverReport`.

    *client* is a reachable LemonadeClient, or None; without one, or when its
    ``/system-info`` fails, this PC's own registry stands in.
    """
    from gaia.llm.gpu_drivers import current_driver_report
    from gaia.llm.lemonade_client import LemonadeClientError

    info = None
    if client is not None:
        try:
            # Not get_system_info: offline, Lemonade takes a minute to answer that.
            info = client.get_hardware_info(first_wait=15)
        except LemonadeClientError as e:
            log.warning("GPU driver check: /system-info failed: %s", e)
    return current_driver_report(info)


def _check_setup_status(
    profile: str = DEFAULT_INIT_PROFILE,
    skip_chat_model: bool = False,
    remote: bool = False,
    load: bool = False,
    chat_model: Optional[str] = None,
    _clients: Optional[list] = None,
) -> SetupStatus:
    """Check whether `gaia init --profile <profile>` still has work to do.

    Checks the local engine and supported platforms without downloading
    anything or contacting the Hub. A stopped GAIA Lemonade
    Server is started through the daemon, which every entry point does anyway,
    so a reboot does not read as "needs setup". Checks the SAME real state
    `run()` itself acts on (GAIA's Lemonade Server installed + running,
    required models present) so this can never
    disagree with what `gaia init` would actually do — the alternative, a
    marker file recording "setup ran once", goes stale the moment a model is
    deleted or Lemonade is uninstalled without GAIA's knowledge.

    Args:
        profile: Profile to check (gaia, minimal, chat, rag, all, ...)
        skip_chat_model: Match run()'s --skip-chat-model filtering (Claude
            backend): only the profile's embedding model(s) are required.
        remote: Check the server LEMONADE_BASE_URL names, which must be set.
            A configured URL is checked the same way without it.
        load: Once everything is downloaded, load each model the way the agent
            will — the chat model at its pinned ctx, the embedder with a
            one-word embedding. "Downloaded" is not "works": a model llama.cpp
            cannot load passes the presence check and fails on first use.
        chat_model: The local chat model the session will use, when it is not
            the profile default. It replaces the default in what ``load`` loads;
            setup cannot download it, so it never becomes a download step.

    Returns:
        SetupStatus with ready=True iff nothing below would need to run.
    """
    profile = profile.lower()
    if profile not in INIT_PROFILES:
        valid = ", ".join(INIT_PROFILES.keys())
        raise ValueError(f"Invalid profile '{profile}'. Valid profiles: {valid}")

    from gaia.llm.lemonade_client import (
        LemonadeAuthError,
        LemonadeClient,
        LemonadeClientError,
        ModelListShapeError,
        configured_lemonade_url,
        resolve_lemonade_base_url,
    )

    profile_config = INIT_PROFILES[profile]
    configured = configured_lemonade_url()
    if remote and not configured:
        raise ValueError("--remote needs LEMONADE_BASE_URL set to the server to check.")

    if configured:
        base_url = resolve_lemonade_base_url(configured)
    else:
        from gaia.daemon.errors import DaemonError
        from gaia.llm.lemonade_embedded import EmbeddedLemonade
        from gaia.llm.lemonade_manager import LemonadeManager

        embedded = EmbeddedLemonade()
        try:
            LemonadeManager.start_embedded_if_stopped()
        except DaemonError as e:
            return SetupStatus(
                ready=False,
                reasons=[f"GAIA's Lemonade Server could not be started: {e}"],
                stage="server",
            )
        status = embedded.status()
        if status.unresponsive_pid:
            return SetupStatus(
                ready=False,
                reasons=[
                    f"GAIA's Lemonade Server (pid {status.unresponsive_pid}) "
                    "is running but not answering"
                ],
                stage="server",
            )
        # A new pinned version is an update, not first-run setup: the models stay.
        older = (
            status.version
            if status.running and status.version != embedded.version
            else None if status.installed else embedded.other_installed_version()
        )
        if older:
            return SetupStatus(
                ready=False,
                reasons=[
                    f"GAIA's Lemonade Server is v{older}; this GAIA "
                    f"needs v{embedded.version}"
                ],
                stage="upgrade",
            )
        if not status.installed:
            return SetupStatus(
                ready=False,
                reasons=["GAIA's Lemonade Server is not installed"],
                stage="setup",
            )
        if not status.running:
            return SetupStatus(
                ready=False,
                reasons=["GAIA's Lemonade Server is installed but not running"],
                stage="server",
            )
        base_url = status.base_url

    client = LemonadeClient(base_url=base_url, verbose=False)
    try:
        health = client.health_check()
    except LemonadeClientError as e:
        refused = isinstance(e, LemonadeAuthError) or e.http_status in (401, 403)
        problem = (
            "refused GAIA's key (set LEMONADE_API_KEY to its key)"
            if refused
            else "is not reachable"
        )
        return SetupStatus(
            ready=False,
            reasons=[
                f"Lemonade Server at {redact_url_userinfo(base_url)} {problem}: {e}"
            ],
            stage="server",
        )
    if _clients is not None:
        _clients.append(client)
    if configured:
        too_old = configured_server_too_old(health, base_url)
        if too_old:
            return SetupStatus(ready=False, reasons=[too_old], stage="server")

    # Each model check below reads this list and calls an unreadable one "not downloaded".
    try:
        client.list_models(show_all=True)
    except LemonadeClientError as e:
        return SetupStatus(
            ready=False,
            reasons=[
                "Could not read the model list from "
                f"{redact_url_userinfo(base_url)}: {e}"
            ],
            stage="server",
            model_list_unread=isinstance(e, ModelListShapeError),
        )

    if profile_config["models"]:
        model_ids = list(profile_config["models"])
    else:
        try:
            model_ids = client.get_required_models(profile_config["agent"])
        except LemonadeClientError as e:
            return SetupStatus(
                ready=False,
                reasons=[f"Could not list the models this profile needs: {e}"],
                stage="server",
            )

    chat_choice = None
    if not skip_chat_model:
        resolved = []

        def resolve_chat():
            resolved.append(
                resolve_init_chat_model(
                    client, reset_corrupt=False, enforce_fit=False, profile=profile
                )
            )
            return resolved[-1]

        model_ids = with_chat_model(profile, model_ids, resolve_chat)
        if resolved:
            chat_choice = resolved[-1].model_id
        elif profile not in ("sd", "npu"):
            from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

            chat_choice = DEFAULT_MODEL_NAME

    if skip_chat_model:
        model_ids = [m for m in model_ids if is_embedding_model_id(m)]
    # The user chose not to have these; setup is not waiting on them.
    model_ids, dropped = model_choice.split_skipped(
        model_ids, model_choice.skipped_models()
    )

    reasons = []
    if chat_choice and any(model_choice.ids_match(chat_choice, m) for m in dropped):
        # Loading it on the first chat would make Lemonade pull it unasked.
        reasons.append(
            f"No local chat model: {chat_choice} is skipped. Pick another chat "
            "model (`gaia init --use-model`) or a cloud provider"
        )
    downloaded: Dict[str, bool] = {}
    for model_id in model_ids:
        try:
            available = client.check_model_available(model_id)
        except LemonadeClientError as e:
            reasons.append(f"Could not check model '{model_id}': {e}")
            continue
        downloaded[model_id] = bool(available)
        if not available:
            reasons.append(f"Model '{model_id}' is not downloaded")

    agent_missing = False
    no_agent_build = False
    warnings: list = []
    agent_id = profile_config.get("agent")
    if agent_id in NATIVE_INSTALL_AGENTS and not _agent_ready_for_check(agent_id):
        # Models on the server do not imply the agent.
        command = (
            "gaia init"
            if profile == DEFAULT_INIT_PROFILE
            else f"gaia init --profile {profile}"
        )
        from gaia.daemon.sidecars import gaiacpp_fetch
        from gaia.daemon.sidecars.errors import PlatformError

        try:
            gaiacpp_fetch.asset_name()
        except PlatformError as exc:
            # Other features remain usable on a PC with no published build.
            no_agent_build = True
            from gaia.daemon.sidecars import platform as plat

            warnings.append(
                f"No GAIA agent build for this PC ({plat.current_platform_key()}), "
                f"so chat isn't available here. {exc}"
            )
        else:
            agent_missing = True
            reasons.append(f"The GAIA agent is not installed -- run: {command}")

    if reasons:
        # Sizes let a caller say what the download will cost before it starts;
        # ``downloaded`` lets it leave out models the server already has.
        models = _describe_models(client, model_ids, downloaded) if load else []
        return SetupStatus(
            ready=False,
            reasons=reasons,
            stage="setup",
            models=models,
            agent_missing=agent_missing,
            warnings=warnings,
            no_agent_build=no_agent_build,
        )
    if not load:
        return SetupStatus(
            ready=True, reasons=[], warnings=warnings, no_agent_build=no_agent_build
        )

    if chat_model and not skip_chat_model and not is_embedding_model_id(chat_model):
        model_ids = [m for m in model_ids if is_embedding_model_id(m)] + [chat_model]
    models = [_load_model_once(client, model_id) for model_id in model_ids]
    failed = [m for m in models if not m.loaded]
    if failed:
        return SetupStatus(
            ready=False,
            reasons=[_load_failure_reason(m) for m in failed],
            stage="load",
            models=models,
            warnings=warnings,
            no_agent_build=no_agent_build,
        )
    return SetupStatus(
        ready=True,
        reasons=[],
        models=models,
        warnings=warnings,
        no_agent_build=no_agent_build,
    )


def _native_agent_ready() -> bool:
    from gaia.daemon.sidecars import gaiacpp_fetch

    return gaiacpp_fetch.ready_version() is not None


def _agent_ready_for_check(agent_id: str) -> bool:
    """A Python launcher alone cannot answer a flagship chat."""
    if agent_id != FLAGSHIP_AGENT_ID:
        return InitCommand._is_hub_agent_available(agent_id)
    return _native_agent_ready()


def remaining_download_gb(full_gb, on_disk_bytes) -> Optional[float]:
    """GB still to download: the full size less what an interrupted pull left.

    The setup plan and ``gaia init --check`` both size downloads with this, so
    the two never show different totals for the same models.
    """
    if not isinstance(full_gb, (int, float)):
        return None
    partial_gb = round((on_disk_bytes or 0) / 1e9, 2)
    return round(max(0.0, float(full_gb) - partial_gb), 2)


def _describe_models(client, model_ids, downloaded: Dict[str, bool]) -> list:
    """Each model setup needs, sized the way the setup plan sizes it."""
    from gaia.llm.lemonade_client import LemonadeClientError
    from gaia.llm.model_fit import model_store_free_gb

    missing = [m for m in model_ids if downloaded.get(m) is False]
    on_disk: dict = {}
    if missing:
        try:
            _free, store = model_store_free_gb(client.get_system_info(timeout=15))
            on_disk = bytes_already_on_disk(client, missing, store)
        except LemonadeClientError as e:
            # The sizes are still right for a model with nothing on disk; the
            # reason is logged, and the check's own reasons carry on.
            log.warning("Could not read partial downloads for the check: %s", e)
    return [
        _describe_model(client, m, downloaded.get(m), on_disk.get(m)) for m in model_ids
    ]


def _describe_model(
    client,
    model_id: str,
    downloaded: Optional[bool] = None,
    on_disk_bytes: Optional[int] = None,
) -> "ModelLoad":
    """A model setup needs, its download size, and whether the server has it."""
    from gaia.llm.lemonade_client import LemonadeClientError

    role = _model_role(model_id)
    try:
        size_gb = pending_download_sizes(client, [model_id], full=True)[model_id]
    except LemonadeClientError as e:
        return ModelLoad(model_id, role, None, False, str(e), downloaded)
    if downloaded is False:
        size_gb = remaining_download_gb(size_gb, on_disk_bytes)
    return ModelLoad(model_id, role, size_gb, False, downloaded=downloaded)


def _load_failure_reason(m: "ModelLoad") -> str:
    """One failed load, worded for its kind: only ``broken`` is "would not load"."""
    if m.kind == "memory":
        return (
            f"Model '{m.id}' is downloaded, but this PC didn't have enough free "
            f"memory to load it: {m.error}"
        )
    if m.kind == "memory_in_use":
        return str(m.error)
    if m.kind == "stuck":
        return (
            f"Model '{m.id}' is downloaded, but the model server didn't answer "
            f"while loading it: {m.error}"
        )
    if m.kind == "answer":
        return f"Model '{m.id}' loaded but returned nothing usable: {m.error}"
    if m.kind == "window":
        return (
            f"Model '{m.id}' loaded with a smaller context window than GAIA "
            f"needs: {m.error}"
        )
    return f"Model '{m.id}' is downloaded but would not load: {m.error}"


def _load_model_once(client, model_id: str) -> "ModelLoad":
    """Load one model through the same call the agent's first turn makes."""
    from gaia.llm.lemonade_client import InsufficientMemoryError, LemonadeClientError

    role = _model_role(model_id)
    size_gb = None

    def failed(error) -> "ModelLoad":
        kind = kind_of_test_failure(error)
        return ModelLoad(model_id, role, size_gb, False, str(error), kind=kind)

    try:
        size_gb = client.get_model_info(model_id)["size_gb"]
        if role == "speech":
            silent = _speak_once(client.base_url, model_id)
            if silent is not None:
                return failed(silent)
        elif role == "embedding":
            response = client.embeddings(["ok"], model=model_id, timeout=120)
            data = response.get("data") if isinstance(response, dict) else None
            if not data or not data[0].get("embedding"):
                return failed(WrongAnswer("it returned no embedding"))
        else:
            client._ensure_model_loaded(model_id)  # pylint: disable=protected-access
    except InsufficientMemoryError as e:
        return failed(MemoryShortfall(str(e)))
    except Exception as e:  # pylint: disable=broad-exception-caught
        # Reported as this model's failure, so the caller names it — never a
        # bare traceback that leaves the check unanswered.
        said = (
            str(e) if isinstance(e, LemonadeClientError) else f"{type(e).__name__}: {e}"
        )
        reason = _test_error(e)
        if isinstance(reason, (CheckTimedOut, ServerRefused, MemoryShortfall)):
            return failed(type(reason)(said))
        return failed(said)
    return ModelLoad(model_id, role, size_gb, True)


class MemoryShortfall(str):
    """A verification failure from too little free memory, not a broken model."""

    #: Why, more narrowly than the kind: the Test step words the remedy by it.
    cause: Optional[str] = None


class GraphicsMemoryShortfall(MemoryShortfall):
    """The model server couldn't get graphics memory: another program may hold it."""

    cause = "graphics_memory"


class MemoryInUseShortfall(MemoryShortfall):
    """Memory retry skipped a model that an open chat is streaming on."""

    def __new__(
        cls,
        message: str,
        *,
        models: tuple = (),
        chats: tuple = (),
    ):
        instance = super().__new__(cls, message)
        instance.models = tuple(models)
        instance.chats = tuple(chats)
        return instance


#: ``--agent-only`` kept the installed agent because the hub couldn't be reached.
AGENT_KEPT_EXIT = 5


class CheckTimedOut(str):
    """A verification that never finished, such as a server stuck reloading."""

    cause: Optional[str] = None


class ServerCrashed(CheckTimedOut):
    """The model server died partway through the test: the file loaded, so it isn't broken."""

    cause = "server_crashed"


class WrongAnswer(str):
    """The model loaded but its answer was empty or wrong: not a damaged file."""


class WindowTooSmall(str):
    """The model loaded with a smaller context window than GAIA needs: not a damaged file."""


class ServerRefused(str):
    """The model server wants its admin key for GAIA's load options: not a damaged file."""


#: A failed test's kind, by its error's class. Anything else is "broken": the
#: file itself didn't load, and only that is worth a fresh download.
_TEST_FAILURE_KINDS = (
    (ServerRefused, "refused"),
    (MemoryInUseShortfall, "memory_in_use"),
    (MemoryShortfall, "memory"),
    (CheckTimedOut, "stuck"),
    (WrongAnswer, "answer"),
    (WindowTooSmall, "window"),
)


def kind_of_test_failure(error) -> Optional[str]:
    """``refused``, ``memory_in_use``, ``memory``, ``stuck``, ``answer``, ``window`` or ``broken``; None for no error."""
    if error is None:
        return None
    return next(
        (k for cls, k in _TEST_FAILURE_KINDS if isinstance(error, cls)), "broken"
    )


#: A GPU allocation the driver refused: Windows' STATUS_GRAPHICS_NO_VIDEO_MEMORY,
#: Vulkan's out-of-device-memory, ROCm's out-of-memory.
_GRAPHICS_MEMORY_RE = re.compile(
    r"0xC01E0100|STATUS_GRAPHICS_NO_VIDEO_MEMORY|ErrorOutOfDeviceMemory"
    r"|VK_ERROR_OUT_OF_DEVICE_MEMORY|out of device memory|hipErrorOutOfMemory"
    r"|Device memory allocation of size \d+ failed",
    re.IGNORECASE,
)

#: Lemonade's watchdog reset a backend (loom-serve, llama-server) that died mid-request.
_SERVER_CRASHED_RE = re.compile(
    r"backend_watchdog_reset|backend connection failed during request"
)


def _retryable_backend_unavailable(text: str) -> bool:
    """Lemonade can report a failed restart without naming the watchdog."""
    if not text.startswith("Error in chat completions (status 500)"):
        return False
    # The first colon followed by a space separates the server address
    # (which may include a port) from the complete response body.
    try:
        error = json.loads(text.partition(": ")[2])["error"]
        details = error["details"]
        return (
            error["type"] == "backend_error"
            and error.get("status_code", 500) == 500
            and details["code"] == "backend_unavailable"
            and details["retryable"] is True
        )
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def _test_error(e: Exception, limit: int = 200) -> str:
    """A failed test's reason; a server that stopped answering is not a broken model."""
    import requests

    from gaia.llm.lemonade_client import (
        AdminKeyRequiredError,
        GaiaLemonadeNotAnsweringError,
        LemonadeUnresponsiveError,
    )

    unanswered = (
        GaiaLemonadeNotAnsweringError,
        LemonadeUnresponsiveError,
        requests.ConnectionError,
        requests.Timeout,
        ConnectionError,
        TimeoutError,
    )
    cause: Optional[BaseException] = e
    while cause is not None:
        # Kept whole: the server's refusal names the key that fixes it.
        if isinstance(cause, AdminKeyRequiredError):
            return ServerRefused(str(cause))
        if isinstance(cause, unanswered):
            return CheckTimedOut(f"The model server didn't answer: {str(e)[:limit]}")
        cause = cause.__cause__ or cause.__context__
    text = str(e)
    short = text if len(text) <= limit else text[:limit] + "..."
    # Only the file failing to load is worth a fresh download; these are the server.
    if _GRAPHICS_MEMORY_RE.search(text):
        return GraphicsMemoryShortfall(
            "The model server couldn't get the graphics memory it needed. Another "
            f"program may be using it: {short}"
        )
    if _SERVER_CRASHED_RE.search(text) or _retryable_backend_unavailable(text):
        return ServerCrashed(f"The model server stopped during the test: {short}")
    return short


#: A model gets this long to load and answer, plus _TEST_S_PER_GB per GB of size.
_TEST_MIN_S = 300
_TEST_S_PER_GB = 15

#: Asked of the vision test's solid red image.
_VISION_PROMPT = "What color is this image? Answer with one word."


def _test_limit_s(model_id: str) -> int:
    from gaia.llm.lemonade_client import find_model_requirement

    requirement = find_model_requirement(model_id)
    size_gb = requirement.size_gb if requirement and requirement.size_gb else 0
    return max(_TEST_MIN_S, int(size_gb * _TEST_S_PER_GB))


def _solid_red_png(width: int = 1264, height: int = 791) -> bytes:
    """A PNG with one known answer, built here so the test needs no image library.

    Its default size is just under the million pixels GAIA sends a picture at
    (``MAX_MODEL_IMAGE_PIXELS``), so a model that can't take a real screenshot
    fails this test instead of passing on a thumbnail.
    """

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + b"\xdc\x14\x14" * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def _tone_wav(path: str, seconds: float = 1.0, rate: int = 16000) -> None:
    """A 16 kHz mono tone: a valid request for the speech-to-text test."""
    frames = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(rate * seconds))
    )
    with wave.Wave_write(path) as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)


def _hf_hub_cache() -> str:
    """Where Lemonade keeps downloaded models: the Hugging Face hub cache."""
    from gaia.llm.models_folder import chosen_models_folder

    chosen = chosen_models_folder()
    if chosen:
        return str(chosen)
    if os.environ.get("HF_HUB_CACHE"):
        return os.environ["HF_HUB_CACHE"]
    if os.environ.get("HF_HOME"):
        return os.path.join(os.environ["HF_HOME"], "hub")
    return os.path.expanduser("~/.cache/huggingface/hub")


class _DownloadProgress:
    """Draws a model pull's streamed events as a live progress bar.

    As a context manager it also watches for a download that stops moving,
    which Lemonade reports with silence while it retries.
    """

    REDRAW_S = 0.2
    #: Seconds without new bytes before saying so, as in the Agent UI and TUI.
    STALL_NOTICE_S = 15
    STALL_CHECK_S = 1.0

    def __init__(
        self,
        console,
        model_id: str,
        warn: Callable[[str], None] = print,
        success: Callable[[str], None] = print,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.console = console
        self.model_id = model_id
        self.events = 0
        self.reported_error = False
        self._warn = warn
        self._success = success
        self._clock = clock
        self._last_bytes = 0
        self._last_time = clock()
        self._drawn_at = None
        self._shown: Optional[Tuple[int, int, int]] = None
        self._speed_mbps = 0.0
        self._file: Optional[str] = None
        self._file_done = 0
        self._file_total = 0
        # None until the first bytes are reported: nothing to stall before that.
        self._moved_at: Optional[float] = None
        self._stalled = False
        self._explained = False
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._watcher: Optional[threading.Thread] = None

    def __enter__(self) -> "_DownloadProgress":
        self._watcher = threading.Thread(
            target=self._watch, name="gaia-download-stall", daemon=True
        )
        self._watcher.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._closed.set()
        self._watcher.join()

    @property
    def watching(self) -> bool:
        return self._watcher is not None and self._watcher.is_alive()

    def _watch(self) -> None:
        while not self._closed.wait(self.STALL_CHECK_S):
            self.check_stall()

    def check_stall(self) -> None:
        """Say once that the download stopped moving."""
        with self._lock:
            if self._stalled or self._moved_at is None:
                return
            # Lemonade is also silent for minutes while it hashes a finished file.
            if self._file_total and self._file_done >= self._file_total:
                return
            if self._clock() - self._moved_at < self.STALL_NOTICE_S:
                return
            self._stalled = True
            self._speed_mbps = 0.0
            if self._shown is not None:
                self._draw(*self._shown)
                print()  # end the in-place progress line
            if self._explained:
                self._warn(f"No data for {self.STALL_NOTICE_S} seconds. Still trying…")
                return
            self._explained = True
            self._warn(
                f"No data for {self.STALL_NOTICE_S} seconds: the connection seems "
                "to have dropped. GAIA keeps trying, and the download resumes "
                "where it stopped. Ctrl+C is safe: what has downloaded is kept."
            )

    def _track(self, event: dict, now: float) -> None:
        """Note whether *event* brought new bytes; retries repeat the last count."""
        name, done = event.get("file") or "", event.get("bytes_downloaded") or 0
        new_file = name != self._file
        if new_file:
            self._file, self._file_total = name, 0
        # Mid-file events can carry bytes_total 0, so keep the largest seen.
        self._file_total = max(self._file_total, event.get("bytes_total") or 0)
        moved = new_file or done > self._file_done
        self._file_done = done
        if not moved:
            return
        self._moved_at = now
        if self._stalled:
            self._stalled = False
            self._last_bytes, self._last_time = done, now
            self._success("Connection is back. The download resumed.")

    def _draw(self, percent: int, done: int, total: int) -> None:
        self._shown = (percent, done, total)
        self.console.print_download_progress(
            percent=percent,
            bytes_downloaded=done,
            bytes_total=total,
            speed_mbps=self._speed_mbps,
        )

    def __call__(self, event: dict) -> None:
        with self._lock:
            self._on_event(event)

    def _on_event(self, event: dict) -> None:
        self.events += 1
        kind = event.get("event")
        if kind == "progress":
            done = event.get("bytes_downloaded", 0)
            total = event.get("bytes_total", 0)
            now = self._clock()
            self._track(event, now)
            if self._stalled:
                return
            # A resume first reports the part on disk as if it were the whole file.
            if done == total < self._file_total:
                return
            # Lemonade streams thousands of events, many for 0-byte metadata.
            if not total or (
                self._drawn_at is not None and now - self._drawn_at < self.REDRAW_S
            ):
                return
            if now - self._last_time > 0.5 and done > self._last_bytes:
                self._speed_mbps = (
                    (done - self._last_bytes) / (now - self._last_time) / 1000**2
                )
                self._last_bytes, self._last_time = done, now
            self._drawn_at = now
            self._draw(int(event.get("percent", 0)), done, total)
        elif kind == "complete" and self._drawn_at is not None:
            print()  # end the in-place progress line
        elif kind == "error":
            self.reported_error = True
            self.console.print_download_error(
                event.get("error", "unknown error"), self.model_id
            )


def _failure_kind(exc: BaseException) -> str:
    """``transient`` when running setup again may get past *exc*, ``no_release``
    when this GAIA release has no gaiacpp to download, ``custom_build`` when
    GAIA is a build of your own with none, else ``other``."""
    from gaia.daemon.sidecars.errors import KIND_CUSTOM_BUILD, KIND_NO_RELEASE
    from gaia.hub import prerelease

    kind = getattr(exc, "kind", None)
    if kind in (KIND_NO_RELEASE, KIND_CUSTOM_BUILD):
        return kind
    return "transient" if prerelease.is_transient_failure(exc) else "other"


class InitEvents:
    """``gaia init --progress-json``: one JSON object per stdout line.

    The desktop installer reads these to show the model download live. Every
    object has an ``event`` key; human output still prints around them.
    """

    def __init__(self, enabled: bool = False, stream=None):
        self.enabled = enabled
        self._stream = stream
        #: Set while an in-place progress bar has not ended its line.
        self.line_open = False

    def emit(self, event: str, **fields) -> None:
        if not self.enabled:
            return
        stream = self._stream or sys.stdout
        start = "\n" if self.line_open else ""
        self.line_open = False
        stream.write(start + json.dumps({"event": event, **fields}) + "\n")
        stream.flush()


class _JsonDownloadProgress:
    """Reports a model pull's streamed events as ``progress`` JSON lines.

    Lemonade reports bytes per file, so a model's bytes are the files already
    finished plus the one in flight.
    """

    EMIT_S = 0.5
    SPEED_WINDOW_S = 2.0

    def __init__(
        self,
        console,
        events: InitEvents,
        model_id: str,
        index: int,
        count: int,
        planned_bytes: Optional[int] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.console = console
        self.emitter = events
        self.model_id = model_id
        self.index = index
        self.count = count
        self.planned_bytes = planned_bytes
        self.events = 0
        self.reported_error = False
        self.bytes_done = 0
        self.bytes_total = planned_bytes or 0
        self.speed_bps = 0.0
        self._clock = clock
        self._tally_bytes = DownloadTally(planned_bytes)
        self._emitted_at = None
        self._window = None

    def __call__(self, event: dict) -> None:
        self.events += 1
        kind = event.get("event")
        if kind == "progress":
            self._tally(event)
            now = self._clock()
            if self._emitted_at is not None and now - self._emitted_at < self.EMIT_S:
                return
            self._emitted_at = now
            self._emit()
        elif kind == "error":
            self.reported_error = True
            message = str(event.get("error") or "unknown error")
            self.console.print_download_error(message, self.model_id)
            self.emitter.emit("error", model=self.model_id, message=message)

    def _tally(self, event: dict) -> None:
        self._tally_bytes.add(event)
        self.bytes_done = self._tally_bytes.bytes_done
        self.bytes_total = self._tally_bytes.bytes_total
        now = self._clock()
        # From the first event, so bytes a resumed pull already had don't count.
        if self._window is None:
            self._window = (now, self.bytes_done)
        started, start_bytes = self._window
        if now - started >= self.SPEED_WINDOW_S:
            self.speed_bps = max(0.0, (self.bytes_done - start_bytes) / (now - started))
            self._window = (now, self.bytes_done)

    def _emit(self) -> None:
        self.emitter.emit(
            "progress",
            model=self.model_id,
            index=self.index,
            count=self.count,
            bytes_done=self.bytes_done,
            bytes_total=self.bytes_total,
            speed_bps=round(self.speed_bps),
        )


def _gb_to_bytes(size_gb) -> Optional[int]:
    return int(size_gb * 1e9) if isinstance(size_gb, (int, float)) else None


class InitCommand:
    """
    Main handler for the `gaia init` command.

    Orchestrates the full initialization workflow:
    1. Install and start GAIA's embedded Lemonade Server
    2. Download models for profile
    3. Verify setup
    """

    # Per-model context verification state, set dynamically during model
    # verification. Declared here (without assignment) so its *absence* on the
    # instance keeps meaning "verification not attempted" while satisfying the
    # pylint attribute-defined-outside-init check.
    _ctx_verified: "Optional[int]"

    def __init__(
        self,
        profile: str = DEFAULT_INIT_PROFILE,
        skip_models: bool = False,
        force_reinstall: bool = False,
        force_models: bool = False,
        yes: bool = False,
        verbose: bool = False,
        remote: bool = False,
        skip_webui_build: bool = False,
        skip_pip_extras: bool = False,
        skip_chat_model: bool = False,
        progress_callback: Optional[Callable[[InitProgress], None]] = None,
        lemonade_url: Optional[str] = None,
        gaia_lemonade: bool = False,
        progress_json: bool = False,
        allow_low_disk: bool = False,
        keep_trying: bool = False,
        extra_models: Optional[list] = None,
        server_only: bool = False,
        choose_model: Optional[Callable[[], Optional[int]]] = None,
        vulkan_coopmat: Optional[str] = None,
    ):
        """
        Initialize the init command.

        Args:
            profile: Profile to initialize (minimal, chat, rag, all)
            skip_models: Skip model downloads
            force_reinstall: Reinstall GAIA's embedded Lemonade Server
            force_models: Force re-download models even if already available
            yes: Skip confirmation prompts
            verbose: Enable verbose output
            remote: Use the Lemonade Server LEMONADE_BASE_URL names instead
                of GAIA's own; set automatically for a non-local URL
            skip_webui_build: Skip the Agent UI frontend build step entirely
                (same-day escape hatch if the Node preflight ever false-positives;
                same effect as setting GAIA_SKIP_WEBUI_BUILD)
            skip_pip_extras: Install no Python packages; the desktop app ships
                its own, and the Agent UI's setup never pip-installs
            skip_chat_model: Skip the profile's chat LLM (e.g. Gemma-4-E4B-it-GGUF)
                while still downloading any embedding model it declares. For a
                session whose inference runs on Anthropic's Claude API instead of
                the local backend: the chat model would never be used, but
                RAG/memory/code-index embeddings have no Claude equivalent and
                still need Lemonade's embedder (see hub/agents/gaia/python/
                gaiapy/stdio.py). Ignored when skip_models is already set.
            progress_callback: Optional callback for progress updates
            lemonade_url: Use the Lemonade Server the user already runs at
                this URL, and save that choice; GAIA installs no server.
            gaia_lemonade: Use GAIA's own Lemonade, and save that choice.
            progress_json: Also print step and download progress as JSON
                lines (see InitEvents), for the desktop installer.
            allow_low_disk: Download even when it would leave the model store
                less than DISK_RESERVE_GB free, instead of stopping.
            keep_trying: When a download's connection drops, retry it for up
                to two minutes before failing.
            extra_models: Models to download beside the profile's, e.g. the
                vision model when ``default_model`` replaced it.
            server_only: Start the model server and stop, fetching nothing
                else, so the user can choose before anything downloads.
            choose_model: Saves the chat model asked for. Called once the
                server is up, which judging its fit needs; returns the exit
                code to stop with, or None to go on.
        """
        if lemonade_url and gaia_lemonade:
            raise ValueError(
                "Choose one: --lemonade-url uses your Lemonade Server, "
                "--gaia-lemonade uses GAIA's own."
            )
        self.lemonade_url = lemonade_url
        self.gaia_lemonade = gaia_lemonade
        self._chose_now = False
        # GAIA's own was chosen; saved only once that server is running.
        self._gaia_choice_pending = False
        self._server_failure_kind: Optional[str] = None
        self.profile = profile.lower()
        # This machine's chat model, resolved once so download and verify agree.
        self._chat_choice: Optional[ChatModelChoice] = None
        # Set once that model is confirmed on disk; only then is it recorded.
        self._chat_model_ready = False
        # Cleared when setup's verify step fails; nothing unverified is
        # pinned as everyone's default.
        self._setup_verified = True
        self.skip_models = skip_models
        self.skip_webui_build = skip_webui_build
        # The frozen app bundles its packages and has no pip to add more.
        self.skip_pip_extras = skip_pip_extras or is_frozen()
        self.force_reinstall = force_reinstall
        self.force_models = force_models
        self.yes = yes
        self.verbose = verbose
        self.remote = remote
        self.skip_chat_model = skip_chat_model
        self.allow_low_disk = allow_low_disk
        self.keep_trying = keep_trying
        self.extra_models = list(extra_models or [])
        self.server_only = server_only
        self._choose_model = choose_model
        if vulkan_coopmat not in (None, "on", "off", "auto"):
            raise ValueError(
                f"--vulkan-coopmat takes on, off or auto, not {vulkan_coopmat!r}"
            )
        self.vulkan_coopmat = vulkan_coopmat
        # Models in skipped_models that this run left out.
        self._skipped_now: list = []
        self.progress_callback = progress_callback
        self.events = InitEvents(progress_json)

        # A configured server is someone else's to run; init only checks it.
        # An explicit choice is applied first, in run(), so a broken saved
        # setting can't stop the flag that fixes it.
        from gaia.llm.lemonade_client import configured_lemonade_url

        self._lemonade_base_url = None
        if not (lemonade_url or gaia_lemonade):
            if _unparsable_config() is None:
                self._lemonade_base_url = configured_lemonade_url()
            else:
                # The file holds no choice (run() sets it aside); the env still does.
                from gaia.llm.lemonade_choice import _raw_env_url

                self._lemonade_base_url = _raw_env_url()
        if self.remote and not self._lemonade_base_url:
            raise ValueError(
                "--remote needs LEMONADE_BASE_URL set to the server to use, e.g. "
                "LEMONADE_BASE_URL=http://<host>:13305. Without it, drop --remote "
                "and `gaia init` sets up GAIA's own Lemonade Server."
            )
        if self._lemonade_base_url:
            hostname = urlparse(self._lemonade_base_url).hostname or "localhost"
            if hostname not in ("localhost", "127.0.0.1", "::1"):
                self.remote = True

        # Validate profile
        if self.profile not in INIT_PROFILES:
            valid = ", ".join(INIT_PROFILES.keys())
            raise ValueError(f"Invalid profile '{profile}'. Valid profiles: {valid}")

        # Initialize Rich console if available (before installer for console pass-through)
        self.console = Console() if RICH_AVAILABLE else None

        # Initialize AgentConsole for formatted output
        self.agent_console = AgentConsole()

        # Context verification state. _ctx_verified is set per-model during
        # verification (only for LLM models with a min context size); its
        # absence means verification was not attempted for that model.
        self._ctx_warning = None
        # Set when the release has no native build for this machine:
        # setup is otherwise done, and nothing the user runs can change that.
        self._no_agent_build_for_machine = False
        # Set when a runtime step failed and the agent installs on the way out.
        self._runtime_failed = False
        # Set when a --skip-chat-model setup went on without the backend or embedder.
        self._local_models_off = False
        # Set when a --skip-chat-model setup had every local model skipped by the user.
        self._local_models_skipped = False
        # Why the agent could not be checked or installed, for refresh_agent().
        self._agent_problem: Optional[str] = None
        # "transient" when running setup again may fix _agent_problem, else "other".
        self._agent_problem_kind = "other"
        # The working agent stayed because the hub couldn't be asked about it.
        self._agent_kept = False
        # Why gaiacpp, the GAIA agent here, is still missing after its step.
        self._native_problem: Optional[str] = None

    def _print(self, message: str, end: str = "\n"):
        """Print message to stdout."""
        if RICH_AVAILABLE and self.console:
            if end == "":
                # Rich drops the \r a progress redraw starts with, so the redraws pile up.
                self.console.file.write(message)
                self.console.file.flush()
            else:
                self.console.print(message)
        else:
            print(message, end=end, flush=True)

    def _print_header(self):
        """Print initialization header."""
        if RICH_AVAILABLE and self.console:
            self.console.print()
            self.console.print(
                Panel(
                    "[bold cyan]GAIA Initialization[/bold cyan]",
                    border_style="cyan",
                    padding=(0, 2),
                    # Setup runs this unwrapped at 1000 columns; size the box to its text.
                    expand=False,
                )
            )
            self.console.print()
        else:
            self._print("")
            self._print("=" * 60)
            self._print("  GAIA Initialization")
            self._print("=" * 60)
            self._print("")

    def _print_step(self, step: int, total: int, message: str):
        """Print step header."""
        self.events.emit("step", step=step, total=total, message=message)
        if RICH_AVAILABLE and self.console:
            # Escape the message so brackets in it (e.g. "[rag]") aren't eaten
            # as Rich markup tags.
            self.console.print(
                f"[bold blue]Step {step}/{total}:[/bold blue] {rich_escape(message)}"
            )
        else:
            self._print(f"Step {step}/{total}: {message}")

    def _print_success(self, message: str):
        """Print success message."""
        if RICH_AVAILABLE and self.console:
            self.console.print(f"   [green]✓[/green] {rich_escape(message)}")
        else:
            self._print(f"   ✓ {message}")

    def _print_warning(self, message: str):
        """Print warning message."""
        if RICH_AVAILABLE and self.console:
            self.console.print(f"   [yellow]⚠️  {rich_escape(message)}[/yellow]")
        else:
            self._print(f"   ⚠️  {message}")

    def _print_error(self, message: str):
        """Print error message."""
        if RICH_AVAILABLE and self.console:
            self.console.print(f"   [red]❌ {rich_escape(message)}[/red]")
        else:
            self._print(f"   ❌ {message}")

    def _prompt_yes_no(self, prompt: str, default: bool = True) -> bool:
        """
        Prompt user for yes/no confirmation.

        Args:
            prompt: Question to ask
            default: Default answer if user presses enter

        Returns:
            True for yes, False for no
        """
        if self.yes:
            return True

        if default:
            suffix = "[bold green]Y[/bold green]/n" if RICH_AVAILABLE else "[Y/n]"
        else:
            suffix = "y/[bold green]N[/bold green]" if RICH_AVAILABLE else "[y/N]"

        try:
            if RICH_AVAILABLE and self.console:
                self.console.print(f"   {prompt} [{suffix}]: ", end="")
                response = input().strip().lower()
            else:
                response = input(f"   {prompt} {suffix}: ").strip().lower()

            if not response:
                return default
            return response in ("y", "yes")
        except EOFError:
            self._print("")
            return False

    def _download_progress(self, downloaded: int, total: int):
        """Callback for download progress."""
        if total > 0:
            percent = (downloaded / total) * 100
            bar_width = 20
            filled = int(bar_width * downloaded / total)
            bar = "=" * filled + "-" * (bar_width - filled)
            size_str = f"{downloaded / 1024 / 1024:.1f} MB"
            if total > 0:
                size_str += f"/{total / 1024 / 1024:.1f} MB"
            self._print(f"\r   [{bar}] {percent:.0f}% ({size_str})", end="")
            self.events.line_open = True

    @staticmethod
    def _tui_command() -> Optional[str]:
        """The Terminal UI's command if it is on PATH or in GAIA's own bin dir.

        It is ``gaia-cli``; an install from before that name has ``gaia-tui``.
        """
        from gaia.config import gaia_home

        suffix = ".exe" if sys.platform == "win32" else ""
        install_dir = (
            InitCommand._nsis_install_dir() if sys.platform == "win32" else None
        )
        for command in ("gaia-cli", "gaia-tui"):
            if shutil.which(command) is not None:
                return command
            if (gaia_home() / "bin" / f"{command}{suffix}").is_file():
                return command
            if (
                install_dir is not None
                and (install_dir / f"{command}{suffix}").is_file()
            ):
                return command
        return None

    @staticmethod
    def _nsis_install_dir() -> Optional[Path]:
        """Where the Windows installer put gaia-cli.exe (installer/nsis/gaia.nsi)."""
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\AMD\GAIA", 0, winreg.KEY_READ
            ) as key:
                value, _kind = winreg.QueryValueEx(key, "InstallDir")
            return Path(value)
        except FileNotFoundError:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                return None
            # The installer's own default InstallDir.
            return Path(local_app_data) / "Programs" / "GAIA"

    def _install_pip_extras(self) -> bool:
        """
        Install pip extras required by the current profile.

        Returns:
            True on success or if no extras needed, False on failure.
        """
        profile_config = INIT_PROFILES[self.profile]
        pip_extras = profile_config.get("pip_extras", [])
        if not pip_extras:
            return True

        extras_str = ",".join(pip_extras)
        install_args = gaia_extra_requirements(pip_extras)
        try:
            frontend = resolve_pip_frontend()
        except PackageInstallerUnavailableError as e:
            self._print_error(f"Could not install [{extras_str}] extras: {e}")
            return False

        argv = [*frontend.argv, *install_args]
        retry = format_command([*frontend.display, *install_args])
        self._print_success(f"Installing extras: {extras_str}")
        log.debug("Installing extras: %s", argv)
        try:
            result = subprocess.run(  # noqa: S603 - argv is constructed, not shell
                argv, capture_output=True, text=True, check=False, timeout=900
            )
        except subprocess.TimeoutExpired:
            self._print_error(
                f"Installing [{extras_str}] extras timed out after 15 minutes. "
                f"Check your network, then run `{retry}` and re-run `gaia init`."
            )
            return False
        except OSError as e:
            self._print_error(
                f"Could not run the package installer ({argv[0]}): {e}. "
                f"Fix it, then run `{retry}` and re-run `gaia init`."
            )
            return False

        if result.returncode != 0:
            output = (result.stderr or result.stdout or "").strip()
            tail = "\n".join(output.splitlines()[-20:]) or "(no output)"
            self._print_error(
                f"Installing [{extras_str}] extras failed (exit "
                f"{result.returncode}). The '{self.profile}' profile needs them.\n"
                f"{tail}\n"
                f"Fix the error above, then run `{retry}` and re-run `gaia init`."
            )
            return False

        self._print_success(f"Installed [{extras_str}] dependencies")
        return True

    def _set_aside_unreadable_config(self) -> None:
        """Move a config.json that won't parse out of the way, keeping a copy.

        Every later step reads the config, and init is the recovery path. A
        file that parses but holds a bad value still stops setup, naming it.
        """
        from gaia.config import GaiaConfig, GaiaConfigError

        reason = _unparsable_config()
        if reason is None:
            return
        path = GaiaConfig.config_path()
        kept = path.with_name(path.name + ".unreadable")
        try:
            path.replace(kept)
        except OSError as e:
            raise GaiaConfigError(
                f"{reason} gaia init couldn't move it aside to {kept} ({e}); "
                "delete or fix it, then run `gaia init` again."
            ) from e
        self._print_warning(
            f"Your GAIA settings at {path} couldn't be read, so setup starts "
            f"from defaults. The old file is kept at {kept}."
        )

    def run(self) -> int:
        """
        Execute the initialization workflow.

        Returns:
            Exit code (0 for success, non-zero for failure)
        """
        # No one to answer prompts non-interactively -- refuse instead of
        # silently declining every one and claiming a setup that never ran.
        if not self.yes and not stdin_is_tty():
            print(
                f"Error: refusing to run 'gaia init --profile {self.profile}' "
                "non-interactively without --yes.\n"
                "Pass --yes to auto-confirm setup prompts (add --skip-models "
                "to also skip downloading models).",
                file=sys.stderr,
            )
            return 1

        self._print_header()
        try:
            with self._setup_lock():
                return self._run_setup()
        except KeyboardInterrupt:
            self._print("")
            self._print("Initialization cancelled by user.")
            return 130

    @contextmanager
    def _setup_lock(self):
        """Hold ``init.lock`` in GAIA's home for the whole run; wait while
        another setup has it.

        Two setups at once (the Agent UI's and a terminal's) would unpack
        GAIA's Lemonade into the same folder and download each model twice.
        """
        from gaia.daemon.lock import try_lock, unlock

        path = _require_home_dir() / "init.lock"
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if not try_lock(fd):
                self._print_warning(
                    "Another GAIA setup is running on this PC (the Agent UI's "
                    "setup or `gaia init` in another terminal). Waiting for it "
                    "to finish; press Ctrl+C to stop waiting."
                )
                while not try_lock(fd):
                    time.sleep(1)
            try:
                yield
            finally:
                unlock(fd)
        finally:
            os.close(fd)

    def _run_setup(self) -> int:
        """Every step of :meth:`run` after the header, under the setup lock."""
        self._set_aside_unreadable_config()

        profile_config = INIT_PROFILES[self.profile]
        has_pip_extras = (
            bool(profile_config.get("pip_extras")) and not self.skip_pip_extras
        )
        # Data-driven scope (#2358): keyed off the declared agent, not a
        # hardcoded profile-name literal, so it never touches profiles for
        # agents outside the catalog (chat/sd/vlm/...), each of which
        # has its own, separately-owned install lifecycle.
        installs_agent = profile_config.get("agent") in NATIVE_INSTALL_AGENTS

        _webui_src = Path(__file__).resolve().parent.parent / "apps" / "webui" / "src"
        _is_dev_install = _webui_src.is_dir()
        _runs_webui_build = _is_dev_install and not self.skip_webui_build

        has_device_check = bool(profile_config.get("required_device"))
        has_backend_install = bool(profile_config.get("backend"))

        total_steps = 3 if not self.skip_models else 2
        if has_device_check:
            total_steps += 1
        if has_backend_install:
            total_steps += 1
        if has_pip_extras:
            total_steps += 1
        if installs_agent:
            total_steps += 1
        if _runs_webui_build:
            total_steps += 1

        try:
            if self.vulkan_coopmat:
                # Saved before the server starts, which is when it applies.
                self._save_vulkan_coopmat(self.vulkan_coopmat)
            step_num = 1
            if not self._choose_lemonade():
                return self._fail_before_agent(installs_agent)
            self._print_step(step_num, total_steps, "Starting Lemonade Server...")
            self._component("server", "active")
            if not self._ensure_lemonade_ready():
                self._component("server", "failed", kind=self._server_failure_kind)
                return self._fail_before_agent(installs_agent)
            self._component("server", "done")
            self._check_gpu_driver()
            if self._choose_model is not None:
                refused = self._choose_model()
                if refused is not None:
                    return refused
            if self.server_only:
                return 0

            # NPU-specific: Detect hardware
            if has_device_check:
                step_num += 1
                self._print("")
                self._print_step(step_num, total_steps, "Detecting NPU hardware...")
                if not self._check_device_available():
                    return self._fail_before_agent(installs_agent)

            # NPU-specific: Install backend
            if has_backend_install:
                step_num += 1
                self._print("")
                backend_spec = profile_config.get("backend", "")
                self._print_step(
                    step_num,
                    total_steps,
                    f"Installing {backend_spec} backend...",
                )
                if not self._install_backend():
                    return self._fail_before_agent(installs_agent)
                if self.profile == "npu":
                    self._offer_memlock_fix_for_npu_profile()

            # Any PC with an NPU gets its backend, so the NPU models show up in
            # the model pickers without a separate profile.
            if not has_backend_install and self.profile in HARDWARE_CHAT_PROFILES:
                self._enable_npu_if_present()
            if self._no_local_model_wanted():
                self._local_models_skipped = True
                self._print(
                    "   Skipped the llama.cpp backend: chat runs in the cloud and the "
                    "memory model is turned off, so nothing runs on this PC. Memory "
                    "and document search stay off until you add the memory model "
                    "(Agent UI: Settings > Models > Model provider)."
                )
            else:
                self._component("backend", "active")
                if self._ensure_llamacpp_backend():
                    self._component("backend", "done")
                else:
                    self._component("backend", "failed")
                    if not self.skip_chat_model:
                        return self._fail_before_agent(installs_agent)
                    self._continue_without_local_models("the llama.cpp backend")

            # Step 3+: Download models (unless skipped)
            if not self.skip_models:
                step_num += 1
                self._print("")
                self._print_step(
                    step_num,
                    total_steps,
                    f"Downloading models for '{self.profile}' profile...",
                )
                if self._local_models_off:
                    self._print(
                        "   Skipped: nothing local can run without the backend."
                    )
                elif not self._download_models():
                    # A refused --force-models is a wrong command, not a download
                    # that failed, so it still stops the run.
                    if not self.skip_chat_model or self._force_models_refused():
                        return self._fail_before_agent(installs_agent)
                    self._continue_without_local_models("the embedding model")

            # Install pip extras (after models, before verify)
            if has_pip_extras:
                step_num += 1
                self._print("")
                self._print_step(
                    step_num, total_steps, "Installing Python dependencies..."
                )
                self._component("packages", "active")
                if not self._install_pip_extras():
                    self._component("packages", "failed")
                    return self._fail_before_agent(installs_agent)
                self._component("packages", "done")

            # The chat engine is independent of the active Python environment.
            # Both the CLI and the desktop show its own failure on this row.
            if installs_agent:
                step_num += 1
                self._print("")
                self._print_step(
                    step_num,
                    total_steps,
                    f"Checking {profile_config['agent']} agent installation...",
                )
                self._component("agent", "active")
                try:
                    self._ensure_profile_agent()
                except Exception as exc:  # re-raised; the row first learns its kind
                    self._component("agent", "failed", kind=_failure_kind(exc))
                    raise
                agent_state = self._agent_component_state()
                self._component(
                    "agent",
                    agent_state,
                    kind=self._agent_problem_kind if agent_state == "failed" else None,
                )

            # Build Agent UI frontend (dev/source installs only). No
            # try/except here: ensure_webui_built() never raises for an
            # expected toolchain/version/build failure -- it reports those
            # via webui_build_result.status, checked below.
            webui_build_result = None
            if _runs_webui_build:
                step_num += 1
                self._print("")
                self._print_step(step_num, total_steps, "Building Agent UI frontend...")
                from gaia.ui.build import ensure_webui_built

                webui_build_result = ensure_webui_built(
                    log_fn=self._print, warn_fn=self._print_warning
                )
                # Suppress the success line when OK carries a message (the
                # stale-but-usable-dist outcome) -- printing "ready" right
                # under a build-failure warning is the muted version of the
                # bug this issue exists to fix.
                if (
                    webui_build_result.status == WebuiBuildStatus.OK
                    and not webui_build_result.message
                ):
                    self._print_success("Agent UI frontend ready")

            # Final step: Verify setup
            step_num += 1
            self._print("")
            self._print_step(step_num, total_steps, "Verifying setup...")
            verify_ok = self._verify_setup()
            self._setup_verified = verify_ok

            # Saved even when verification fails -- the models may be fine.
            # Persist profile choice to ~/.gaia/config.json
            try:
                from gaia.config import GaiaConfig

                # Read under the lock, so a default_model another process saved
                # during this long-running init survives. init is the recovery
                # path, so a corrupt file is reset rather than left in place.
                GaiaConfig.update(
                    self._apply_profile_to,
                    on_unreadable=lambda e: self._print_warning(
                        f"Resetting unreadable config: {e}"
                    ),
                )
            except Exception as e:
                self._print_error(
                    f"Failed to save profile '{self.profile}' to "
                    f"~/.gaia/config.json: {e}. Setup otherwise completed, but "
                    "GAIA will fall back to its default profile until this is "
                    "fixed -- re-run `gaia init` or `gaia config set profile "
                    f"{self.profile}` once the cause is resolved."
                )
                return 1

            if not verify_ok:
                return 1

            # A hard Agent UI build failure means the profile's UI isn't
            # usable -- don't report plain success for it. Config persistence
            # above already ran, since it doesn't depend on the frontend
            # build. The build step above
            # already printed the actionable message via warn_fn; don't
            # repeat the full paragraph, just name the outcome.
            if webui_build_result is not None and webui_build_result.status in (
                WebuiBuildStatus.NODE_TOO_OLD,
                WebuiBuildStatus.BUILD_FAILED,
            ):
                self._print_error("Agent UI frontend build failed -- see above.")
                return 1

            return 0 if self._print_completion() else 1

        except KeyboardInterrupt:
            self._print("")
            self._print("Initialization cancelled by user.")
            return 130
        except Exception as e:
            self._print_error(f"Unexpected error: {e}")
            if self.verbose:
                import traceback

                traceback.print_exc()
            return 1

    def _continue_without_local_models(self, missing: str) -> None:
        """Warn that a setup with no local chat model goes on without *missing*.

        Nothing local answers chat there, so only memory and document search wait.
        """
        self._local_models_off = True
        self._print_warning(
            f"Setup could not get {missing}. This setup has no local chat model, "
            "so it continues; memory and document search will not work until it "
            f"is installed. Run `{self._rerun_command()} --skip-chat-model` again to "
            "install it."
        )

    def _fail_before_agent(self, installs_agent: bool) -> int:
        """Exit 1 for a failed runtime step, installing the profile's agent first.

        The agent download needs neither Lemonade nor the models. Without it the
        Agent UI cannot start a chat at all, even once the runtime is fixed, so a
        Lemonade or model failure must not also leave the agent missing. An agent
        install failure here is reported as a second error, after the first.
        """
        if installs_agent and not self.server_only:
            self._runtime_failed = True
            self._print("")
            self._print(
                "   Setup did not finish; installing the 'gaia' agent anyway..."
            )
            self._ensure_profile_agent()
            if self._native_problem:
                self._print_error(
                    f"The GAIA agent did not install either: {self._native_problem}"
                )
            else:
                self._print_error(
                    "Setup did not finish: fix the problem above, then run "
                    f"`{self._rerun_command()}` again."
                )
        return 1

    def _choose_lemonade(self) -> bool:
        """Settle which Lemonade this machine uses before anything is installed.

        An explicit ``--lemonade-url`` / ``--gaia-lemonade`` is saved as given.
        Otherwise, on a first setup (no choice saved, GAIA's own not installed,
        no ``LEMONADE_BASE_URL``), a new-enough Lemonade already answering on
        this machine is offered. ``--yes`` never adopts one on its own: it
        installs GAIA's as before and says how to switch.

        Returns:
            False after printing why the chosen server can't be used.
        """
        from gaia.llm import lemonade_choice as choice
        from gaia.llm.lemonade_client import configured_lemonade_url

        try:
            if self.gaia_lemonade:
                self._gaia_choice_pending = True
                self._print("   Using GAIA's own Lemonade Server.")
            elif self.lemonade_url:
                if not self._adopt_external(self.lemonade_url):
                    return False
            elif self._should_offer_existing():
                found = choice.detect_running_lemonade()
                if found is not None and not self._offer_existing(found):
                    return False
        except choice.LemonadeChoiceError as e:
            self._print_error(str(e))
            return False
        if not self._tell_daemon():
            return False
        # GAIA's own, chosen but not yet running, wins over a saved server;
        # LEMONADE_BASE_URL still wins over both.
        if self._gaia_choice_pending and choice.env_override_note() is None:
            self._lemonade_base_url = None
        else:
            self._lemonade_base_url = configured_lemonade_url()
        if self._lemonade_base_url:
            hostname = urlparse(self._lemonade_base_url).hostname or "localhost"
            if hostname not in ("localhost", "127.0.0.1", "::1"):
                self.remote = True
        return True

    def _tell_daemon(self) -> bool:
        """A running daemon must stop (or start) GAIA's own server to match."""
        from gaia.daemon.errors import DaemonError
        from gaia.llm.lemonade_choice import apply_to_daemon

        if not (self.lemonade_url or self._chose_now) or self._gaia_choice_pending:
            return True
        try:
            apply_to_daemon()
        except DaemonError as e:
            self._print_error(f"Saved, but the running GAIA daemon did not switch: {e}")
            return False
        return True

    def _should_offer_existing(self) -> bool:
        from gaia.llm.lemonade_choice import saved_mode
        from gaia.llm.lemonade_embedded import EmbeddedLemonade

        return (
            not self._lemonade_base_url
            and saved_mode() is None
            and not EmbeddedLemonade().is_installed()
        )

    def _offer_existing(self, found) -> bool:
        """Offer the Lemonade found running; save the answer either way."""
        from gaia.llm import lemonade_choice as choice

        if found.status == choice.TOO_OLD:
            self._print(f"   {found.message()}")
            self._print("   Setting up GAIA's own Lemonade Server instead.")
            return True
        label = (
            f"Lemonade Server v{found.version}"
            if found.version
            else "A Lemonade Server"
        )
        if self.yes:
            self._print(
                f"   {label} is already running at {found.url}. GAIA is setting "
                "up its own; to use yours instead, run: "
                f"gaia lemonade connect {found.url}"
            )
            return True
        self._print(f"   {label} is already running at {found.url}.")
        self._print(
            "   GAIA can use it instead of installing its own, so this PC keeps "
            "one server and one copy of each model."
        )
        self._chose_now = True
        if self._prompt_yes_no("Use your Lemonade Server?", default=True):
            return self._adopt_external(found.url)
        self._gaia_choice_pending = True
        self._print("   Setting up GAIA's own Lemonade Server.")
        return True

    def _adopt_external(self, url: str) -> bool:
        """Save the user's server as GAIA's, asking for its key if it needs one."""
        from gaia.llm import lemonade_choice as choice

        # GAIA's own exported key (env.sh) must never go to someone else's server.
        own = os.environ.get("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
        key = None if own else os.environ.get("LEMONADE_API_KEY", "").strip() or None
        result = choice.probe(url, key)
        if result.status == choice.NEEDS_KEY and not self.yes and stdin_is_tty():
            import getpass

            self._print(f"   {result.message()}")
            key = getpass.getpass("   API key: ").strip() or None
            result = choice.probe(url, key)
        if not result.usable:
            self._print_error(result.message())
            return False
        choice.use_external(result.url, key)
        self._print_success(
            f"Using your Lemonade Server v{result.version} at {result.url} "
            "(saved). GAIA will not install or start its own."
        )
        self._print(
            "   GAIA registers its embedding model there and loads its models "
            "there; it does not change the server's own settings. To go back: "
            "gaia config set lemonade_mode gaia"
        )
        return True

    @staticmethod
    def _uses_saved_server() -> bool:
        from gaia.llm.lemonade_choice import external_mode_active

        return external_mode_active()

    def _on_users_server(self) -> bool:
        """A Lemonade the user runs, where GAIA installs and changes nothing."""
        return self._uses_saved_server() or bool(self._lemonade_base_url)

    def _ensure_lemonade_ready(self) -> bool:
        """Get a Lemonade Server answering: the configured one, or GAIA's own.

        ``LEMONADE_BASE_URL`` names a server someone else runs, so init only
        checks it. Otherwise init installs and starts GAIA's embedded Lemonade,
        which needs no admin rights and never touches a system-wide install.

        Returns:
            True when a server is up, False after printing why it is not.
        """
        self._server_failure_kind = None
        if self._lemonade_base_url:
            return self._check_configured_server()
        return self._start_embedded_server()

    def _check_configured_server(self) -> bool:
        """Check the server ``LEMONADE_BASE_URL`` names: reachable and new enough."""
        from gaia.llm.lemonade_choice import switch_back_hint
        from gaia.llm.lemonade_client import (
            LemonadeAuthError,
            LemonadeClient,
            LemonadeClientError,
            resolve_lemonade_base_url,
        )

        url = resolve_lemonade_base_url(self._lemonade_base_url)
        try:
            health = LemonadeClient(base_url=url, verbose=self.verbose).health_check()
        except LemonadeClientError as e:
            if isinstance(e, LemonadeAuthError) or e.http_status in (401, 403):
                self._print_error(f"Lemonade Server at {url} refused GAIA's key: {e}")
                self._print(
                    "   Set LEMONADE_API_KEY to that server's key, or "
                    f"{switch_back_hint()}."
                )
            else:
                self._print_error(f"Lemonade Server at {url} is not reachable: {e}")
                self._print(f"   Start that server, or {switch_back_hint()}.")
            return False

        too_old = configured_server_too_old(health, url)
        if too_old:
            self._print_error(too_old)
            self._print(f"   Or {switch_back_hint()}.")
            return False

        version = health.get("version") if isinstance(health, dict) else None
        label = f"Lemonade Server v{version}" if version else "Lemonade Server"
        self._print_success(f"Using {label} at {url}")
        return True

    def _start_embedded_server(self) -> bool:
        """Install GAIA's embedded Lemonade if needed, then start it.

        Init is the recovery path, so it also replaces an instance running an
        older version and one that stopped answering. The new version is
        installed before the old one is stopped, so a failed download leaves
        the old server running.
        """
        from gaia.llm.lemonade_embedded import (
            EmbeddedLemonade,
            EmbeddedLemonadeError,
            EmbeddedLemonadeExitedError,
            FedoraOpenSSL3Missing,
        )

        embedded = EmbeddedLemonade(progress_callback=self._download_progress)
        try:
            # is_installed() checks this version's own dist dir, so an older
            # binary left on disk after a version change does not count.
            installed_now = False
            if not self.force_reinstall and not embedded.is_installed():
                self._install_embedded(embedded)
                installed_now = True

            current = embedded.status()
            ready = current.running and current.version == embedded.version
            if not ready or self.force_reinstall:
                # Its shutdown stops the server it owns, so re-read the status.
                if not self._replace_outdated_daemon():
                    return False
                current = embedded.status()

            if current.unresponsive_pid:
                self._print(
                    f"   Lemonade Server (pid {current.unresponsive_pid}) stopped "
                    "answering -- restarting it..."
                )
                embedded.stop()
            elif current.running and self.force_reinstall:
                self._print("   Stopping Lemonade Server to reinstall it...")
                embedded.stop()

            if self.force_reinstall:
                # A reinstall overwrites the running version's files.
                self._install_embedded(embedded)

            # Stopped only now: a failed download must leave the old server up.
            if current.running and current.version != embedded.version:
                self._print(
                    f"   Replacing Lemonade Server v{current.version} with "
                    f"v{embedded.version}..."
                )
                embedded.stop()

            try:
                status = embedded.start(install_if_missing=False)
            except (EmbeddedLemonadeExitedError, OSError) as e:
                if installed_now or self.force_reinstall:
                    raise
                # Only lemond's presence marks it installed; damaged files
                # otherwise fail every run the same way.
                self._print_warning(
                    f"Lemonade Server v{embedded.version} didn't start; "
                    "reinstalling it in case its files are damaged..."
                )
                try:
                    self._install_embedded(embedded, force=True)
                    status = embedded.start(install_if_missing=False)
                except (EmbeddedLemonadeError, OSError) as again:
                    raise EmbeddedLemonadeError(
                        f"{e}\nReinstalling it didn't help: {again}"
                    ) from again
        except (EmbeddedLemonadeError, OSError) as e:
            self._print_error(str(e))
            if isinstance(e, FedoraOpenSSL3Missing):
                self._server_failure_kind = (
                    "fedora_openssl3_ostree" if e.ostree else "fedora_openssl3"
                )
                self.events.emit("error", message=str(e))
            return False

        self._print_success(
            f"Lemonade Server v{status.version} running on port {status.port}"
        )
        if self._gaia_choice_pending:
            # Saved only now: until it runs, "GAIA's own" would name nothing.
            from gaia.llm.lemonade_choice import use_gaia

            use_gaia()
            self._gaia_choice_pending = False
            self._print_success("Saved: GAIA uses its own Lemonade Server.")
        self._hand_server_to_daemon()
        return True

    def _install_embedded(self, embedded, force: bool = False) -> None:
        self._print(f"   Downloading Lemonade Server v{embedded.version}...")
        embedded.install(force=force or self.force_reinstall)
        self._print("")
        self._print_success(
            f"Installed Lemonade Server v{embedded.version} in {embedded.dist_dir}"
        )

    def _replace_outdated_daemon(self) -> bool:
        """Stop a daemon left over from the previous release before the swap.

        Left running, it would start its own release's Lemonade Server again
        as soon as init stopped it.

        Returns:
            True when no outdated daemon is left, False after printing why.
        """
        from gaia.daemon import client as daemon_client
        from gaia.daemon.errors import DaemonError

        try:
            why = daemon_client.replace_outdated_daemon()
        except DaemonError as e:
            self._print_error(str(e))
            return False
        if why:
            self._print(
                f"   Stopped GAIA's out-of-date background service ({why}); "
                "it restarts on this release."
            )
        return True

    def _hand_server_to_daemon(self) -> None:
        """Make the GAIA daemon the owner of the server init just started.

        The daemon then stops it with ``gaia daemon stop`` or after the idle
        timeout, instead of it running until the next reboot. Init registers as
        a client so the idle timeout cannot fire during a long model download.
        """
        from gaia.daemon import client as daemon_client
        from gaia.daemon.errors import DaemonError
        from gaia.llm.lemonade_service import hold_lemonade_open

        try:
            daemon_client.ensure_lemonade()
            hold_lemonade_open("cli", "gaia init")
        except DaemonError as e:
            self._print_warning(
                "The GAIA daemon could not take over Lemonade Server, so it keeps "
                f"running until you run `gaia lemonade embedded stop`: {e}"
            )

    def _server_problem_hint(self) -> str:
        """Where to look when the server misbehaves after it started."""
        if self._lemonade_base_url:
            return f"Check the Lemonade Server at {self._lemonade_base_url}."
        from gaia.llm.lemonade_embedded import EmbeddedLemonade

        server = EmbeddedLemonade()
        read_log = f"Read {server.log_path} for the server's own error."
        ca_problem = server.ca_problem()
        return f"{ca_problem} {read_log}" if ca_problem else read_log

    def _check_device_available(self) -> bool:
        """Check that the required hardware device is available.

        Only called for profiles with a ``required_device`` key (e.g. NPU).
        Fails loudly if the device is not detected — no silent fallback.

        Returns:
            True if device is available, False on failure.
        """
        profile_config = INIT_PROFILES[self.profile]
        required = profile_config.get("required_device")
        if not required:
            return True

        from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

        try:
            client = LemonadeClient(verbose=self.verbose)
            sysinfo = client.get_system_info()
            devices = sysinfo.get("devices", {})

            device_info = devices.get(required, {})
            available = device_info.get("available", False)

            if available:
                name = device_info.get("name", required)
                self._print_success(f"Detected: {name}")
                return True

            # Device not available — actionable error
            device_label = required.replace("amd_", "AMD ").upper()
            self._print_error(
                f"No {device_label} detected. "
                f"The '{self.profile}' profile requires {device_label} hardware "
                f"(Ryzen AI 300/400/Max series with XDNA2)."
            )
            self._print_error("Run 'gaia init' for GPU-based setup instead.")
            return False
        except LemonadeClientError as e:
            self._print_error(f"Lemonade Server could not report the hardware: {e}")
            self._print_error(self._server_problem_hint())
            return False

    def _enable_npu_if_present(self) -> None:
        """Install Lemonade's NPU backend when Lemonade reports an NPU.

        The NPU models are an option beside the GPU default, so a PC whose
        backend will not install still finishes setup — with a warning that
        says the NPU models will not be offered and how to retry.
        """
        from gaia.llm import npu_linux
        from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

        try:
            info = LemonadeClient(verbose=self.verbose).get_system_info()
            devices = info.get("devices", {})
        except LemonadeClientError as e:
            self._print_warning(
                f"Could not ask Lemonade whether this PC has an NPU ({e}), so the "
                "NPU models will not be offered. Re-run `gaia init` to retry."
            )
            return
        npu = devices.get("amd_npu")
        if not (isinstance(npu, dict) and npu.get("available")):
            return
        self._print(f"   NPU detected: {npu.get('name', 'AMD NPU')}")
        if self._on_users_server():
            self._print(
                "   Your Lemonade Server is yours to set up, so GAIA does not install "
                "its NPU backend. To use the NPU models, install the 'flm:npu' "
                "backend in Lemonade."
            )
            return
        if not self._install_backend("flm:npu", "flm"):
            self._print_warning(
                "The NPU models will not be offered until Lemonade's NPU backend "
                "installs. Re-run `gaia init` to retry."
            )
            return
        problems = npu_linux.check(info)
        if self._offer_memlock_fix(problems):
            problems = npu_linux.check(info)
        if problems:
            self._print_warning(
                "The NPU models will not be offered until this PC is set up to run "
                "them:"
            )
            for problem in problems:
                self._print_warning(f"  - {problem.title} {problem.fix}")
            self._print_warning(
                "See https://amd-gaia.ai/docs/guides/npu#linux, then re-run "
                "`gaia init`."
            )

    def _offer_memlock_fix_for_npu_profile(self) -> None:
        """``--profile npu``: offer the locked-memory fix before the NPU model is
        judged, so the fit check that follows doesn't stop on it unasked."""
        from gaia.llm import npu_linux
        from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

        # Nobody to ask: the fit check that follows says what is missing.
        if self.yes or not stdin_is_tty() or not npu_linux._on_linux():
            return
        try:
            info = LemonadeClient(verbose=self.verbose).get_system_info()
        except LemonadeClientError as e:
            self._print_warning(
                f"Could not ask Lemonade about this PC's NPU ({e}), so the "
                "locked-memory check is skipped. If the NPU model will not load, "
                "see https://amd-gaia.ai/docs/guides/npu#linux and re-run "
                "`gaia init --profile npu`."
            )
            return
        self._offer_memlock_fix(npu_linux.check(info))

    def _offer_memlock_fix(self, problems) -> bool:
        """Raise the locked-memory limit FastFlowLM needs, when someone is here
        to enter the administrator password. True once it is in place."""
        from gaia.llm import npu_linux

        wanted = any(
            p.code == npu_linux.MEMLOCK and dict(p.params).get("fix") == "apply"
            for p in problems
        )
        if not wanted or self.yes or not stdin_is_tty():
            return False
        if not self._prompt_yes_no(
            "The NPU needs an unlimited locked-memory limit. Raise it now? It asks "
            "for the administrator password, and applies after a restart"
        ):
            return False
        try:
            npu_linux.apply_memlock_fix()
        except npu_linux.MemlockFixError as e:
            self._print_warning(str(e))
            return False
        self._print_success(
            "Locked-memory limit raised. Restart the PC, then the NPU models are "
            "offered."
        )
        return True

    def _component(
        self, component: str, state: str, kind: Optional[str] = None
    ) -> None:
        """Report one piece setup fetches: ``active``, ``done`` or ``failed``.

        A failed piece can carry a reason such as ``transient`` or ``fedora_openssl3``.
        """
        if kind is None:
            self.events.emit("component", component=component, state=state)
        else:
            self.events.emit("component", component=component, state=state, kind=kind)

    def _ensure_llamacpp_backend(self) -> bool:
        """Fetch the llama.cpp backend now, not unannounced inside the first load.

        Skipped on a server the user runs: GAIA changes nothing there.
        """
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import LemonadeClient
        from gaia.llm.model_server_info import (
            available_llamacpp_backends,
            llamacpp_recipe,
        )

        if self.skip_models or self._on_users_server():
            return True
        client = LemonadeClient(verbose=self.verbose)
        system_info = client.get_system_info()
        saved = GaiaConfig.load().llamacpp_backend
        # Keep a backend the user already chose (e.g. ROCm or CPU) instead of
        # overwriting it back to Vulkan.
        if saved:
            # A server that reports no backend list can't say the saved one won't run.
            reported = llamacpp_recipe(system_info).get("backends")
            runnable = {
                b["name"].lower()
                for b in available_llamacpp_backends(system_info, experimental=True)
            }
            if reported and saved not in runnable:
                self._print_error(
                    f"llama.cpp's '{saved}' backend, saved as llamacpp_backend in "
                    "~/.gaia/config.json, isn't one Lemonade can run on this PC. Run "
                    "`gaia config set llamacpp_backend auto` to let Lemonade pick, or "
                    "choose another in Settings → Advanced → Model server, then run "
                    "`gaia init` again."
                )
                return False
            return self._install_backend(f"llamacpp:{saved}", "llamacpp")
        # Vulkan is the GPU backend GAIA has tested: fetch it, and make it GAIA's choice.
        tested = [
            b["name"]
            for b in available_llamacpp_backends(system_info, experimental=False)
        ]
        if tested:
            backend = tested[0]
            GaiaConfig.save_key("llamacpp_backend", backend)
            return self._install_backend(f"llamacpp:{backend}", "llamacpp")
        backend = client._default_llamacpp_backend()
        if not backend:
            return True
        self._print_warning(
            f"Lemonade offers no backend GAIA has tested on this PC, so models run on "
            f"its '{backend}' backend."
        )
        return self._install_backend(f"llamacpp:{backend}", "llamacpp")

    def _install_backend(
        self, backend_spec: Optional[str] = None, recipe: Optional[str] = None
    ) -> bool:
        """Install a Lemonade backend: *backend_spec*, else the current profile's.

        Checks recipe status first to skip if already installed.

        Returns:
            True if backend is ready, False on failure.
        """
        profile_config = INIT_PROFILES[self.profile]
        backend_spec = backend_spec or profile_config.get("backend")
        if not backend_spec:
            return True

        from gaia.llm.lemonade_client import (
            NPU_BACKEND_INSTALL_TIMEOUT,
            LemonadeClient,
            LemonadeClientError,
            npu_runtime_not_ready,
            split_backend_spec,
        )

        try:
            client = LemonadeClient(verbose=self.verbose)

            spec_recipe, backend_key = split_backend_spec(backend_spec)

            # Check if already installed via recipe status
            recipe_name = recipe or profile_config.get("recipe", spec_recipe)
            recipe_status = client.get_recipe_status(recipe_name)

            backend_info = {}
            if recipe_status:
                backends = recipe_status.get("backends", {})
                backend_info = backends.get(backend_key, {})

                if backend_info.get("state") == "installed":
                    self._print_success(f"Backend '{backend_spec}' already installed")
                    return True

            # Install the backend
            self._print(f"   Installing backend: {backend_spec}...")
            if spec_recipe == "flm":
                # A stale FLM backend hides every NPU model, so check it updated.
                status = client.install_backend_current(
                    backend_spec, timeout=NPU_BACKEND_INSTALL_TIMEOUT
                )
                if status.get("state") != "installed":
                    self._print_error(npu_runtime_not_ready(status))
                    return False
            else:
                # An older llama.cpp still runs models, so a failed update warns.
                had_build = backend_info.get("state") in (
                    "update_required",
                    "update_available",
                )
                try:
                    status = client.install_backend_current(backend_spec)
                except LemonadeClientError as e:
                    if not had_build:
                        raise
                    self._warn_kept_backend(backend_spec, backend_info, e)
                    return True
                # A Lemonade that reports no state is taken at its word, as before.
                state = status.get("state") if isinstance(status, dict) else None
                if state not in (None, "installed"):
                    if not had_build:
                        self._print_error(
                            f"Backend '{backend_spec}' isn't ready after installing "
                            f"it ({state}). "
                            f"{self._server_problem_hint()}"
                        )
                        return False
                    self._warn_kept_backend(backend_spec, status, None)
                    return True
            self._print_success(f"Backend '{backend_spec}' installed")
            return True

        except LemonadeClientError as e:
            self._print_error(f"Failed to install backend '{backend_spec}': {e}")
            self._print_error(self._server_problem_hint())
            return False

    def _warn_kept_backend(self, backend_spec, backend_info, error) -> None:
        """Say Lemonade kept an older build of *backend_spec*, and why."""
        version = str(backend_info.get("version") or "").strip()
        build = f"its older build {version}" if version else "its older build"
        why = f": {error}" if error else ""
        self._print_warning(
            f"Backend '{backend_spec}' wasn't updated, so Lemonade keeps {build} "
            f"({backend_info.get('state')}){why}. Models still run on it. Check "
            "that this PC can reach github.com, then run `gaia init` again to "
            "update it."
        )

    def _apply_profile_to(self, config) -> None:
        """Record this profile, its device and the chat model setup chose."""
        config.profile = self.profile
        if self.profile == "npu":
            config.default_device = "npu"
        elif not (self.profile == "gaia" and config.default_device == "npu"):
            # The app runs "gaia" on every PC; the device picks the embedder,
            # and changing it clears every memory vector.
            config.default_device = "gpu"
        self._record_chat_choice(config)

    def _record_chat_choice(self, config) -> None:
        """Save a hardware-picked chat model as ``default_model`` so every agent
        resolves to it. Never overwrites a model the user chose, except the
        retired large default (:func:`_retired_default_upgrade`) and under
        ``--profile npu``: asking for the NPU is the choice, so its model
        replaces a local ``default_model`` and ``last_model``, the one the Agent
        UI and TUI start on. A Claude or cloud model is left as it is.
        Records nothing when the pick is Gemma, which every agent already
        defaults to (unless free memory forced it), when setup did not
        download it (declined, or ``--skip-models``), or when setup could not
        verify it, unless the pick is smaller than Gemma or the NPU's.
        """
        from gaia.llm.lemonade_client import (
            DEFAULT_MODEL_NAME,
            below_gemma,
            cloud_model_provider,
            runs_on_npu,
        )

        choice = self._chat_choice
        if choice is None:
            return
        # An undownloaded default would make every agent's first load fail.
        if not self._chat_model_ready:
            return
        # A failed verify records nothing, except a downloaded pick no agent
        # would fall back to: a small PC's, or the NPU's (its device is saved).
        npu_pick = self.profile == "npu" and runs_on_npu(choice.model_id)
        if not self._setup_verified and not (below_gemma(choice.model_id) or npu_pick):
            return

        def replaceable(model_id) -> bool:
            return not model_id or not (
                model_id.startswith("claude-") or cloud_model_provider(model_id)
            )

        if npu_pick:
            if replaceable(config.default_model):
                config.default_model = choice.model_id
            if replaceable(config.last_model):
                config.last_model = choice.model_id
                config.last_provider = "local"
            return
        if choice.replaces and model_choice.ids_match(
            config.default_model, choice.replaces
        ):
            config.default_model = choice.model_id
            # Chat would otherwise reopen on the retired model it was left on.
            if model_choice.ids_match(config.last_model, choice.replaces):
                config.last_model = choice.model_id
            return
        if choice.user_set or config.default_model:
            return
        if choice.model_id != DEFAULT_MODEL_NAME or choice.forced_by_free_memory:
            config.default_model = choice.model_id

    def _save_vulkan_coopmat(self, value: str) -> None:
        from gaia.config import GaiaConfig

        GaiaConfig.save_key("vulkan_coopmat", value)

    def _check_gpu_driver(self) -> None:
        """Name the GPU and driver, and say what GAIA does about a known problem.

        On GAIA's own server with the problem not worked around, offers to turn
        Vulkan cooperative matrix off (``--yes`` and a closed stdin decline:
        the user set it on).
        """
        from gaia.llm.gpu_drivers import (
            AMD_DRIVER_DOWNLOAD_URL,
            COOPMAT_ENV,
            apply_vulkan_coopmat,
        )
        from gaia.llm.lemonade_client import LemonadeClient

        if apply_vulkan_coopmat():
            self._print_success(
                "Restarted Lemonade Server with the new vulkan_coopmat setting"
            )
        report = gpu_driver_report(LemonadeClient(verbose=self.verbose))
        if not report.issues:
            self._print(f"   {report.summary()}")
            return
        issue = report.issues[0]
        self._print_warning(report.summary())
        self._print(
            "   Fix: update the AMD graphics driver (AMD Software: Adrenalin "
            f"Edition) to {issue.known_good_driver} or newer: "
            f"{AMD_DRIVER_DOWNLOAD_URL}"
        )
        if report.workaround_in_effect or not issue.coopmat_workaround:
            return
        if not report.gaia_server:
            self._print(
                f"   Until then, start your Lemonade Server with {COOPMAT_ENV}=1 "
                "set, or models may crash on their first reply."
            )
            return
        if self.vulkan_coopmat == "on" or self.yes or not stdin_is_tty():
            self._print(
                "   vulkan_coopmat is on, so models may crash on their first "
                "reply. `gaia init --vulkan-coopmat auto` turns it off for this "
                "driver."
            )
            return
        if self._prompt_yes_no(
            "Use the slower, safe GPU setting (Vulkan cooperative matrix off) "
            "until the driver is updated?",
            default=True,
        ):
            self._save_vulkan_coopmat("off")
            if apply_vulkan_coopmat():
                self._print_success("Restarted Lemonade Server with it off")

    def _chat_model_choice(self, client) -> "ChatModelChoice":
        """This machine's :class:`ChatModelChoice`; says why on first resolution."""
        self._chat_model(client)
        return self._chat_choice

    def _chat_model(self, client) -> str:
        """This machine's chat model; says why on first resolution."""
        if self._chat_choice is None and _pins_gemma(self.profile):
            # Picking by hardware here can make verification download and
            # preload a larger model that was never in the install plan.
            from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

            self._chat_choice = ChatModelChoice(
                model_id=DEFAULT_MODEL_NAME, user_set=False, skipped=[]
            )
        if self._chat_choice is None:
            choice = resolve_init_chat_model(
                client, reset_corrupt=True, enforce_fit=True, profile=self.profile
            )
            self._chat_choice = choice
            if choice.user_set:
                self._print(
                    f"   Chat model: {choice.model_id} (default_model in ~/.gaia/config.json)"
                )
            elif choice.kept_over:
                self._print(
                    f"   Chat model: {choice.model_id} (already downloaded, kept). "
                    f"{choice.kept_over} leaves other apps more memory on this PC: "
                    f"`gaia init --use-model {choice.kept_over}`"
                )
            else:
                cap = with_app_headroom(choice.capacity) if choice.capacity else None
                kept = (
                    f" once {format_gb(cap.kept_for_apps_gb)} GB is kept for other apps"
                    if cap and cap.kept_for_apps_gb
                    else ""
                )
                where = (
                    f" — this PC has {format_gb(cap.memory_gb)} GB for models"
                    f"{kept} ({cap.memory_source})"
                    if cap
                    else ""
                )
                if cap and _floor_without_room(client, choice):
                    where = (
                        ", the smallest model GAIA offers. This PC has "
                        f"{format_gb(cap.memory_gb)} GB for models after allowing "
                        "for other apps. Even this model exceeds that budget "
                        "and may slow down your PC or fail to load. You can "
                        "skip local downloads with `gaia init --skip-models` "
                        "and choose a cloud model in the Agent UI."
                    )
                self._print(f"   Chat model: {choice.model_id}{where}")
                for skipped_id, reason in choice.skipped:
                    self._print(f"   Not using {skipped_id}: {reason}")
            if self.skip_models:
                self._print(
                    "   Not downloaded (--skip-models). Run `gaia init` without it "
                    "to download, or pick a cloud model in the Agent UI."
                )
        return self._chat_choice.model_id

    def _ready_chat_engine(self, client) -> bool:
        """Install the engine the chat model runs on before downloading it.

        When that fails on a model GAIA picked, setup says so and moves to the
        next model on the ladder; on a model the user chose, setup stops.
        False when setup should stop.
        """
        from dataclasses import replace

        from gaia.llm.lemonade_client import (
            EngineBackendError,
            recommend_default_chat_model,
        )

        if self.profile not in HARDWARE_CHAT_PROFILES:
            return True
        choice = self._chat_model_choice(client)
        if client.check_model_available(choice.model_id):
            return True
        try:
            client.ensure_engine_backend(choice.model_id)
            return True
        except EngineBackendError as e:
            failed, why = choice.model_id, str(e)
        if choice.user_set:
            message = (
                f"{why} You chose {failed} as default_model; run "
                f"`{self._rerun_command()}` again later, or choose another model "
                "with `gaia init --use-model <id>`."
            )
            self._print_error(message)
            self.events.emit("error", model=failed, message=message)
            return False
        # No ladder pick needs an engine install today (Loom is experimental,
        # so only a user's choice); kept for an engine a future pick needs.
        ruled_out = {failed: why}
        model_id, skipped, capacity = recommend_default_chat_model(
            client, ruled_out=ruled_out
        )
        capacity_pick = recommend_default_chat_model(
            client, judge_free_memory=False, ruled_out=ruled_out
        )[0]
        self._chat_choice = replace(
            choice,
            model_id=model_id,
            skipped=skipped,
            capacity=capacity,
            capacity_pick=capacity_pick,
        )
        self._print_warning(
            f"{why} Using {model_id} instead, the next model that fits this PC. "
            f"To try {failed} again later: `gaia init --use-model {failed}`."
        )
        self._print(f"   Chat model: {model_id} (in place of {failed})")
        return True

    def _models_to_ensure(self, client) -> list:
        """The profile's models plus this PC's chat model, minus the user's skips."""
        profile_config = INIT_PROFILES[self.profile]
        if profile_config["models"]:
            model_ids = list(profile_config["models"])
        else:
            model_ids = client.get_required_models(profile_config["agent"])

        # SD brings its own LLM; the NPU profile's chat model is its own FLM pick.
        if not self.skip_chat_model:
            model_ids = with_chat_model(
                self.profile, model_ids, lambda: self._chat_model_choice(client)
            )
            if skipped_gemma(self.profile, model_ids):
                from gaia.llm.lemonade_client import (
                    DEFAULT_MODEL_NAME,
                    VISION_CHAT_MODELS,
                )
                from gaia.llm.surface_hints import CLI_VISION_DOWNLOAD_HINT

                chat = self._chat_choice.model_id
                if chat in VISION_CHAT_MODELS:
                    self._print(
                        f"   Not downloading {DEFAULT_MODEL_NAME}: {chat} reads "
                        "images itself on this PC."
                    )
                else:
                    self._print(
                        f"   Not downloading {DEFAULT_MODEL_NAME}: your "
                        f"default_model is {chat}. {CLI_VISION_DOWNLOAD_HINT}"
                    )

        # A Claude-backed session never calls the local chat LLM — only
        # RAG/memory/code-index embeddings still need Lemonade (Anthropic has
        # no embeddings API). Drop every non-embedding model rather than
        # pulling several GB that will sit unused.
        if self.skip_chat_model:
            model_ids = [m for m in model_ids if is_embedding_model_id(m)]

        model_ids, self._skipped_now = model_choice.split_skipped(
            model_ids, self._skip_list()
        )
        # Asked for by name in this run: the skip list doesn't apply to it.
        for model_id in self.extra_models:
            if not any(model_choice.ids_match(model_id, m) for m in model_ids):
                model_ids.append(model_id)
            self._skipped_now = [
                m for m in self._skipped_now if not model_choice.ids_match(m, model_id)
            ]
        chat = self._chat_choice.model_id if self._chat_choice else None
        for model_id in self._skipped_now:
            caveat = model_choice.if_skipped(
                model_id, model_choice.roles_for(model_id, chat)
            )
            self._print(f"   Skipping {model_id} (in skipped_models). {caveat or ''}")
        return model_ids

    def _no_local_model_wanted(self) -> bool:
        """A cloud-chat run whose embedding models the user skipped: llama.cpp would run nothing."""
        if not self.skip_chat_model or self.skip_models or self.extra_models:
            return False
        from gaia.llm.lemonade_client import LemonadeClient

        profile_config = INIT_PROFILES[self.profile]
        model_ids = list(profile_config["models"]) or LemonadeClient(
            verbose=self.verbose
        ).get_required_models(profile_config["agent"])
        wanted, _ = model_choice.split_skipped(
            [m for m in model_ids if is_embedding_model_id(m)], self._skip_list()
        )
        return not wanted

    def _skipped_chat_model(self) -> Optional[str]:
        """The chat model when this run left it out; ``--check`` calls that not ready."""
        if self.skip_chat_model:
            return None
        if self._chat_choice is not None:
            chat = self._chat_choice.model_id
        elif self.profile not in ("sd", "npu"):
            from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

            chat = DEFAULT_MODEL_NAME
        else:
            return None
        if any(model_choice.ids_match(chat, m) for m in self._skipped_now):
            return chat
        return None

    def _no_chat_model(self, chat: str) -> bool:
        """Fail the way ``gaia init --check`` reports it: no local chat model.

        A run that only fetches ``--download-model`` models succeeds or fails on
        those downloads; the missing chat model is then a note, not a failure.
        """
        message = (
            f"No local chat model: {chat} is skipped. Pick another chat model "
            "(`gaia init --use-model <id>`) or a cloud provider, then re-run "
            "`gaia init`."
        )
        if self.extra_models:
            self._print_warning(message)
            return True
        self._print_error(message)
        self.events.emit("error", message=message)
        return False

    @staticmethod
    def _skip_list() -> list:
        return model_choice.skipped_models()

    def _show_plan(self, model_ids, sizes) -> None:
        notes = {m: _size_note(sizes.get(m)) for m in model_ids}
        total_gb = sum(s for s in sizes.values() if s)
        if RICH_AVAILABLE and self.console:
            self.console.print(
                f"   [bold]Ensuring {len(model_ids)} model(s) are downloaded:[/bold]"
            )
            for model_id in model_ids:
                self.console.print(
                    f"   [cyan]•[/cyan] {model_id}[dim]{notes[model_id]}[/dim]"
                )
        else:
            self._print(f"   Ensuring {len(model_ids)} model(s) are downloaded:")
            for model_id in model_ids:
                self._print(f"   • {model_id}{notes[model_id]}")
        if total_gb:
            self._print(f"   Total download: about {total_gb:.1f} GB")
        self._print("")

    def _delete_for_redownload(self, client, model_id: str) -> bool:
        """Delete *model_id* for ``--force-models``; False when that failed."""
        from gaia.llm.lemonade_client import LemonadeClientError

        if not client.check_model_available(model_id):
            return True
        self._print(f"   Deleting (force re-download) {model_id}...")
        try:
            client.delete_model(model_id)
        except LemonadeClientError as e:
            self._print_error(
                f"Couldn't delete {model_id} to download it again: {e}. "
                f"{self._server_problem_hint()}"
            )
            return False
        self._print_success(f"Deleted {model_id}")
        return True

    def _rerun_command(self) -> str:
        command = "gaia init"
        if self.profile != "gaia":
            command += f" --profile {self.profile}"
        return command + (" --yes" if self.yes else "")

    def _say_retrying(self, model_id: str, until: float) -> None:
        left = max(0, int(until - time.time()))
        self._print_warning(
            f"The connection dropped while downloading {model_id}. Trying again "
            f"for up to {left} more seconds (--keep-trying)."
        )
        self.events.emit("retrying", model=model_id, until=int(until))

    def _force_models_refused(self) -> bool:
        """``--force-models`` against the user's own server, which GAIA won't do."""
        return self.force_models and self._uses_saved_server()

    def _download_models(self) -> bool:
        """
        Download models for the selected profile.

        Delegates to LemonadeClient.ensure_model_downloaded() which handles
        checking availability, downloading via API, and waiting for completion.
        Works for both local and remote Lemonade servers.

        Returns:
            True if all models downloaded, False on failure
        """
        if self._force_models_refused():
            self._print_error(
                "--force-models deletes models, and GAIA doesn't delete models "
                "from your own Lemonade Server. Delete them there, then re-run "
                "`gaia init`."
            )
            return False
        try:
            from gaia.llm.lemonade_client import (
                LemonadeClient,
                LemonadeClientError,
                runs_on_npu,
            )
            from gaia.llm.retry import model_retry_notices

            client = LemonadeClient(verbose=self.verbose)

            profile_config = INIT_PROFILES[self.profile]
            if not self.skip_chat_model and not self._ready_chat_engine(client):
                return False
            model_ids = self._models_to_ensure(client)
            if not model_ids:
                self.events.emit(
                    "plan",
                    models=[],
                    skipped=self._skipped_now,
                    bytes_total=0,
                    disk_free_bytes=None,
                )
                skipped_chat = self._skipped_chat_model()
                if skipped_chat:
                    return self._no_chat_model(skipped_chat)
                self._print_success("No models required for this profile")
                return True

            # Show which models will be ensured, and what they cost to download
            sizes = pending_download_sizes(client, model_ids)
            self._show_plan(model_ids, sizes)
            total_gb = sum(s for s in sizes.values() if s)

            disk_free_gb = None
            on_disk: dict = {}
            if total_gb:
                from gaia.llm.model_fit import (
                    check_download_fits_disk,
                    model_store_free_gb,
                )

                try:
                    system_info = client.get_system_info(timeout=15)
                    unread = ""
                except LemonadeClientError as e:
                    log.warning("Lemonade /system-info failed: %s", e)
                    system_info = {}
                    unread = f" ({e})"
                disk_free_gb, store = model_store_free_gb(system_info)
                if disk_free_gb is None:
                    self._print_warning(
                        "Lemonade did not report the free space in its model "
                        f"store{unread}, so GAIA could not check that "
                        f"{total_gb:.1f} GB fits."
                    )
                # An interrupted pull's bytes already take disk; count only the rest.
                pending = [m for m in model_ids if sizes.get(m)]
                on_disk = bytes_already_on_disk(client, pending, store)
                still_gb = sum(
                    max(0.0, sizes[m] - (on_disk[m] or 0) / 1e9) for m in pending
                )
                fits = check_download_fits_disk(still_gb, disk_free_gb, store)
                if not fits.fits:
                    if any(on_disk[m] is None for m in pending):
                        self._print_warning(
                            f"The disk may be too small: {fits.reason}. GAIA could "
                            "not read what an earlier download left there, so it "
                            "downloads anyway; Lemonade stops if the disk fills."
                        )
                    elif self.allow_low_disk:
                        self._print_warning(
                            f"Not enough disk space: {fits.reason}. Downloading "
                            "anyway (--allow-low-disk); Lemonade stops if the "
                            "disk fills."
                        )
                    else:
                        message = (
                            f"Not enough disk space: {fits.reason}. Or pass "
                            "--allow-low-disk to download anyway."
                        )
                        self._print_error(message)
                        self.events.emit("error", message=message)
                        return False
            self.events.emit(
                "plan",
                models=[
                    {
                        "id": m,
                        "bytes_total": _gb_to_bytes(sizes.get(m)),
                        "downloaded": sizes.get(m) == 0,
                        # What an interrupted pull left: the progress rows say
                        # "resumed" from this, never from the first event.
                        "bytes_on_disk": on_disk.get(m),
                    }
                    for m in model_ids
                ],
                skipped=self._skipped_now,
                bytes_total=_gb_to_bytes(total_gb) or 0,
                disk_free_bytes=_gb_to_bytes(disk_free_gb),
            )

            # Nothing to download is nothing to ask about.
            to_pull = any(sizes.get(m) != 0.0 for m in model_ids)
            if to_pull and not self._prompt_yes_no("Continue?", default=True):
                self._print("   Skipping model downloads")
                return True

            # Download each model via LemonadeClient API.
            # NPU/FLM models (e.g. ``gemma4-it-e2b-FLM``) are built-in Lemonade
            # models — pull them by name only. Passing ``recipe`` makes Lemonade
            # treat the call as a *new* model registration, which requires the
            # ``user.`` prefix and 400s on built-in names (#1655). The recipe is
            # baked into the built-in model and applied at load time.
            #
            # Custom (``user.``-namespaced) models — e.g. the EmbeddingGemma
            # embedder — are NOT built-ins: they must be registered on first pull
            # with checkpoint + recipe + the embedding label. Look those up from
            # the model registry so the pull request is valid (#1745 auto-label bug
            # is avoided by passing ``embedding=True`` explicitly).
            recipe = profile_config.get("recipe")
            retry_budget = model_choice.RetryBudget(
                model_choice.KEEP_TRYING_S if self.keep_trying else 0
            )
            success = True
            for index, model_id in enumerate(model_ids, start=1):
                self._print("")
                if self.force_models:
                    # Delete each model only as it is re-downloaded, and none
                    # after a failure, so a dropped connection costs one model.
                    if not success:
                        self._print_warning(
                            f"Kept {model_id} as it is: an earlier download failed."
                        )
                        continue
                    if not self._delete_for_redownload(client, model_id):
                        success = False
                        continue
                unknown = self._unknown_default_model(client, model_id)
                if unknown:
                    self._print_error(unknown)
                    self.events.emit("error", model=model_id, message=unknown)
                    success = False
                    continue
                # Only the NPU's models run on the profile's recipe.
                label = (
                    f"{model_id} (recipe={recipe})"
                    if recipe and runs_on_npu(model_id)
                    else model_id
                )
                self.agent_console.print(
                    f"   [bold cyan]Downloading:[/bold cyan] {label}"
                )
                if self.events.enabled:
                    progress = _JsonDownloadProgress(
                        self.agent_console,
                        self.events,
                        model_id,
                        index,
                        len(model_ids),
                        _gb_to_bytes(sizes.get(model_id)),
                    )
                else:
                    progress = _DownloadProgress(
                        self.agent_console,
                        model_id,
                        warn=self._print_warning,
                        success=self._print_success,
                    )
                # The Stop hook moves the read off this thread, so Ctrl+C works
                # while Lemonade sends nothing.
                with (
                    nullcontext() if self.events.enabled else progress,
                    model_retry_notices(lambda _notice: None, lambda: False),
                ):
                    downloaded = model_choice.pull_model(
                        client,
                        model_id,
                        progress,
                        budget=retry_budget,
                        on_retry=lambda until, m=model_id: self._say_retrying(m, until),
                        **model_choice.pull_kwargs_for(model_id),
                    )
                if downloaded:
                    if progress.events:
                        self._print_success(f"Downloaded {model_id}")
                    else:
                        self._print_success(f"Already downloaded: {model_id}")
                    self.events.emit(
                        "model_done", model=model_id, downloaded=bool(progress.events)
                    )
                    if self._chat_choice and model_id == self._chat_choice.model_id:
                        self._chat_model_ready = True
                else:
                    if not progress.reported_error:
                        self._print_error(f"Failed to download {model_id}")
                        self.events.emit(
                            "error",
                            model=model_id,
                            message=f"Failed to download {model_id}",
                        )
                    success = False
                    try:
                        client.health_check()
                    except LemonadeClientError as e:
                        self._print_error(
                            f"Lemonade stopped answering ({e}), so setup stopped "
                            f"downloading. {self._server_problem_hint()}"
                        )
                        break
                    self._print(
                        f"   Run `{self._rerun_command()}` again to resume; finished "
                        "files are kept."
                        + (
                            ""
                            if self.keep_trying
                            else " Add --keep-trying if the connection keeps dropping."
                        )
                    )

            skipped_chat = self._skipped_chat_model()
            if success and skipped_chat:
                success = self._no_chat_model(skipped_chat)
            self.events.emit("done", ok=success)
            return success

        except Exception as e:
            self._print_error(f"Error downloading models: {e}")
            self.events.emit("error", message=f"Error downloading models: {e}")
            return False

    def _unknown_default_model(self, client, model_id: str) -> Optional[str]:
        """Why the user's ``default_model`` *model_id* can't download, when
        neither GAIA nor this Lemonade Server knows it; else None."""
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import (
            LemonadeClientError,
            _model_ids_match,
            find_model_requirement,
        )

        choice = self._chat_choice
        if not (choice and choice.user_set and choice.model_id == model_id):
            return None
        if find_model_requirement(model_id) is not None:
            return None
        try:
            catalog = client.list_models(show_all=True).get("data", [])
        except LemonadeClientError:
            return None  # The pull reports why the server can't answer.
        if any(_model_ids_match(m.get("id"), model_id) for m in catalog):
            return None
        return (
            f"Your default_model in {GaiaConfig.config_path()} is {model_id}, "
            "a model neither GAIA nor this Lemonade Server knows, so it can't "
            "download. Pick another with `gaia init --use-model <id>`, or clear "
            'it with `gaia config set default_model ""` to use the one GAIA '
            "picks for this PC."
        )

    def _test_model_inference(
        self, client, model_id: str, *, original_ctx: Optional[int] = None
    ) -> tuple:
        """
        Test a model with a small inference request.

        Args:
            client: LemonadeClient instance
            model_id: Model ID to test
            original_ctx: The owner's loaded ctx_size before testing other models.

        Returns:
            Tuple of (success: bool, error_message: str or None). A load refused
            for free memory returns its message as a :class:`MemoryShortfall`.
        """
        from gaia.llm.lemonade_client import InsufficientMemoryError

        try:
            if is_tts_model_id(model_id):
                # A speech model takes no chat request; the speech call loads it.
                silent = _speak_once(client.base_url, model_id)
                return (True, None) if silent is None else (False, silent)

            # Check if profile requires specific context size for this model
            profile_config = INIT_PROFILES.get(self.profile, {})
            min_ctx = profile_config.get("min_context_size")

            # Load the model (with context size if required)
            optional = model_choice.optional_role(model_id)
            is_llm = not (
                "embed" in model_id.lower()
                or optional
                or any(sd in model_id.upper() for sd in ["SDXL", "SD-", "SD1", "SD2"])
            )

            if is_llm and min_ctx:
                from gaia.llm.lemonade_client import (
                    PIN_UNLOAD_SETTLE_DEADLINE_S,
                    SMALLEST_SHARED_WINDOW,
                    is_cloud_model_entry,
                    resolve_ctx_size,
                )
                from gaia.llm.model_server_info import (
                    entry_ctx_size,
                    entry_request_window,
                )

                min_ctx = resolve_ctx_size(
                    model=model_id, device="npu" if self.profile == "npu" else "gpu"
                )
                requested_ctx = original_ctx or min_ctx
                already_loaded = client.check_model_loaded(model_id)
                # Even /load without /unload can replace the owner's window.
                users_server = self._uses_saved_server()
                keep_window = already_loaded and users_server
                if already_loaded and not keep_window:
                    # The next load's memory check needs the old one to be gone.
                    client.unload_model(model_id)
                    client._wait_model_state(
                        model_id,
                        present=False,
                        deadline_s=PIN_UNLOAD_SETTLE_DEADLINE_S,
                    )

                if not keep_window:
                    client.load_model(
                        model_id,
                        auto_download=False,
                        prompt=False,
                        ctx_size=requested_ctx,
                        save_options=not self._lemonade_base_url,
                    )

                # Read the window back from the loaded entry; /models holds the
                # saved options, which a user's own server leaves unchanged.
                try:
                    loaded = client.health_check().get("all_models_loaded") or []
                    entry = next(
                        (
                            m
                            for m in loaded
                            if isinstance(m, dict)
                            and not is_cloud_model_entry(m)
                            and model_choice.ids_match(
                                m.get("model_name") or m.get("id"), model_id
                            )
                        ),
                        None,
                    )
                    if entry is None:
                        return (
                            False,
                            f"Lemonade's /health does not list {model_id} as "
                            "loaded, so its context window is unknown",
                        )

                    # /load takes total context. A parallel server may give a
                    # single chat only part of that window.
                    actual_ctx = entry_ctx_size(entry)
                    window = entry_request_window(entry) if users_server else actual_ctx
                    if users_server and window and window < SMALLEST_SHARED_WINDOW:
                        return (
                            False,
                            WindowTooSmall(
                                f"Your server gives this model {window} tokens per request. "
                                "Reload it on your Lemonade server with at least "
                                f"{SMALLEST_SHARED_WINDOW} tokens per request, then run setup again."
                            ),
                        )
                    if actual_ctx and not keep_window and actual_ctx < requested_ctx:
                        return (
                            False,
                            WindowTooSmall(
                                f"Context {actual_ctx} < {requested_ctx} required"
                            ),
                        )
                    if window:
                        self._ctx_verified = window
                        if window < min_ctx:
                            self._ctx_warning = (
                                f"(your server has a {window}-token window per request. "
                                "Raise ctx_size there if long chats don't fit.)"
                            )
                        elif window > min_ctx:
                            self._ctx_warning = (
                                f"(configured: {window}, required: {min_ctx})"
                            )
                    else:
                        # Inference still runs, so warn rather than fail.
                        log.warning(
                            "Lemonade did not report ctx_size for %s. "
                            "The context window is unverified.",
                            model_id,
                        )
                        self._ctx_verified = None
                except Exception as e:
                    return (False, f"Context check failed: {str(e)[:50]}")
            else:
                # Load without context size (SD models, embedding models, or no requirement)
                client.load_model(model_id, auto_download=False, prompt=False)

            # Check model type
            is_embedding_model = "embed" in model_id.lower()
            is_sd_model = any(
                sd in model_id.upper() for sd in ["SDXL", "SD-", "SD1", "SD2"]
            )

            if optional == model_choice.ROLE_SPEECH:
                return self._test_speech(client, model_id)
            if optional == model_choice.ROLE_VOICE:
                return self._test_voice(client, model_id)
            if is_sd_model:
                # Test SD model with image generation
                response = client.generate_image(
                    prompt="test",
                    model=model_id,
                    steps=1,  # Minimal steps for quick test
                    size="512x512",
                )
                from gaia.sd import decode_image_response, image_problem

                image_bytes, problem = decode_image_response(response)
                if problem is None:
                    problem = image_problem(image_bytes)
                if problem is not None:
                    return (False, WrongAnswer(f"No usable image: {problem}"))
                return (True, None)
            elif is_embedding_model:
                # Test embedding model with a simple text
                response = client.embeddings(
                    input_texts=["test"],
                    model=model_id,
                )
                # Check if we got valid embeddings
                if response and response.get("data"):
                    embedding = response["data"][0].get("embedding", [])
                    if embedding and len(embedding) > 0:
                        return (True, None)
                    return (False, WrongAnswer("Empty embedding"))
                return (False, WrongAnswer("Invalid response format"))
            else:
                # Test LLM with a minimal chat request
                response = client.chat_completions(
                    model=model_id,
                    messages=[{"role": "user", "content": "Say 'ok'"}],
                    max_tokens=10,
                    temperature=0,
                )
                # A thinking model spends a short budget on its reasoning; any
                # generated text proves the model loads and runs.
                if response and response.get("choices"):
                    message = response["choices"][0].get("message", {})
                    if message.get("content") or message.get("reasoning_content"):
                        return (True, None)
                    return (False, WrongAnswer("Empty response"))
                return (False, WrongAnswer("Invalid response format"))

        except InsufficientMemoryError as e:
            # Kept whole: the remedy (close apps, or another model) is in it.
            return (False, MemoryShortfall(str(e)))
        except Exception as e:  # pylint: disable=broad-exception-caught
            return (False, _test_error(e, limit=100))

    def _test_speech(self, client, model_id: str) -> tuple:
        """Transcribe a short tone: the request is accepted and a transcript returns."""
        from gaia.audio.lemonade_asr import LemonadeASRClient
        from gaia.llm.lemonade_client import resolve_lemonade_api_key

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "tone.wav")
            _tone_wav(path)
            LemonadeASRClient(
                base_url=client.base_url,
                model=model_id,
                api_key=resolve_lemonade_api_key(base_url=client.base_url),
            ).transcribe(path, require_timestamps=False)
        return (True, None)

    def _test_voice(self, client, model_id: str) -> tuple:
        """Speak one short sentence and check real audio came back."""
        from gaia.audio.lemonade_tts import LemonadeTTSClient
        from gaia.llm.lemonade_client import resolve_lemonade_api_key

        samples, _ = LemonadeTTSClient(
            base_url=client.base_url,
            model=model_id,
            api_key=resolve_lemonade_api_key(base_url=client.base_url),
        ).synthesize("GAIA is ready.")
        return (
            (True, None) if len(samples) else (False, WrongAnswer("No audio came back"))
        )

    def _test_vision(self, client, model_id: str) -> tuple:
        """Show the model a red image and ask its colour: text alone proves no vision."""
        from gaia.llm.lemonade_client import InsufficientMemoryError

        image = base64.b64encode(_solid_red_png()).decode("ascii")
        try:
            response = client.chat_completions(
                model=model_id,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _VISION_PROMPT},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{image}"},
                            },
                        ],
                    }
                ],
                max_tokens=256,
                temperature=0,
                auto_download=False,
            )
        except InsufficientMemoryError as e:
            return (False, MemoryShortfall(str(e)))
        except Exception as e:  # pylint: disable=broad-exception-caught
            return (False, _test_error(e))
        choices = (response or {}).get("choices") or [{}]
        message = choices[0].get("message", {})
        said = (
            f"{message.get('content') or ''} {message.get('reasoning_content') or ''}"
        )
        if "red" in said.lower():
            return (True, None)
        return (
            False,
            WrongAnswer(
                f"Couldn't read a test image: it answered {said.strip()[:80]!r}"
            ),
        )

    def _within_limit(self, model_id: str, test, *args) -> tuple:
        """Run one test on a daemon thread, so a stuck server can't hold setup open."""
        limit = _test_limit_s(model_id)
        results: "queue.Queue[tuple]" = queue.Queue(maxsize=1)

        def attempt() -> None:
            try:
                results.put(test(*args))
            except Exception as e:  # pylint: disable=broad-exception-caught
                results.put((False, _test_error(e)))
            except BaseException as e:  # pylint: disable=broad-exception-caught
                results.put(e)

        threading.Thread(target=attempt, daemon=True).start()
        try:
            outcome = results.get(timeout=limit)
        except queue.Empty:
            return (
                False,
                CheckTimedOut(f"It didn't finish within {limit // 60} minutes"),
            )
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def _emit_test(
        self,
        job: str,
        subject: Optional[str],
        state: str,
        error: Optional[str] = None,
        seconds: Optional[float] = None,
    ) -> None:
        """One row of the Test step: ``running``, ``passed``, ``failed`` or ``skipped``."""
        kind = kind_of_test_failure(error)
        extra = {}
        if isinstance(error, MemoryInUseShortfall):
            extra["in_use_models"] = list(error.models)
            extra["in_use_chats"] = list(error.chats)
        if getattr(error, "cause", None):
            extra["cause"] = error.cause
        self.events.emit(
            "test",
            job=job,
            subject=subject,
            state=state,
            error=str(error) if error is not None else None,
            kind=kind,
            seconds=round(seconds, 1) if seconds is not None else None,
            **extra,
        )

    def _run_test(self, job: str, model_id: str, test, *args) -> tuple:
        self._emit_test(job, model_id, "running")
        started = time.monotonic()
        success, error = self._within_limit(model_id, test, *args)
        self._emit_test(
            job,
            model_id,
            "passed" if success else "failed",
            error,
            time.monotonic() - started,
        )
        return success, error

    def _test_alone_when_short(
        self, test, client, model_id: str, active_chats=None
    ) -> tuple:
        """Run *test*; when the load is refused for memory, unload the idle models
        loaded before it and run it once more, so each model is judged alone.

        A model that an open chat is currently streaming on (via ``active_chats``
        or Lemonade's ``is_busy``/``is_streaming`` flags) is skipped so Setup never
        cuts off an in-flight reply. Only on GAIA's own server: a user's server
        keeps its models, and a refusal there is reported as it came.
        """
        from gaia.llm.lemonade_client import PIN_UNLOAD_SETTLE_DEADLINE_S

        success, error = test(client, model_id)
        if (
            success
            or not isinstance(error, MemoryShortfall)
            or self._uses_saved_server()
            or self._lemonade_base_url
        ):
            return success, error
        chats = (
            _active_streaming_chats() if active_chats is None else list(active_chats)
        )
        unloadable, in_use = _partition_unloadable_models(
            client.health_check().get("all_models_loaded") or [],
            model_id,
            chats,
        )
        if unloadable:
            for name in unloadable:
                client.unload_model(name, ignore_if_not_loaded=True)
                client._wait_model_state(
                    name, present=False, deadline_s=PIN_UNLOAD_SETTLE_DEADLINE_S
                )
            success, error = test(client, model_id)
            if success or not isinstance(error, MemoryShortfall):
                return success, error
        if in_use:
            return (False, _format_in_use_shortfall(model_id, in_use))
        return success, error

    def _test_job(self, model_id: str, chat_id: Optional[str]) -> str:
        roles = model_choice.roles_for(model_id, chat_id)
        return roles[0]

    def _vision_test_model(self, client) -> Optional[str]:
        """The model setup leaves reading images; None on a cloud chat setup, on
        an NPU chat model that reads no images, or when the user skipped it."""
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, runs_on_npu

        if self.skip_chat_model:
            return None
        chat = self._chat_model(client)
        chosen = GaiaConfig.load().vision_model
        if runs_on_npu(chat):
            if model_choice.reads_images(chat) or (
                chosen and model_choice.ids_match(chosen, chat)
            ):
                return chat
            return None
        if _pins_gemma(self.profile) and model_choice.is_skipped(
            chosen or chat, self._skip_list()
        ):
            return None
        if chosen:
            return chosen
        if model_choice.reads_images(chat):
            return chat
        if model_choice.is_skipped(DEFAULT_MODEL_NAME, model_choice.skipped_models()):
            return None
        return DEFAULT_MODEL_NAME

    def _verify_setup(self) -> bool:
        """
        Verify the setup is working by testing each model with a small request.

        Returns:
            True if verification passes, False on failure
        """
        try:
            from gaia.llm.lemonade_client import LemonadeClient, loaded_ctx_size

            client = LemonadeClient(verbose=self.verbose)

            # Check server health
            self._emit_test("server", None, "running")
            try:
                health = client.health_check()
                if health:
                    self._print_success("Server health: OK")
                    self._emit_test("server", None, "passed")
                else:
                    self._print_error("Server not responding")
                    self._emit_test("server", None, "failed", "Server not responding")
                    return False
            except Exception:
                self._print_error("Server not responding")
                self._emit_test("server", None, "failed", "Server not responding")
                return False

            # Ensure proper context size for this profile
            profile_config = INIT_PROFILES[self.profile]
            min_ctx = profile_config.get("min_context_size")
            users_server = self._uses_saved_server()
            # Testing Gemma can evict the chat model on a single-slot server.
            # Keep the owner's original load size even if it has to come back.
            original_models = health.get("all_models_loaded") if users_server else None
            # Respect --skip-models: a load can make Lemonade download a missing model.
            if (
                min_ctx
                and not self.skip_chat_model
                and not self.skip_models
                and not users_server
                and not model_choice.is_skipped(
                    self._chat_model(client), self._skip_list()
                )
            ):
                from gaia.llm.lemonade_client import (
                    fit_ctx_to_free_memory,
                    resolve_ctx_size,
                )
                from gaia.llm.lemonade_manager import LemonadeManager

                # The window the chat model gets in the memory free right now:
                # its own, as the apps size it, or they would keep a smaller load.
                min_ctx = fit_ctx_to_free_memory(
                    self._chat_model(client),
                    resolve_ctx_size(self._chat_model(client)),
                    client.base_url,
                )

                self.console.print()
                self.console.print(
                    f"   [dim]Ensuring {min_ctx} token context for {self.profile} profile...[/dim]"
                )
                from gaia.llm.lemonade_client import AdminKeyRequiredError

                try:
                    success = LemonadeManager.ensure_ready(
                        min_context_size=min_ctx,
                        quiet=True,
                        # The local model set up above, even when default_model is cloud.
                        model=self._chat_model(client),
                    )
                except AdminKeyRequiredError as e:
                    chat = self._chat_model(client)
                    self._emit_test("chat", chat, "failed", ServerRefused(str(e)))
                    self._print_error(
                        f"The model server refused GAIA's key while loading {chat}; "
                        f"nothing needs re-downloading. {e}"
                    )
                    return False
                loaded_ctx = LemonadeManager.get_context_size()
                if success and loaded_ctx and loaded_ctx < min_ctx:
                    # ensure_ready accepts a model capped by its trained context.
                    self._print_success(
                        f"Context size: {loaded_ctx} tokens, the most this "
                        f"model supports ({min_ctx} was asked for)"
                    )
                elif success:
                    self._print_success(f"Context size verified: {min_ctx} tokens")
                else:
                    self._print_error(
                        f"Lemonade Server could not load a model with a {min_ctx} "
                        f"token context. {self._server_problem_hint()}"
                    )
                    return False

            # Get models to verify
            profile_config = INIT_PROFILES[self.profile]
            if profile_config["models"]:
                model_ids = profile_config["models"]
            else:
                model_ids = client.get_required_models(profile_config["agent"])

            # Same chat model the download step set up (SD brings its own).
            if not self.skip_chat_model:
                model_ids = with_chat_model(
                    self.profile, model_ids, lambda: self._chat_model_choice(client)
                )

            if self.skip_chat_model:
                model_ids = [m for m in model_ids if is_embedding_model_id(m)]
            model_ids, _ = model_choice.split_skipped(model_ids, self._skip_list())
            # What the user ticked beside the plan is tested too: downloaded isn't working.
            model_ids = [
                *model_ids,
                *(
                    m
                    for m in self.extra_models
                    if not any(model_choice.ids_match(m, k) for k in model_ids)
                ),
            ]

            # Loading a model would make Lemonade fetch the backend that just failed.
            if not model_ids or self.skip_models or self._local_models_off:
                return True

            # Prompt to run model verification (can be slow)
            self.console.print()
            self.console.print(
                "   [dim]Model verification loads each model and runs a small inference test.[/dim]"
            )
            self.console.print(
                "   [dim]This may take a few minutes but ensures models work correctly.[/dim]"
            )
            self.console.print()

            if not self._prompt_yes_no("Run model verification?", default=True):
                self._print_success("Skipping model verification")
                return True

            # Test each model with a small inference request
            self.console.print()
            self.console.print("   [bold]Testing models with inference:[/bold]")

            models_passed = 0
            models_failed = []
            extras_failed = []
            models_ctx_unverified = []
            vision_tested, vision_failed = False, None
            chat_id = None if self.skip_chat_model else self._chat_model(client)

            try:
                checks = [(model_id, False) for model_id in model_ids]
                vision = self._vision_test_model(client)
                if vision:
                    checks.append((vision, True))
                if users_server and chat_id:
                    # Leave chat in the last slot. A separate image model could
                    # otherwise evict it, losing the window we just verified.
                    checks.sort(
                        key=lambda check: model_choice.ids_match(check[0], chat_id)
                    )

                for model_id, image_test in checks:
                    if image_test and any(
                        model_choice.ids_match(m, model_id) for m, _ in models_failed
                    ):
                        # Don't overwrite a failed load with the image test.
                        continue
                    job = (
                        model_choice.ROLE_VISION
                        if image_test
                        else self._test_job(model_id, chat_id)
                    )
                    # Check if model is available first
                    if not client.check_model_available(model_id):
                        if not image_test:
                            self.console.print(
                                f"   [yellow]⏭️[/yellow]  [cyan]{model_id}[/cyan] [dim]- not downloaded[/dim]"
                            )
                        self._emit_test(job, model_id, "skipped")
                        continue

                    # Reset per-model context state. _test_model_inference
                    # sets _ctx_verified only for LLM models that declare a min
                    # context size; SD/embedding models leave verification N/A
                    # and must not inherit a stale "unverified" flag from
                    # __init__ or a prior model.
                    if hasattr(self, "_ctx_verified"):
                        delattr(self, "_ctx_verified")
                    self._ctx_warning = None

                    # Test the model
                    if image_test:
                        vision_tested = True
                        test = self._test_vision
                    else:
                        test = self._test_model_inference
                        original_ctx = loaded_ctx_size(original_models, model_id)
                        if original_ctx:
                            test = functools.partial(test, original_ctx=original_ctx)
                    success, error = self._run_test(
                        job,
                        model_id,
                        self._test_alone_when_short,
                        test,
                        client,
                        model_id,
                    )
                    if success and image_test:
                        self.console.print(
                            f"   [green]✓[/green]  [cyan]{model_id}[/cyan] "
                            "[dim]- reads images[/dim]"
                        )
                        models_passed += 1
                    elif success:
                        # Show context only when verification was attempted
                        # (LLM models with a min_ctx requirement).
                        ctx_msg = ""
                        if hasattr(self, "_ctx_verified"):
                            if self._ctx_verified:
                                # Context successfully verified
                                ctx_msg = f" [dim](ctx: {self._ctx_verified})[/dim]"

                                # Explain any difference from the requested size.
                                if self._ctx_warning:
                                    ctx_msg = f" [yellow]{self._ctx_warning}[/yellow]"
                                    self._ctx_warning = None
                            elif self._ctx_verified is None:
                                # Context could not be verified
                                ctx_msg = " [yellow]⚠️ Context unverified![/yellow]"
                                models_ctx_unverified.append(model_id)

                        self.console.print(
                            f"   [green]✓[/green]  [cyan]{model_id}[/cyan] [dim]- OK[/dim]{ctx_msg}"
                        )
                        models_passed += 1
                    else:
                        self.console.print(
                            f"   [red]❌[/red] [cyan]{model_id}[/cyan] [dim]- {error}[/dim]"
                        )
                        # An optional extra failing is reported, but chat still works.
                        if not image_test and model_choice.optional_role(model_id):
                            extras_failed.append((model_id, error))
                        else:
                            models_failed.append((model_id, error))
                        if image_test and not isinstance(
                            error, (MemoryShortfall, CheckTimedOut)
                        ):
                            vision_failed = (model_id, error)

            except KeyboardInterrupt:
                self.console.print()
                self._print_warning("Verification interrupted")
                # Ctrl-C means stop, not "skip the rest and declare success" --
                # propagate to run()'s own KeyboardInterrupt handler.
                raise

            # Summary: each model's load test, plus the image test when it ran.
            total = len(model_ids) + (1 if vision_tested else 0)
            self.console.print()
            short_of_memory = [
                (m, e) for m, e in models_failed if isinstance(e, MemoryShortfall)
            ]
            stuck = [(m, e) for m, e in models_failed if isinstance(e, CheckTimedOut)]
            refused = [(m, e) for m, e in models_failed if isinstance(e, ServerRefused)]
            broken = [
                (m, e)
                for m, e in models_failed
                if not isinstance(
                    e, (MemoryShortfall, CheckTimedOut, ServerRefused, WindowTooSmall)
                )
                and (m, e) != vision_failed
            ]
            if models_failed:
                self._print_warning(f"Checks passed: {models_passed} of {total}")
            if vision_failed:
                self.console.print()
                self.console.print(
                    f"   [bold]{vision_failed[0]} loaded but failed the image "
                    "test, so reading images may not work.[/bold]"
                )
                self.console.print(
                    "   [dim]Its files are fine; nothing needs re-downloading. "
                    "Update Lemonade Server, then re-run `gaia init`.[/dim]"
                )
            if short_of_memory:
                names = ", ".join(m for m, _ in short_of_memory)
                self.console.print()
                self.console.print(
                    f"   [bold]Downloaded but not tested ({names}): this PC does "
                    "not have enough free memory right now.[/bold]"
                )
                self.console.print(
                    "   [dim]Close memory-heavy apps and re-run, or choose a cloud "
                    "model or a smaller local model in the Agent UI (Settings > "
                    "Models > Model provider).[/dim]"
                )
            if stuck:
                names = ", ".join(m for m, _ in stuck)
                self.console.print()
                self.console.print(
                    f"   [bold]Not tested ({names}): the model server stopped "
                    "answering before the test finished.[/bold]"
                )
                self.console.print(
                    "   [dim]The download itself is fine. Restart the model server "
                    "or the PC and run setup again.[/dim]"
                )
            if refused:
                names = ", ".join(m for m, _ in refused)
                self.console.print()
                self.console.print(
                    f"   [bold]Not tested ({names}): the model server refused "
                    "GAIA's key.[/bold]"
                )
                self.console.print(f"   [dim]{refused[0][1]}[/dim]")
            if broken:
                self.console.print()
                self.console.print(
                    "   [bold]Failed models may be corrupted. To fix:[/bold]"
                )
                self.console.print(
                    "   [dim]Option 1 - Delete this profile's models and "
                    "re-download:[/dim]"
                )
                self.console.print(
                    f"     [cyan]gaia init --profile {self.profile} "
                    "--force-models --yes[/cyan]"
                )
                self.console.print()
                self.console.print(
                    "   [dim]Option 2 - Manually delete failed models:[/dim]"
                )

                # Show path for each failed model
                hf_cache = _hf_hub_cache()
                for model_id, error in broken:
                    # Find actual model directory (may have org prefix like ggml-org/model-name)
                    # Search for directories containing the model name; the hub
                    # lowercases some repo names (models--unsloth--gemma-4-...).
                    model_name_part = model_id.split("/")[-1].lower()
                    matching_dirs = [
                        d
                        for d in Path(hf_cache).glob("models--*")
                        if model_name_part in d.name.lower()
                    ]

                    if matching_dirs:
                        model_path = str(matching_dirs[0])
                        self.console.print(
                            f"     [cyan]{model_id}[/cyan]: [dim]{model_path}[/dim]"
                        )
                        if sys.platform == "win32":
                            # PowerShell is GAIA's assumed Windows shell; cmd's
                            # `rmdir /s /q` is not valid PowerShell syntax.
                            self.console.print(
                                f'       [yellow]Remove-Item -Recurse -Force[/yellow] [cyan]"{model_path}"[/cyan]'
                            )
                        else:
                            self.console.print(
                                f'       [yellow]rm -rf[/yellow] [cyan]"{model_path}"[/cyan]'
                            )
                    else:
                        # Fallback if directory not found
                        self.console.print(
                            f"     [cyan]{model_id}[/cyan]: [dim]Not found in cache[/dim]"
                        )

                self.console.print()
                self.console.print(
                    f"     [dim]Then re-download:[/dim] [cyan]gaia init --profile {self.profile} --yes[/cyan]"
                )
            if extras_failed:
                names = ", ".join(m for m, _ in extras_failed)
                self._print_warning(f"Optional models that failed their test: {names}")
            if not models_failed:
                self._print_success(f"All {models_passed} check(s) passed")

            if models_ctx_unverified:
                self.console.print()
                self._print_warning(
                    "Lemonade did not report a context size for "
                    f"{', '.join(models_ctx_unverified)}, so GAIA cannot confirm "
                    "long prompts and documents fit. The model answers, but if "
                    "long chats or documents get truncated, update Lemonade "
                    f"Server and re-run `gaia init --profile {self.profile} --yes`."
                )

            if broken:
                self.console.print()
                failed_ids = ", ".join(m for m, _ in broken)
                self._print_error(
                    f"Model verification failed for: {failed_ids}. "
                    "If the error above looks transient (a timeout), re-run "
                    "`gaia init` first. Otherwise follow the steps above to "
                    "re-download them, then re-run `gaia init`."
                )
                return False
            if refused:
                self.console.print()
                self._print_error(
                    "The model server refused GAIA's key while testing "
                    f"{', '.join(m for m, _ in refused)}; nothing needs "
                    f"re-downloading. {refused[0][1]}"
                )
                return False
            if short_of_memory:
                self.console.print()
                self._print_error(
                    "Not enough free memory to test "
                    f"{', '.join(m for m, _ in short_of_memory)}. Close "
                    "memory-heavy apps and re-run `gaia init`, or choose another "
                    "model; nothing needs re-downloading."
                )
                return False
            if stuck:
                self.console.print()
                self._print_error(
                    "The model server stopped answering while testing "
                    f"{', '.join(m for m, _ in stuck)}. Restart it, or the PC, "
                    "then run setup again; nothing needs re-downloading."
                )
                return False
            if vision_failed:
                self.console.print()
                self._print_error(
                    f"{vision_failed[0]} failed the image test. Update Lemonade "
                    "Server, then re-run `gaia init`; nothing needs re-downloading."
                )
                return False

            # WindowTooSmall already explains how to reload on the model's row.
            return not models_failed

        except Exception as e:
            self._print_error(f"Verification failed: {e}")
            return False

    @staticmethod
    def _is_hub_agent_available(agent_id: str) -> bool:
        """Whether the optional launcher is managed by the Hub.

        Only a real Hub install has a sentinel to update. The Python SDK or
        an importable source checkout is independent of this installation.
        """
        module = _AGENT_IMPORT_NAMES.get(agent_id, f"gaia_agent_{agent_id}")
        if (
            agent_id != FLAGSHIP_AGENT_ID
            and importlib.util.find_spec(module) is not None
        ):
            return True

        # Function-local: gaia.hub.installer imports gaia.agents.registry at
        # module level, so a top-level import here risks the same circular
        # partial-init AgentRegistry defers this import to avoid.
        from gaia.hub import installer as hub_installer

        return hub_installer.read_sentinel(agent_id) is not None

    def _agent_component_state(self) -> str:
        """The agent row after its step: a kept agent still answers, so it is done."""
        return "failed" if self._agent_problem and not self._agent_kept else "done"

    def _profile_installs_flagship(self) -> bool:
        """Whether this profile installs the flagship agent itself."""
        return INIT_PROFILES[self.profile].get("agent") == FLAGSHIP_AGENT_ID

    def _flagship_install_command(self) -> str:
        """The init run that installs the flagship and keeps this profile's models.

        A bare `gaia init` would switch an `npu` machine to the default
        profile's models, so a profile that installs the flagship names itself.
        """
        if (
            self.profile == DEFAULT_INIT_PROFILE
            or not self._profile_installs_flagship()
        ):
            return "gaia init"
        return f"gaia init --profile {self.profile}"

    def _agent_install_note(self) -> Optional[str]:
        """What to tell the user when no chat agent is installed, else None.

        Every profile gets the same supported remedy, `gaia init`, which
        installs the flagship when it is missing: the Agent UI and gaia-cli list
        no agent without it (#2972).
        """
        if self._native_problem:
            return self._native_problem
        if _native_agent_ready():
            return None
        if self._profile_installs_flagship():
            return (
                "GAIA agent not installed yet -- run: "
                f"{self._flagship_install_command()}"
            )
        return (
            f"No chat agent is installed: the '{self.profile}' profile sets up "
            "models only. Install the GAIA agent with: gaia init "
            "(no --profile)"
        )

    def _ensure_profile_agent(self) -> None:
        """Only the native engine is required to run flagship chat."""
        if self._profile_installs_flagship():
            self._ensure_native_flagship()

    def _ensure_native_flagship(self) -> None:
        """Download gaiacpp when it is the GAIA agent and missing or from another release.

        A failed download leaves setup incomplete unless a working copy stays.
        """
        from gaia.daemon.sidecars import fetch, gaiacpp_fetch
        from gaia.daemon.sidecars.errors import (
            IntegrityError,
            PlatformError,
            SidecarError,
        )

        self._native_problem = None
        self._no_agent_build_for_machine = False
        try:
            installed = fetch.verified_native_flagship()
            if installed is not None:
                gaiacpp_fetch.installed_version(installed)
        except (IntegrityError, PlatformError, OSError) as exc:
            installed = fetch.native_flagship()
            if (
                installed is not None
                and installed != gaiacpp_fetch.install_target()
                and (
                    installed in fetch.checkout_native_flagships()
                    or gaiacpp_fetch.is_own_build(installed)
                )
            ):
                self._agent_kept = False
                self._agent_problem = self._native_problem = (
                    f"Could not verify the local gaiacpp at {installed}: {exc}. "
                    "Rebuild it or set GAIA_GAIACPP_PATH to a working build."
                )
                self._print_error(self._native_problem)
                return
            # A corrupt download must never be described as a working installation,
            # even if its version record is current or the repair fails.
            self._print_warning(f"Repairing the installed gaiacpp: {exc}")
            installed = None
        if installed is None:
            try:
                gaiacpp_fetch.asset_name()
            except PlatformError as exc:
                self._no_agent_build_for_machine = True
                self._native_problem = str(exc)
                self._print_warning(self._native_problem)
                return
        if installed is not None and not gaiacpp_fetch.update_available(installed):
            if installed in fetch.checkout_native_flagships():
                self._print_success(
                    "gaiacpp agent is installed, built from this checkout"
                )
            else:
                self._print_success("gaiacpp agent is installed")
            return
        self._print(
            "   Updating gaiacpp, the GAIA agent..."
            if installed is not None
            else "   Downloading gaiacpp, the GAIA agent..."
        )
        try:
            target = gaiacpp_fetch.download()
        except (SidecarError, RuntimeError) as e:
            if installed is not None:
                self._agent_problem = f"Could not update gaiacpp at {installed}: {e}"
                self._agent_kept = True
                self._print_warning(
                    f"Could not update gaiacpp ({e}); keeping the one at "
                    f"{installed}. Run `{self._flagship_install_command()}` again "
                    "to retry."
                )
                return
            kind = _failure_kind(e)
            if kind == "transient":
                remedy = f"Run `{self._flagship_install_command()}` again."
            elif "GAIA_GAIACPP_PATH" in str(e):
                remedy = ""
            else:
                remedy = "Build gaiacpp from cpp/ and set GAIA_GAIACPP_PATH."
            self._native_problem = (
                f"gaiacpp could not be downloaded: {str(e).rstrip('.')}. {remedy}"
            ).rstrip()
            self._agent_problem = self._native_problem
            self._agent_problem_kind = kind
            self._agent_kept = False
            self._print_error(self._native_problem)
            return
        self._print_success(f"Installed gaiacpp at {target}")

    def _ensure_hub_agent_package(self) -> None:
        """Refresh the compatibility launcher for an existing managed install.

        New profiles need only gaiacpp. Keep the release-candidate and final
        launcher verification rules when updating an older installation.
        """
        import requests

        from gaia.hub import catalog as hub_catalog
        from gaia.hub import installer as hub_installer
        from gaia.hub import prerelease

        agent_id = FLAGSHIP_AGENT_ID
        try:
            rc_source = prerelease.flagship_source(
                agent_id, fetcher=hub_catalog.fetch_bytes
            )
        except prerelease.PrereleaseFlagshipError as exc:
            # Offline is not a broken candidate: an installed agent stays, as
            # it does when the hub can't be reached on a final release.
            offline = isinstance(
                exc.__cause__, (requests.ConnectionError, requests.Timeout)
            )
            installed = hub_installer.read_sentinel(agent_id) if offline else None
            if installed is None or not self._verify_hub_agent_binary(
                agent_id, installed
            ):
                raise
            self._agent_problem = str(exc)
            self._agent_kept = True
            self._print_warning(
                f"Could not reach the release candidate's download server "
                f"({exc.__cause__}); keeping the installed '{agent_id}' agent."
            )
            return
        if rc_source is not None:
            self._ensure_release_candidate_flagship(agent_id, rc_source)
            return

        replacing = None
        installed = hub_installer.read_sentinel(agent_id)
        if installed is not None:
            if self._can_keep_hub_agent(agent_id, installed):
                self._print_success(f"{agent_id} agent is installed")
                return
            # The hub publishes other bytes (or the local copy failed integrity check).
            replacing = installed
            self._print(
                f"   Replacing the installed '{agent_id}' agent ({installed.version}) "
                "with the published build..."
            )

        hub_url = hub_catalog.get_hub_base_url()
        try:
            catalog_result = hub_catalog.load_index()
        except Exception as exc:  # noqa: BLE001 - reported below, never swallowed
            log.debug("Agent Hub catalog fetch failed", exc_info=True)
            self._agent_problem = f"Could not reach {hub_url}: {exc}"
            self._agent_problem_kind = _failure_kind(exc)
            self._print_error(
                hub_unreachable_message(
                    agent_id, hub_url, exc, retry=self._flagship_install_command()
                )
            )
            return

        if not any(agent.get("id") == agent_id for agent in catalog_result.agents):
            self._agent_problem = f"{hub_url} does not list the '{agent_id}' agent"
            self._print_error(
                f"The download server at {hub_url} does not list the "
                f"'{agent_id}' agent, so it was not installed. Check GAIA_HUB_URL, "
                f"then run `{self._flagship_install_command()}` again."
            )
            return

        if replacing is None:
            self._print(f"   Installing the '{agent_id}' agent...")
        # Curated first-run profile agent: a hardcoded INIT_PROFILES id, not user
        # input, so GAIA's own curation is the trust decision. Pass the trust
        # opt-in explicitly — every non-verified agent now needs it, and the
        # profile agents are not published in the "verified" tier.
        before = hub_installer.read_sentinel(agent_id)
        try:
            result = hub_installer.install(agent_id, trusted=True)
        except (
            hub_installer.UnsupportedPlatformError,
            hub_installer.CompatibilityError,
        ) as exc:
            # "The hub has no build for THIS machine" is the same situation as
            # "not published yet", and must not fail a run that already installed
            # Lemonade and several GB of models. The flagship ships a native
            # binary, so it is platform-gated: without this the DEFAULT profile
            # exits non-zero on Intel Mac, Windows-on-ARM and ARM Linux —
            # machines where `gaia init` works today.
            #
            # Deliberately narrow. Every OTHER InstallError still propagates
            # into run()'s handler and exits non-zero (#2358): an install that
            # was attempted and failed must stay loud.
            self._no_agent_build_for_machine = True
            self._check_unreplaced_launcher(agent_id, replacing, exc)
            self._print_warning(
                f"The '{agent_id}' agent has no build for this machine: {exc}"
            )
            if not self._runtime_failed:
                self._print_warning(
                    f"Everything else is set up. Run "
                    f"`{self._flagship_install_command()}` again once a build is "
                    f"available."
                )
            return
        self._print_success(f"Installed the '{agent_id}' agent")
        self._agent_problem = None
        self._agent_kept = False
        self._restart_replaced_agent(agent_id, result, before)

        # No AgentRegistry exists in this process to hot-register into (we
        # deliberately don't construct one just for this), so mirror the
        # sys.path side of _hot_register directly: without this, THIS same
        # process's own _print_completion() would still (incorrectly) show
        # the "chat agent not installed yet" hint immediately after a
        # successful install, since installer.install() only mutates
        # sys.path when a registry= is passed. isinstance-guarded (rather
        # than a bare truthiness/attribute check) so a test double standing
        # in for InstallResult can't accidentally make it past this into a
        # real sys.path mutation.
        if isinstance(result.path, Path):
            site_packages = result.path / hub_installer.SITE_PACKAGES_DIRNAME
            if site_packages.is_dir():
                sp = str(site_packages)
                if sp not in sys.path:
                    sys.path.append(sp)
                    importlib.invalidate_caches()

    def refresh_agent(self) -> int:
        """Bring the flagship up to this release, with no Lemonade or model step.

        The desktop app runs this after an update. A retryable failure is
        reported on stderr and leaves Settings available. Only an existing
        managed compatibility launcher is refreshed alongside the engine.
        """
        from gaia.hub import installer as hub_installer

        try:
            self._ensure_profile_agent()
        except Exception as exc:  # noqa: BLE001 - report a fatal refresh failure
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if self._agent_problem or self._native_problem:
            print(
                f"Error: {self._native_problem or self._agent_problem}", file=sys.stderr
            )
            return AGENT_KEPT_EXIT if self._agent_kept or self._native_problem else 1

        # Optional launcher failures must not block a verified native engine.
        try:
            if hub_installer.read_sentinel(FLAGSHIP_AGENT_ID) is not None:
                self._ensure_hub_agent_package()
        except Exception as exc:  # noqa: BLE001 - report the cause and retry later
            self._agent_problem = str(exc) or type(exc).__name__
        if self._agent_problem:
            print(
                f"Warning: Could not update the compatibility launcher: {self._agent_problem}",
                file=sys.stderr,
            )
            return AGENT_KEPT_EXIT
        return 0

    def _can_keep_hub_agent(self, agent_id: str, installed) -> bool:
        """Only keep a working launcher, even when the hub is unreachable.

        A release candidate and a published build can share a version number.
        Compare their bytes before repairing a file we might replace anyway.
        """
        if not installed.artifact_sha256:
            return self._verify_hub_agent_binary(agent_id, installed)
        import requests

        from gaia.hub import catalog as hub_catalog
        from gaia.hub import installer as hub_installer

        try:
            want = hub_installer.published_artifact_sha256(
                agent_id, fetcher=hub_catalog.fetch_bytes
            )
        except (
            hub_catalog.CatalogError,
            hub_installer.InstallError,
            requests.RequestException,
            ValueError,
        ) as exc:
            if not self._verify_hub_agent_binary(agent_id, installed):
                return False
            self._agent_problem = (
                f"Could not compare the '{agent_id}' agent with the download "
                f"server: {exc}"
            )
            self._print_warning(
                f"Could not compare the installed '{agent_id}' agent with the "
                f"download server ({exc}); keeping it ({installed.version}). Run "
                f"`{self._flagship_install_command()}` again to retry."
            )
            self._agent_kept = True
            return True
        if want and want.lower() != installed.artifact_sha256.lower():
            return False
        return self._verify_hub_agent_binary(agent_id, installed)

    def _check_unreplaced_launcher(
        self, agent_id: str, installed, cause: Exception
    ) -> None:
        """A missing build is optional, but a broken existing launcher needs a retry."""
        if installed is not None and not self._verify_hub_agent_binary(
            agent_id, installed
        ):
            self._agent_kept = False
            self._agent_problem = (
                f"The installed '{agent_id}' launcher is missing or damaged and "
                f"no compatible replacement is available: {cause}"
            )

    def _verify_hub_agent_binary(self, agent_id: str, installed) -> bool:
        """Verify checksum and repair executable bits for a Hub binary install.

        Returns ``False`` on ``IntegrityError`` or when the binary is missing /
        unreadable (``None`` from ``hub_installed_binary``) so the caller falls
        through to reinstall. Non-binary sentinels are treated as OK.
        """
        from gaia.daemon.sidecars import fetch as sidecar_fetch
        from gaia.daemon.sidecars.errors import IntegrityError
        from gaia.hub import installer as hub_installer

        if (
            getattr(installed, "artifact_kind", None)
            != hub_installer.ARTIFACT_KIND_BINARY
        ):
            return True
        try:
            if sidecar_fetch.hub_installed_binary(agent_id) is None:
                log.warning(
                    "Installed '%s' agent binary is missing or unreadable",
                    agent_id,
                )
                return False
        except IntegrityError as exc:
            log.warning(
                "Installed '%s' agent failed integrity check: %s",
                agent_id,
                exc,
            )
            return False
        return True

    def _ensure_release_candidate_flagship(self, agent_id: str, rc_source) -> None:
        """Install the release candidate's own flagship unless it already is.

        "Already installed" means the same bytes, not the same id: an agent
        installed from the hub, or by an earlier candidate, is replaced.
        """
        from gaia.hub import installer as hub_installer
        from gaia.hub.compatibility import current_platform_key

        want = rc_source.sha256_for(current_platform_key())
        installed = hub_installer.read_sentinel(agent_id)
        if (
            installed is not None
            and want
            and installed.artifact_sha256 == want
            and self._verify_hub_agent_binary(agent_id, installed)
        ):
            self._print_success(f"{agent_id} agent from {rc_source.tag} is installed")
            return
        if installed is not None:
            self._print(
                f"   Replacing the installed '{agent_id}' agent ({installed.version}) "
                f"with the one built for {rc_source.tag}..."
            )
        else:
            self._print(
                f"   Installing '{agent_id}' from release candidate {rc_source.tag}..."
            )
        try:
            result = hub_installer.install(agent_id, trusted=True)
        except (
            hub_installer.UnsupportedPlatformError,
            hub_installer.CompatibilityError,
        ) as exc:
            if installed is None:
                self._no_agent_build_for_machine = True
            self._print_warning(
                f"Release candidate {rc_source.tag} has no '{agent_id}' agent build "
                f"for this machine: {exc}"
            )
            self._check_unreplaced_launcher(agent_id, installed, exc)
            if installed is not None and not self._agent_problem:
                self._print_warning(
                    f"The installed '{agent_id}' agent ({installed.version}) is not "
                    f"this candidate's; results from it do not reflect "
                    f"{rc_source.tag}."
                )
            return
        self._print_success(f"Installed '{agent_id}' from {rc_source.tag}")
        self._restart_replaced_agent(agent_id, result, installed)

    def _restart_replaced_agent(self, agent_id: str, result, before) -> None:
        """Stop a sidecar still running the binary this install replaced.

        Otherwise an upgrade keeps answering with the previous release's agent
        until the daemon happens to restart it.
        """
        from gaia.daemon.client import stop_running_agent
        from gaia.daemon.errors import DaemonError
        from gaia.hub import installer as hub_installer

        if not hub_installer.binary_changed(agent_id, before):
            return
        try:
            stopped = stop_running_agent(agent_id)
        except DaemonError as exc:
            raise hub_installer.InstallError(str(exc)) from exc
        if stopped:
            self._print_success(
                f"Stopped the running '{agent_id}' agent; your next chat uses v{result.version}"
            )

    def _print_completion(self) -> bool:
        """Print completion message with next steps.

        Returns False when the headline says setup is incomplete, which
        ``run()`` turns into a non-zero exit.
        """
        # The native agent comes from the matching core release.
        agent_note = self._agent_install_note()
        tui_command = self._tui_command()
        has_tui = tui_command is not None
        tui_install_note = (
            f"Terminal UI (gaia-cli) ships with the installer -- run: {_INSTALLER_HINT}"
        )
        installs_flagship = self._profile_installs_flagship()
        agent_missing = agent_note is not None
        # Incomplete only when init was meant to install the agent and could have.
        setup_incomplete = (
            agent_missing and installs_flagship and not self._no_agent_build_for_machine
        )
        if setup_incomplete:
            headline = "GAIA initialization incomplete - see below"
        elif agent_missing and installs_flagship:
            headline = (
                f"GAIA initialization complete, except the '{FLAGSHIP_AGENT_ID}' "
                "agent: it has no build for this machine yet"
            )
        elif agent_missing:
            headline = "GAIA initialization complete - no chat agent installed"
        elif self._local_models_skipped:
            headline = (
                "GAIA initialization complete. Memory and document search are off "
                "until you add the memory model"
            )
        elif self._local_models_off:
            headline = (
                "GAIA initialization complete, except memory and document search: "
                "the local backend or embedding model is missing (see above)"
            )
        else:
            headline = "GAIA initialization complete!"
        color = "red" if setup_incomplete else "green"
        if RICH_AVAILABLE and self.console:
            self.console.print()
            self.console.print(
                Panel(
                    f"[bold {color}]{headline}[/bold {color}]",
                    border_style=color,
                    padding=(0, 2),
                )
            )
            self.console.print()
            self.console.print("  [bold]Quick start commands:[/bold]")

            # Profile-specific quick start commands
            if self.profile == "sd":
                self.console.print(
                    "    [cyan]gaia chat[/cyan]                            "
                    "Then ask for an image — image generation runs through the "
                    "agent's SD tools"
                )
            elif self.profile in ("gaia", "npu"):
                if has_tui:
                    self.console.print(
                        f"    [cyan]{tui_command:<37}[/cyan]Start the GAIA agent (terminal UI)"
                    )
                self.console.print(
                    "    [cyan]gaia chat --ui[/cyan]                       Launch the Agent UI (browser-based)"
                )
                if not has_tui:
                    self.console.print(
                        f"    [dim]{rich_escape(tui_install_note)}[/dim]"
                    )
                if self.profile == "npu":
                    self.console.print(
                        f"    [dim]{rich_escape(_NPU_ACTIVE_NOTE)}[/dim]"
                    )
            elif self.profile == "chat":
                self.console.print(
                    "    [cyan]gaia chat[/cyan]                            Start interactive chat with RAG"
                )
                self.console.print(
                    "    [cyan]gaia chat --index report.pdf[/cyan]         Index a PDF for Q&A"
                )
                self.console.print(
                    "    [cyan]gaia chat --watch ./docs[/cyan]             Auto-index a folder of docs"
                )
                self.console.print(
                    "    [cyan]gaia chat --ui[/cyan]                       Launch the Agent UI (browser-based)"
                )
            elif self.profile == "vlm":
                self.console.print(
                    "    [cyan]gaia download --list --agent vlm[/cyan]  Check the vision model is downloaded"
                )
                self.console.print(
                    "    [dim]Vision model ready! Use with the driver logs processor or VLM SDK:[/dim]"
                )
                self.console.print(
                    "    [cyan]from gaia.vlm import StructuredVLMExtractor[/cyan]"
                )
            elif self.profile == "minimal":
                self.console.print(
                    "    [cyan]gaia llm 'Hello'[/cyan]       Quick LLM query"
                )
                self.console.print(
                    "    [dim]Note: Minimal profile installed. For full features, run:[/dim]"
                )
                self.console.print("    [cyan]gaia init[/cyan]")
            else:
                # Default commands for other profiles
                self.console.print(
                    "    [cyan]gaia chat[/cyan]              Start interactive chat"
                )
                self.console.print(
                    "    [cyan]gaia chat --ui[/cyan]         Launch the Agent UI (browser-based)"
                )
                self.console.print(
                    "    [cyan]gaia llm 'Hello'[/cyan]       Quick LLM query"
                )
                self.console.print(
                    "    [cyan]gaia talk[/cyan]              Voice interaction"
                )
            if agent_note:
                self.console.print(f"    [yellow]{rich_escape(agent_note)}[/yellow]")
            self.console.print()
        else:
            self._print("")
            self._print("=" * 60)
            self._print(f"  {headline}")
            self._print("=" * 60)
            self._print("")
            self._print("  Quick start commands:")

            # Profile-specific quick start commands
            if self.profile == "sd":
                self._print(
                    "    gaia chat                    Then ask for an image — "
                    "image generation runs through the agent's SD tools"
                )
            elif self.profile in ("gaia", "npu"):
                if has_tui:
                    self._print(
                        f"    {tui_command:<37}# Start the GAIA agent (terminal UI)"
                    )
                self._print(
                    "    gaia chat --ui                       # Launch the Agent UI (browser-based)"
                )
                if not has_tui:
                    self._print(f"    {tui_install_note}")
                if self.profile == "npu":
                    self._print(f"    {_NPU_ACTIVE_NOTE}")
            elif self.profile == "chat":
                self._print(
                    "    gaia chat                            # Start interactive chat with RAG"
                )
                self._print(
                    "    gaia chat --index report.pdf         # Index a PDF for Q&A"
                )
                self._print(
                    "    gaia chat --watch ./docs             # Auto-index a folder of docs"
                )
                self._print(
                    "    gaia chat --ui                       # Launch the Agent UI (browser-based)"
                )
            elif self.profile == "vlm":
                self._print(
                    "    gaia download --list --agent vlm  # Check the vision model is downloaded"
                )
                self._print("")
                self._print(
                    "  Vision model ready! Use with the driver logs processor or VLM SDK:"
                )
                self._print("    from gaia.vlm import StructuredVLMExtractor")
            elif self.profile == "minimal":
                self._print("    gaia llm 'Hello'       # Quick LLM query")
                self._print("")
                self._print(
                    "  Note: Minimal profile installed. For full features, run:"
                )
                self._print("    gaia init")
            else:
                # Default commands for other profiles
                self._print("    gaia chat              # Start interactive chat")
                self._print(
                    "    gaia chat --ui         # Launch the Agent UI (browser-based)"
                )
                self._print("    gaia llm 'Hello'       # Quick LLM query")
                self._print("    gaia talk              # Voice interaction")
            if agent_note:
                self._print(f"    {agent_note}")
            self._print("")
        return not setup_incomplete


def run_agent_refresh() -> int:
    """Entry point for `gaia init --agent-only`."""
    return InitCommand(profile=DEFAULT_INIT_PROFILE, skip_models=True).refresh_agent()


#: The job a failed ``--check --load`` gives a model, so Retry repeats that load.
LOAD_CHECK_JOB = "load"

#: A failed load's kind, back as the error class the Test step uses.
_KIND_ERRORS = {kind: cls for cls, kind in _TEST_FAILURE_KINDS}


def _load_check_test(client, model_id: str) -> tuple:
    """The load check's own probe of one model, as a Test-step result."""
    load = _load_model_once(client, model_id)
    if load.loaded:
        return (True, None)
    return (False, _KIND_ERRORS.get(load.kind, str)(load.error or ""))


def _active_streaming_chats() -> list[tuple]:
    """Return ``[(chat_title, model_id), ...]`` for in-flight UI chat turns."""
    try:
        from gaia.ui.run_manager import run_manager
    except ImportError:  # no [ui] extras: no in-process chats to protect
        return []
    sids = run_manager.active_sessions()
    if not sids:
        return []
    db = None
    try:
        from gaia.ui.database import ChatDatabase

        db = ChatDatabase()
    except ImportError:
        db = None
    except Exception:  # pylint: disable=broad-exception-caught
        log.warning(
            "Could not open chat database while checking active streaming chats; "
            "treating loaded non-target models as in use",
            exc_info=True,
        )
    chats = []
    for sid in sids:
        title = None
        model = None
        if db is not None:
            try:
                session = db.get_session(sid)
                if session:
                    title = session.get("title")
                    model = session.get("model")
            except Exception:  # pylint: disable=broad-exception-caught
                log.warning(
                    "Could not read active chat session %s; keeping fallback protection",
                    sid[:8],
                    exc_info=True,
                )
        chats.append((title or f"chat {sid[:8]}", model))
    return chats


def _partition_unloadable_models(
    loaded_entries: list,
    target_model_id: str,
    active_chats: list,
) -> tuple:
    """Split non-target loaded models into ``(unloadable, in_use)``.

    ``in_use`` is a list of ``(model_name, tuple_of_chat_names)`` for models
    currently busy/streaming on Lemonade or used by an active chat session.
    When an active chat's model cannot be matched to any loaded model, loaded
    non-target models are treated as in use so a stored vs. served model ID
    mismatch never unloads the active chat's model.
    """
    from gaia.daemon.lemonade import activity_from_health

    unloadable = []
    in_use = []
    loaded_names = [
        entry.get("model_name")
        for entry in loaded_entries
        if isinstance(entry, dict) and entry.get("model_name")
    ]
    unmatched_active_chats = tuple(
        label
        for label, chat_model in active_chats
        if label
        and (
            not chat_model
            or not any(
                model_choice.ids_match(chat_model, loaded_name)
                for loaded_name in loaded_names
            )
        )
    )
    for entry in loaded_entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("model_name")
        if not name or model_choice.ids_match(name, target_model_id):
            continue
        matched_chats = [
            label
            for label, chat_model in active_chats
            if chat_model and model_choice.ids_match(chat_model, name) and label
        ]
        entry_busy = activity_from_health({"all_models_loaded": [entry]}).busy
        if entry_busy or matched_chats or unmatched_active_chats:
            chat_names = tuple(dict.fromkeys([*matched_chats, *unmatched_active_chats]))
            in_use.append((name, chat_names))
        else:
            unloadable.append(name)
    return unloadable, in_use


def _format_in_use_shortfall(model_id: str, in_use: list) -> MemoryInUseShortfall:
    """Build a clear memory shortfall naming skipped models and active chats."""
    models = tuple(name for name, _ in in_use)
    models_str = ", ".join(models)
    chat_names = tuple(
        dict.fromkeys(chat for _, chats in in_use for chat in chats if chat)
    )
    verb = "is" if len(models) == 1 else "are"
    if chat_names:
        quoted = ", ".join(f"'{name}'" for name in chat_names)
        noun = "chat" if len(chat_names) == 1 else "chats"
        return MemoryInUseShortfall(
            f"Could not free enough memory to test {model_id} without unloading "
            f"{models_str}, which {verb} in use by {noun} {quoted}. Wait for the "
            "reply to finish or stop it, then press Retry.",
            models=models,
            chats=chat_names,
        )
    return MemoryInUseShortfall(
        f"Could not free enough memory to test {model_id} without unloading "
        f"{models_str}, which {verb} currently streaming a response. Wait for it "
        "to finish, then press Retry.",
        models=models,
    )


def retest_model(
    client, model_id: str, job: Optional[str] = None, active_chats=None
) -> tuple:
    """Run one downloaded model's setup test again, as the Test step ran it.

    *job* is the Test step's row, so a vision test repeats as a vision test.
    Returns ``(passed, error, kind)``; *kind* is :func:`kind_of_test_failure`'s.
    """
    cmd = InitCommand(profile=DEFAULT_INIT_PROFILE, skip_models=True, yes=True)
    if job == LOAD_CHECK_JOB:
        test = _load_check_test
    elif job == model_choice.ROLE_VISION:
        test = cmd._test_vision
    else:
        test = cmd._test_model_inference
    passed, error = cmd._within_limit(
        model_id, cmd._test_alone_when_short, test, client, model_id, active_chats
    )
    return (
        passed,
        error if error is None or isinstance(error, str) else str(error),
        None if passed else kind_of_test_failure(error),
    )


def run_init(
    profile: str = DEFAULT_INIT_PROFILE,
    skip_models: bool = False,
    force_reinstall: bool = False,
    force_models: bool = False,
    yes: bool = False,
    verbose: bool = False,
    remote: bool = False,
    skip_webui_build: bool = False,
    skip_pip_extras: bool = False,
    skip_chat_model: bool = False,
    lemonade_url: Optional[str] = None,
    gaia_lemonade: bool = False,
    progress_json: bool = False,
    allow_low_disk: bool = False,
    keep_trying: bool = False,
    extra_models: Optional[list] = None,
    server_only: bool = False,
    choose_model: Optional[Callable[[], Optional[int]]] = None,
    vulkan_coopmat: Optional[str] = None,
) -> int:
    """
    Entry point for `gaia init` command.

    Args:
        profile: Profile to initialize (minimal, chat, rag, all)
        skip_models: Skip model downloads
        force_reinstall: Reinstall GAIA's embedded Lemonade Server
        force_models: Force re-download models (deletes then re-downloads)
        yes: Skip confirmation prompts
        verbose: Enable verbose output
        remote: Use the Lemonade Server LEMONADE_BASE_URL names
        skip_webui_build: Skip the Agent UI frontend build step entirely
        skip_pip_extras: Install no Python packages; the desktop app ships its own
        skip_chat_model: Skip the profile's chat LLM, keep any embedding model
            (see InitCommand's docstring — for a Claude-backed session)
        lemonade_url: Use (and save) the Lemonade Server the user runs here
        gaia_lemonade: Use (and save) GAIA's own Lemonade Server
        progress_json: Also print progress as JSON lines (see InitEvents)
        allow_low_disk: Download even when it leaves the model store too little free
        keep_trying: Retry a dropped download for up to two minutes
        extra_models: Models to download beside the profile's
        server_only: Start the model server and stop
        choose_model: Saves the chat model asked for, once the server is up
        vulkan_coopmat: "on", "off" or "auto": save the ``vulkan_coopmat``
            setting and restart GAIA's server if it changed

    Returns:
        Exit code (0 for success, non-zero for failure)
    """
    from gaia.config import GaiaConfigError

    try:
        cmd = InitCommand(
            profile=profile,
            skip_models=skip_models,
            force_reinstall=force_reinstall,
            force_models=force_models,
            yes=yes,
            verbose=verbose,
            remote=remote,
            skip_webui_build=skip_webui_build,
            skip_pip_extras=skip_pip_extras,
            skip_chat_model=skip_chat_model,
            lemonade_url=lemonade_url,
            gaia_lemonade=gaia_lemonade,
            progress_json=progress_json,
            allow_low_disk=allow_low_disk,
            keep_trying=keep_trying,
            extra_models=extra_models,
            server_only=server_only,
            choose_model=choose_model,
            vulkan_coopmat=vulkan_coopmat,
        )
        return cmd.run()
    except GaiaConfigError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"❌ Unexpected error: {e}", file=sys.stderr)
        if verbose:
            import traceback

            traceback.print_exc()
        return 1
