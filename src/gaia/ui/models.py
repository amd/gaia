# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pydantic models for GAIA Agent UI API."""

import sys
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gaia.browser.picked import MAX_ELEMENTS as _MAX_PAGE_ELEMENTS
from gaia.browser.picked import PageElement
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.version import __version__ as _gaia_version

from .devices import (
    AwayRouteKind,
    DevicePlatform,
    DeviceStatus,
    ListenerErrorCode,
    PairFailureReason,
    RouteKind,
)


class WireModel(BaseModel):
    """Base for a model that types a route's existing dict response.

    An undeclared key is passed through, not dropped or refused, so a newer
    sidecar or producer never turns a reply into a 500.
    """

    model_config = ConfigDict(extra="allow")


# ── System ──────────────────────────────────────────────────────────────────


def _lemonade_web_origin() -> str:
    """Origin (``scheme://host:port``) of the Lemonade server GAIA talks to."""
    from urllib.parse import urlparse

    from gaia.credential_shapes import redact_url_userinfo
    from gaia.llm.lemonade_client import resolve_lemonade_base_url

    parsed = urlparse(resolve_lemonade_base_url())
    return redact_url_userinfo(f"{parsed.scheme}://{parsed.netloc}")


def _host_os() -> str:
    """The system this backend runs on, as ``SystemStatus.host_os`` names it."""
    if sys.platform == "win32":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


class DownloadProgress(BaseModel):
    """Progress of an in-flight Lemonade model download.

    Populated from Lemonade's ``POST /v1/pull`` SSE event stream
    (``event: progress``). The frontend polls this on /api/system/status
    so the download banner can show real progress instead of a bare spinner.

    ``state`` values:
      - ``starting``    — pull request issued, waiting for first byte
      - ``downloading`` — at least one progress event received
      - ``complete``    — all files done (transient — entry expires soon)
      - ``error``       — Lemonade returned an error event or the stream broke
    """

    state: str  # starting | downloading | complete | error
    model_name: str
    percent: int = 0  # 0–100 across the full multi-file download
    file: Optional[str] = None  # current file being fetched
    file_index: int = 0
    total_files: int = 0
    downloaded_bytes: int = 0  # cumulative across all files in this pull
    total_bytes: int = 0  # sum of every file in the pull (bytes)
    message: Optional[str] = None  # populated only for state=error


class SystemStatus(BaseModel):
    """System readiness status."""

    lemonade_running: bool = False
    # Present when the Lemonade health/catalog query failed. This distinguishes
    # an unavailable server from a probe failure without inventing a verdict.
    lemonade_error: Optional[str] = None
    # How the Lemonade probe ended: "ok", "down" (nothing answered the
    # connection), "timed_out" (connected, no answer in time) or "error".
    lemonade_probe: Optional[Literal["ok", "down", "timed_out", "error"]] = None
    model_loaded: Optional[str] = None
    embedding_model_loaded: bool = False
    disk_space_gb: float = 0.0
    # Optional so the UI can distinguish "psutil reported zero" (unlikely but
    # possible on a thrashing host) from "we never populated this field".
    # Memory-warning banners must skip rendering when this is None — otherwise
    # any agent declaring ``min_memory_gb > 0`` would appear to be over budget.
    memory_available_gb: Optional[float] = None
    initialized: bool = False
    # Why the desktop app's first-run ``gaia init`` failed; None when it did not.
    setup_error: Optional[str] = None
    # A factory keeps the version out of the exported schema, which RC builds restamp.
    version: str = Field(default_factory=lambda: _gaia_version)
    # How to start Lemonade ON THIS HOST, resolved server-side by
    # gaia.llm.lemonade_launcher.describe_start_hint. Served rather than
    # hardcoded in the UI so one rule decides it: the UI cannot know whether
    # this machine has a modern daemon, a legacy CLI, or a tray app, and a
    # second copy of the answer is how `lemonade-server serve` survived in the
    # banner long after it stopped existing. ``start_command`` is None on hosts
    # requiring GUI/manual configuration, including service context changes,
    # and on Windows when Command Prompt and PowerShell need different lines.
    # In those cases start_instruction carries the necessary steps. Both are
    # None for GAIA's own server, which GAIA starts by itself.
    start_instruction: Optional[str] = None
    start_command: Optional[str] = None
    # Structured form of a start hint: a stable code plus its parts
    # (address, commands, context size), so the UI words it in its own
    # language. ``start_instruction`` remains the English fallback as sent.
    start_hint_key: Optional[str] = None
    start_hint_params: Dict[str, Union[str, int]] = Field(default_factory=dict)
    # Extended Lemonade info (settings modal)
    lemonade_version: Optional[str] = None
    model_size_gb: Optional[float] = None
    model_device: Optional[str] = None
    model_context_size: Optional[int] = None
    model_labels: Optional[List[str]] = None
    gpu_name: Optional[str] = None
    gpu_vram_gb: Optional[float] = None
    #: Every available GPU, the one ``gpu_name`` names first.
    gpu_names: List[str] = Field(default_factory=list)
    # Last inference stats
    tokens_per_second: Optional[float] = None
    time_to_first_token: Optional[float] = None
    # Display-only CPU name for the Settings panel; None when undetectable
    processor_name: Optional[str] = None
    # LLM configuration health
    context_size_sufficient: bool = True  # False if loaded ctx < required minimum
    model_downloaded: Optional[bool] = None  # None=unknown, True/False if checked
    # Required model for GAIA Chat; None when an unreadable config hides it
    # (``config_error`` then says why).
    default_model_name: Optional[str] = DEFAULT_MODEL_NAME
    # True for a cloud model: nothing to download, load or resize locally.
    default_model_is_cloud: bool = False
    # Catalog-reported size of ``default_model_name``. Populated alongside
    # ``model_downloaded`` so the "not downloaded" banner can show an accurate
    # size hint instead of a hard-coded one (the previous "~25 GB" was a stale
    # remnant from when the default was Qwen3.5-35B).
    default_model_size_gb: Optional[float] = None
    # Lemonade web UI origin; resolved per response (GAIA's server picks its port).
    # None when an unreadable config hides which server (``config_error`` says why).
    lemonade_url: Optional[str] = Field(default_factory=_lemonade_web_origin)
    expected_model_loaded: bool = True  # False if a different model is loaded
    # Live download progress for ``default_model_name`` (or whatever is
    # currently being pulled). ``None`` when no pull is in flight.
    download_progress: Optional[DownloadProgress] = None
    # Boot-time initialization tracking (populated from DispatchQueue)
    init_state: str = "ready"  # "initializing" | "ready" | "degraded"
    init_tasks: List["InitTaskInfo"] = Field(default_factory=list)
    # Priming of a new chat's prompt prefix; never blocks sending.
    warm_up: Optional["WarmUpStatus"] = None
    # Multi-device support (issue #1220): hardware devices detected on this host.
    # Populated from Lemonade ``/system-info``. The frontend uses this to filter
    # which device options to show in the per-agent device dropdown.
    detected_devices: List[str] = Field(default_factory=list)
    # Active profile from ``~/.gaia/config.json`` (e.g. "chat", "npu").
    active_profile: str = "chat"
    # Set when ``~/.gaia/config.json`` exists but cannot be loaded; the message
    # names the file and how to fix it. ``active_profile`` is not read from it.
    config_error: Optional[str] = None
    # One message per status probe that failed (catalog, stats, device info,
    # disk space); the matching fields keep their "unknown" defaults.
    probe_warnings: List[str] = Field(default_factory=list)
    # The folder that holds the chat database; None for an in-memory one.
    data_dir: Optional[str] = None
    # The system this backend, and so every command it runs, is on. A factory
    # keeps the exported schema the same on every platform.
    host_os: Literal["windows", "macos", "linux"] = Field(default_factory=_host_os)


class LoadedModelInfo(BaseModel):
    """One model Lemonade has loaded, as the Model server panel shows it."""

    name: Optional[str] = None
    model_type: Optional[str] = None
    recipe: Optional[str] = None
    device: Optional[str] = None
    # vulkan | rocm | metal | cpu | npu | remote; None when Lemonade did not say.
    backend: Optional[str] = None
    # requested | launch | lemonade_default; None for remote/NPU/unknown.
    backend_source: Optional[str] = None
    ctx_size: Optional[int] = None
    # Tagged Experimental, with a warning that it may crash.
    experimental: bool = False


class BackendOption(BaseModel):
    """A llama.cpp backend this machine can run, with Lemonade's state for it."""

    name: str
    state: str  # installed | installable | update_required
    # False for one GAIA hasn't tested, offered only with Experimental backends on.
    tested: bool = True


class ModelServerInfo(BaseModel):
    """Which Lemonade GAIA talks to and what it runs (Settings → Advanced)."""

    reachable: bool = False
    # One plain sentence when Lemonade could not be read; None otherwise.
    error: Optional[str] = None
    base_url: str
    port: Optional[int] = None
    # gaia (GAIA's own embedded server) | user (another local one) | remote
    owner: str
    version: Optional[str] = None
    chat_model: Optional[LoadedModelInfo] = None
    embedding_model: Optional[LoadedModelInfo] = None
    # Other loaded models, such as vision, speech, image, and reranking models.
    loaded_models: List[LoadedModelInfo] = Field(default_factory=list)
    # One plain sentence when GAIA chose the embedder's backend for a reason.
    embedding_note: Optional[str] = None
    default_backend: Optional[str] = None
    available_backends: List[BackendOption] = Field(default_factory=list)
    # The saved choice; None means Auto (Lemonade decides).
    preferred_backend: Optional[str] = None
    # False when the saved choice is a backend GAIA hasn't tested.
    preferred_backend_tested: bool = True
    # Offer backends GAIA hasn't tested, and their models.
    experimental_backends: bool = False
    # Set when /system-info could not be read; backends then show as unknown.
    system_info_error: Optional[str] = None


class LogLineInfo(BaseModel):
    """One redacted log line."""

    text: str
    # debug | info | warning | error; None for a line naming no level.
    severity: Optional[str] = None
    tag: Optional[str] = None


class LogReadResponse(BaseModel):
    """A log's recent lines for the viewer, or a reason code when it can't be read."""

    # Model server only: gaia (GAIA's own) | user (another local one) | remote
    owner: Optional[str] = None
    base_url: Optional[str] = None
    # file | stream; None when nothing was read.
    source: Optional[str] = None
    available: bool = False
    lines: List[LogLineInfo] = Field(default_factory=list)
    # Pass back as ``after`` for the lines written since.
    cursor: Optional[str] = None
    # The log started over since ``after``: replace the lines, don't append.
    reset: bool = False
    dropped: int = 0
    log_path: Optional[str] = None
    server_answering: Optional[bool] = None
    # no_file | unreadable | not_running | remote | no_stream | stream_failed
    reason: Optional[str] = None
    detail: Optional[str] = None


class LogFileInfo(BaseModel):
    """One log file a source offers."""

    name: str
    path: str
    size_bytes: Optional[int] = None
    modified: Optional[float] = None


class LogSourceInfo(BaseModel):
    """A group of logs: model_server | gaia | service | agent | desktop | other."""

    id: str
    files: List[LogFileInfo] = Field(default_factory=list)


class LogSourcesResponse(BaseModel):
    sources: List[LogSourceInfo]


class FeedbackRequest(BaseModel):
    """What the Send feedback dialog holds; the backend adds the app details."""

    message: str = Field(..., max_length=20000)
    kind: Optional[Literal["bug", "idea", "comment"]] = None
    email: Optional[str] = Field(None, max_length=254)
    #: The open chat, whose text goes only when ``include_transcript`` is true.
    session_id: Optional[str] = Field(None, max_length=100)
    include_transcript: bool = False
    #: The newest lines of GAIA's logs, redacted.
    include_logs: bool = False
    #: This PC's specs and GAIA's settings (config.json), redacted.
    include_system: bool = False
    #: App details the user took out.
    leave_out: List[Literal["app_version", "os", "model", "harness", "surface"]] = (
        Field(default_factory=list)
    )
    #: The error the user is reporting, as the app showed it; goes alone or above the logs.
    error: Optional[str] = Field(None, max_length=4000)
    surface: Literal["desktop", "browser"] = "browser"


class FeedbackPreview(BaseModel):
    """Exactly what would be sent, so the user can check it first."""

    destination: str
    #: The submission as it would go: message, kind, email, meta, transcript, logs, system.
    payload: Dict[str, Any]
    #: Every app detail there is, the ones left out included, so each can be added back.
    details: Dict[str, str]
    #: The setting that keeps feedback on this PC now, if any.
    blocked: Optional[Literal["offline", "local_only", "internet_off"]] = None
    #: Sends this same snapshot; absent while the message is still empty.
    token: Optional[str] = None
    #: GAIA couldn't read its saved model server key, so it wasn't looked for here.
    key_unread: bool = False


class FeedbackFile(BaseModel):
    """A screenshot, image or document added to a report, sent as it is."""

    name: str = Field(..., min_length=1, max_length=400)
    #: The content, base64.
    data: str = Field(..., min_length=1, max_length=2_000_000)


class FeedbackOffer(BaseModel):
    """Whether to offer Send feedback after an unexpected error."""

    #: The setting: ``feedback_after_errors`` in ``~/.gaia/config.json``.
    enabled: bool
    #: The setting that keeps feedback on this PC now, if any.
    blocked: Optional[Literal["offline", "local_only", "internet_off"]] = None


class FeedbackSend(BaseModel):
    """Send the snapshot a preview showed, with the files the dialog showed."""

    token: str = Field(..., min_length=1, max_length=64)
    #: The open chat: nothing is sent while its Internet switch is off.
    session_id: Optional[str] = Field(None, max_length=100)
    files: List[FeedbackFile] = Field(default_factory=list)


class FeedbackSent(BaseModel):
    id: int
    duplicate: bool = False


class ModelServerBackendRequest(BaseModel):
    """Choose the llama.cpp backend for chat models: ``auto`` or a backend name."""

    backend: str


class ExperimentalBackendsRequest(BaseModel):
    """Turn the Experimental backends switch on or off."""

    enabled: bool


# ── Tasks ──────────────────────────────────────────────────────────────────


class WarmUpStatus(BaseModel):
    """Whether a new chat's local model is ready for its first turn."""

    state: str  # idle | warming | ready | failed | skipped
    elapsed_seconds: Optional[float] = None
    prompt_tokens: Optional[int] = None
    cached_tokens: Optional[int] = None
    error: Optional[str] = None
    # model_server_down when the model server stopped during the load
    error_cause: Optional[str] = None
    model: Optional[str] = None  # what the warm-up loads, once resolved
    device: Optional[str] = None  # npu | gpu | cpu; None when unknown


class RunningAnswer(BaseModel):
    """A chat whose answer is still being written."""

    session_id: str
    title: Optional[str] = None


class RunningIndexJob(BaseModel):
    """A document still being indexed."""

    document_id: str
    filename: Optional[str] = None


class WorkInProgress(BaseModel):
    """Work that quitting or unloading the model would cut short."""

    answers: List[RunningAnswer]
    indexing: List[RunningIndexJob]
    #: Setup is downloading or checking models; quitting stops it part way.
    setup: bool = False


class UnloadModelResponse(BaseModel):
    """The model server dropped its models from memory."""

    status: str  # unloaded


class InitTaskInfo(BaseModel):
    """Summary of a boot-time initialization task (embedded in SystemStatus)."""

    name: str
    # The UI shows banner.boot.<step> in the user's language, never ``name``.
    step: Optional[str] = None
    status: str  # pending | running | done | failed


# ── Settings ────────────────────────────────────────────────────────────────


class ModelStatus(BaseModel):
    """Status of a custom model on the Lemonade server."""

    found: bool = False
    downloaded: bool = False
    loaded: bool = False
    #: The model list was read, so ``found`` False means the id isn't in it.
    checked: bool = False


class PolicyNotice(BaseModel):
    """Structured Local only notice translated by the Agent UI."""

    code: str
    severity: Literal["info", "warning"]
    url: Optional[str] = None
    reason: Optional[str] = None
    # "model_server_down" when nothing answered; the UI words that itself.
    cause: Optional[str] = None
    models: Optional[List[str]] = None


class SettingsResponse(BaseModel):
    """Current user settings."""

    custom_model: Optional[str] = None
    model_status: Optional[ModelStatus] = None
    # "manual" | "goal_driven". "autonomous" is unshipped (#2005), rejected on
    # write, and migrated to "goal_driven" when the database opens.
    agent_mode: str = "goal_driven"
    # Dynamic tool loading. Effective value: env override
    # (GAIA_DYNAMIC_TOOLS) wins when set, else ~/.gaia/config.json.
    dynamic_tools: bool = False
    # True when GAIA_DYNAMIC_TOOLS is set ⇒ the env wins ⇒ the UI toggle
    # reflects the effective value and disables (no silent no-op).
    dynamic_tools_locked: bool = False
    # Summarize a chat's older turns instead of dropping them: the saved
    # setting, or GAIA_HISTORY_COMPACTION when that is set.
    history_compaction: bool = True
    # True when GAIA_HISTORY_COMPACTION decided it, so the switch cannot change it.
    history_compaction_locked: bool = False
    # Offer Send feedback after an unexpected error.
    feedback_after_errors: bool = True
    # Developer mode as asked for: GAIA_DEVELOPER_MODE when set, else
    # ~/.gaia/config.json. It runs only when developer_mode_blocked_by is empty.
    developer_mode: bool = False
    # True when GAIA_DEVELOPER_MODE decided it, so the switch cannot change it.
    developer_mode_locked: bool = False
    # Why it is not running for a new chat: "" (nothing), "model" (the chat
    # model is not DeepSeek on Fireworks) or "harness" (the native agent or
    # its Python engineering service is unavailable).
    developer_mode_blocked_by: Literal["", "model", "harness"] = ""
    # The model a new chat starts on, which developer_mode_blocked_by judged.
    developer_mode_chat_model: Optional[str] = None
    # The model the Developer screen offers to switch to.
    developer_mode_recommended_model: str = ""
    # Why a saved developer setting cannot be used, or "".
    developer_settings_error: str = ""
    # A feature tier forced on every chat model: "" follows the model. It
    # applies only while developer mode is on.
    feature_tier: Literal["", "full", "compact"] = ""
    # True when GAIA_FEATURE_TIER decided it, so the control cannot change it.
    feature_tier_locked: bool = False
    # Who does a fix: "gaia" (GAIA on DeepSeek) or "claude-code" (`claude -p`).
    developer_coder: Literal["gaia", "claude-code"] = "gaia"
    # The model GAIA fixes on when it is the coder, and the ones it may use.
    developer_coder_model: str = ""
    developer_coder_models: List[str] = Field(default_factory=list)
    # False when the Claude Code CLI is not on this PC's PATH.
    developer_coder_claude_code_installed: bool = False
    # The program that is the GAIA agent; ~/.gaia/config.json, shared with the terminal UI.
    # A plain string: a harness a newer GAIA saved still shows, so Settings can change it.
    flagship_agent: str = "gaiacpp"
    # False when gaiacpp is not installed on this PC, so it cannot be chosen.
    gaiacpp_available: bool = False
    # The shared policy file, not the Agent UI database. Local only clears
    # saved cloud selections and removes runtime cloud keys when it is enabled.
    network_policy: Literal["cloud_allowed", "local_ai_only"] = "cloud_allowed"
    policy_warnings: List[str] = Field(default_factory=list)
    # Structured informational or warning notices for the Agent UI; the UI
    # translates these rather than rendering backend prose verbatim.
    policy_notices: List[PolicyNotice] = Field(default_factory=list)


class SettingsUpdateRequest(BaseModel):
    """Request to update user settings."""

    custom_model: Optional[str] = Field(
        None,
        max_length=256,
        description=(
            "HuggingFace model ID to use instead of the default model. "
            "Example: huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated. "
            "Set to an empty string to clear the override. Null leaves it unchanged."
        ),
    )
    expected_custom_model: Optional[str] = Field(
        None,
        min_length=1,
        max_length=256,
        description="Only clear the override if this exact custom model ID is still set.",
    )

    @model_validator(mode="before")
    @classmethod
    def _guarded_clear_only(cls, data: Any) -> Any:
        # A stale-card action must not make a partial update if another setting
        # would fail validation or require local access later in the handler.
        if isinstance(data, dict) and data.get("expected_custom_model") is not None:
            if data.get("custom_model") != "" or any(
                key not in {"custom_model", "expected_custom_model"}
                and value is not None
                for key, value in data.items()
            ):
                raise ValueError(
                    "expected_custom_model requires an empty custom_model and no other changes."
                )
        return data

    @field_validator("custom_model", "expected_custom_model")
    @classmethod
    def _one_line_model_id(cls, value: Optional[str]) -> Optional[str]:
        # It is sent to the model server and logged on every turn.
        if value and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError(
                "A model ID is a single line: remove the line break or control character."
            )
        return value

    agent_mode: Optional[str] = Field(
        None,
        description=(
            "Agent operating mode. One of: 'manual' (request/response only), "
            "'goal_driven' (execute approved goals). Default: 'goal_driven'. "
            "'autonomous' (observe, infer, and execute own goals) is not "
            "implemented yet and is rejected (#2005)."
        ),
    )
    flagship_agent: Optional[Literal["gaiapy", "gaiacpp"]] = Field(
        None,
        description=(
            "The native GAIA agent (gaiacpp). The legacy gaiapy name is "
            "accepted as an alias. Applies "
            "from the next message. Choosing gaiacpp where it is not installed "
            "is refused. Omit the field to leave the choice unchanged."
        ),
    )
    developer_mode: Optional[bool] = Field(
        None,
        description=(
            "Developer mode lets GAIA work on its own source through its "
            "engineering skill and tools. It requires the native GAIA agent, "
            "its Python engineering service and a DeepSeek chat model served "
            "by Fireworks. "
            "Applies from the next message. GAIA_DEVELOPER_MODE overrides the "
            "saved value. Omit the field to leave it unchanged."
        ),
    )
    developer_coder: Optional[Literal["gaia", "claude-code"]] = Field(
        None,
        description=(
            "Who does a developer-mode fix: gaia (GAIA on DeepSeek) or "
            "claude-code (the Claude Code CLI, `claude -p`). Choosing "
            "claude-code where the CLI is not installed is refused. Applies "
            "to the next fix. Omit the field to leave it unchanged."
        ),
    )
    feature_tier: Optional[Literal["", "full", "compact"]] = Field(
        None,
        description=(
            "Force one feature tier for every chat model: full (every tool) or "
            "compact (the small-model set). An empty string follows the model "
            "again. A developer setting: small models have not passed the "
            "evals for the tools full adds. Applies from the next message. "
            "GAIA_FEATURE_TIER overrides the saved value. Omit to leave it unchanged."
        ),
    )
    developer_coder_model: Optional[str] = Field(
        None,
        description=(
            "The model GAIA fixes on when it is the coder. One of "
            "developer_coder_models in the settings response; anything else "
            "is refused. Applies to the next fix. Omit to leave it unchanged."
        ),
    )
    dynamic_tools: Optional[bool] = Field(
        None,
        description=(
            "Dynamic tool loading: send the tool list in short form and full "
            "docs only as needed, to cut first-turn TTFT without breaking the "
            "prompt cache. Applies to new chats. GAIA_DYNAMIC_TOOLS overrides "
            "this at runtime when set. Omit the field to leave the persisted "
            "value unchanged."
        ),
    )
    history_compaction: Optional[bool] = Field(
        None,
        description=(
            "Summarize a chat's older turns into one note once they outgrow the "
            "model's context window, instead of dropping them. "
            "GAIA_HISTORY_COMPACTION overrides this when set. Omit the field to "
            "leave the saved value unchanged."
        ),
    )
    feedback_after_errors: Optional[bool] = Field(
        None,
        description=(
            "Offer Send feedback after an unexpected error, in the apps and on the "
            "command line. Omit the field to leave the saved value unchanged."
        ),
    )
    network_policy: Optional[Literal["cloud_allowed", "local_ai_only"]] = Field(
        None,
        description=(
            "Whether GAIA may use cloud AI models. Setting local_ai_only blocks cloud "
            "models, clears saved cloud model choices, and removes cloud keys from "
            "GAIA's running Lemonade server. Omit to leave the policy unchanged."
        ),
    )


# ── Agents ──────────────────────────────────────────────────────────────────


class AgentInfo(BaseModel):
    """Information about a registered agent."""

    id: str
    name: str
    description: str
    source: Literal["builtin", "custom_python", "native", "installed"]
    conversation_starters: List[str] = Field(default_factory=list)
    models: List[str] = Field(default_factory=list)
    # Minimum free system memory (GB) the agent recommends before loading its
    # preferred model. `None` means the agent hasn't declared a requirement —
    # the frontend skips the memory-warning check. Populated from
    # ``AgentRegistration.min_memory_gb``.
    min_memory_gb: Optional[float] = None
    # T-X2 (issue #915): declared external-OAuth scope claims, surfaced from
    # ``Agent.REQUIRED_CONNECTORS``. The AgentUI consent dialog renders these
    # in plain language (via SCOPE_DESCRIPTIONS in providers/google.py).
    # Each entry is a serialized ``ConnectorRequirement``:
    # {connector_id: str, scopes: list[str], reason: str}.
    required_connections: List[dict] = Field(default_factory=list)
    # True when the agent loads MCP servers dynamically at runtime (e.g. the
    # chat agent) and gates their tools through the activation ledger. The
    # Settings "Active for" panel lists such agents as activatable for
    # MCP-server connectors even without a static ``required_connections`` entry.
    consumes_mcp_servers: bool = False
    # T-X2: opaque grant-ledger key. Installed agents use ``installed:<id>``,
    # native agents use ``native:<id>``, and custom agents use
    # ``custom:<sha256-prefix>:<id>``. The CLI and UI consent dialog use this
    # when calling ``grant_agent`` / ``revoke_agent_grant``.
    namespaced_agent_id: str = ""
    # Display metadata in the /api/agents contract; the Agent UI renders none of it.
    category: str = "general"
    tags: List[str] = Field(default_factory=list)
    icon: str = ""  # lucide icon name
    tools_count: int = 0
    language: str = "python"  # "python" | "cpp"
    # Multi-device support (issue #1220): declared device configurations.
    # Each entry is a serialized ``DeviceConfig`` from the registry.
    device_configs: List[dict] = Field(default_factory=list)
    # Model-size tiers (issue #1162): "full" vs "lite" (~4B). Each entry is a
    # serialized ``ModelTier``. The frontend renders a single agent card with a
    # model-size selector instead of duplicate "… Lite" cards. Empty for agents
    # that expose only one model size.
    model_tiers: List[dict] = Field(default_factory=list)


class AgentListResponse(BaseModel):
    """List of registered agents."""

    agents: List[AgentInfo]
    total: int


# ── Sessions ────────────────────────────────────────────────────────────────

#: Longest chat title the API accepts; the webui caps its rename box to match.
MAX_SESSION_TITLE_CHARS = 200


class CreateSessionRequest(BaseModel):
    """Request to create a new chat session."""

    title: Optional[str] = Field(None, max_length=MAX_SESSION_TITLE_CHARS)
    model: Optional[str] = None
    system_prompt: Optional[str] = None
    document_ids: List[str] = Field(default_factory=list)
    private: bool = False
    agent_type: Optional[str] = Field(None, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    device: Optional[str] = None
    # Mailbox the mail tools read; None reads every connected one, "microsoft"
    # only Outlook.
    mail_provider: Optional[str] = Field(None, pattern=r"^(google|microsoft)$")
    # Folders the chat may read and write from its first message.
    folders: List[str] = Field(default_factory=list)


class UpdateSessionRequest(BaseModel):
    """Request to update a session."""

    title: Optional[str] = Field(None, max_length=MAX_SESSION_TITLE_CHARS)
    # Pin state for the title (#2165). Omitted + title set → the server pins
    # (a rename is explicit). The webui's client-side auto-title sends False
    # so the server-side LLM titler can still improve the title later.
    title_is_custom: Optional[bool] = None
    # The user's own icon, or "auto" to let GAIA pick again; names and hues
    # are in chat_icons.py. No icon_hue = the icon's own hue.
    icon: Optional[str] = Field(None, max_length=32)
    icon_hue: Optional[str] = Field(None, max_length=32)
    system_prompt: Optional[str] = None
    document_ids: Optional[List[str]] = None
    private: Optional[bool] = None
    agent_type: Optional[str] = Field(None, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    device: Optional[str] = None
    mail_provider: Optional[str] = Field(None, pattern=r"^(google|microsoft)$")


class SessionResponse(BaseModel):
    """A chat session."""

    id: str
    title: str
    # True when the title was explicitly set (user rename / API caller) and
    # is therefore pinned against auto-retitling (#2165).
    title_is_custom: bool = False
    # What the chat list draws beside the title, always resolved (chat_icons.py).
    icon: str = "chat"
    icon_hue: str = "neutral"
    # True when the user picked it, so nothing automatic changes it.
    icon_is_custom: bool = False
    created_at: str
    updated_at: str
    # The chat model: what this chat is set to use, not what answered. The
    # model that answered each turn is in usage_turns.model.
    model: str
    # The model a turn actually runs: custom override, agent preference, device.
    effective_model: Optional[str] = None
    system_prompt: Optional[str] = None
    message_count: int = 0
    document_ids: List[str] = Field(default_factory=list)
    private: bool = False
    agent_type: str = "gaia"
    device: str = "gpu"
    # Mailbox FILTER (#1596): None = every connected mailbox (no pick).
    mail_provider: Optional[str] = None
    # Where the next chat turn is answered. inference_remote is None when that
    # can't be determined, so the UI must not claim the chat stays local.
    inference_remote: Optional[bool] = None
    inference_provider: Optional[str] = None
    inference_provider_name: Optional[str] = None
    inference_description: Optional[str] = None
    # The chat list as a queue (#5221).
    pinned: bool = False
    # A turn finished since the user last opened the chat.
    unread: bool = False
    # How the last turn ended: "done", "failed" or "stopped"; None before any.
    last_run_status: Optional[str] = None
    # "chat" for a person's chats; "eval" and "scheduled" are hidden by default.
    kind: str = "chat"


class SessionPinRequest(BaseModel):
    """Pin or unpin a chat."""

    pinned: bool


class SessionListResponse(BaseModel):
    """List of sessions."""

    sessions: List[SessionResponse]
    total: int


class SearchSnippet(BaseModel):
    """Text around a search hit, split so the UI can highlight ``match``."""

    before: str
    match: str
    after: str


class SessionSearchResult(BaseModel):
    """One chat that matches a search, with where the first hit was."""

    session_id: str
    title: str
    field: Literal["title", "message"]
    snippet: SearchSnippet


class SessionSearchResponse(BaseModel):
    """Chats matching a search query, newest first, at most ``limit``."""

    query: str
    results: List[SessionSearchResult]
    #: More chats matched than ``limit``; only the newest are listed.
    truncated: bool = False


# ── Messages ────────────────────────────────────────────────────────────────


class ChatRequest(BaseModel):
    """Request to send a chat message."""

    session_id: str
    message: str = Field(..., max_length=100_000)
    document_ids: Optional[List[str]] = None
    stream: bool = True
    agent_type: Optional[str] = Field(None, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    #: Elements the user picked in the browser pane (the composer's chips).
    page_elements: Optional[List[PageElement]] = Field(
        None, max_length=_MAX_PAGE_ELEMENTS
    )
    #: Id of the earlier question this message asks again. It and everything after
    #: it are replaced once this one is answered, and kept if it never is.
    replace_from: Optional[int] = None


class SourceInfo(BaseModel):
    """RAG source citation."""

    document_id: str
    filename: str
    chunk: str
    score: float
    page: Optional[int] = None


class ChatResponse(BaseModel):
    """Response from a chat message."""

    message_id: int
    content: str
    sources: List[SourceInfo] = Field(default_factory=list)
    tokens: Optional[Dict[str, int]] = None


class CommandOutputResponse(BaseModel):
    """Structured output from a shell command execution."""

    command: str = ""
    stdout: str = ""
    stderr: str = ""
    return_code: int = 0
    cwd: Optional[str] = None
    duration_seconds: Optional[float] = None
    truncated: bool = False


class FileListResponse(BaseModel):
    """Structured file list from file search tool results."""

    files: List[Dict[str, Any]] = []
    total: int = 0

    @field_validator("files", mode="before")
    @classmethod
    def _names_as_entries(cls, files: Any) -> Any:
        """``list_files`` reports bare names; keep them as ``{"name": ...}``."""
        if not isinstance(files, list):
            return files
        return [{"name": f} if isinstance(f, str) else f for f in files]


class McpOutputResponse(BaseModel):
    """The text an MCP tool returned, capped for the tool row."""

    text: str = ""
    truncated: bool = False


class AgentStepResponse(BaseModel):
    """A single step in the agent's execution (persisted)."""

    id: int
    type: str  # 'thinking' | 'commentary' | 'tool' | 'plan' | 'status' | 'error' | 'policy_alert'
    label: str
    detail: Optional[str] = None
    tool: Optional[str] = None
    decision: Optional[str] = None
    reason: Optional[str] = None
    ruleIds: Optional[List[str]] = None
    policyVersion: Optional[str] = None
    receiptId: Optional[str] = None
    result: Optional[str] = None
    success: Optional[bool] = None
    # The user said no to this call; a reload must not show it as failed.
    declined: Optional[bool] = None
    # Nobody answered its prompt in time; it never ran either.
    timedOut: Optional[bool] = None
    # GAIA's own rule stopped it; nobody was asked, so nobody declined.
    refused: Optional[bool] = None
    # GAIA turned this call down itself; no prompt was shown, so not the user's no.
    autoDeclined: Optional[bool] = None
    # A memory save was refused (private chat, memory off); nothing was stored, and it did not fail.
    skipped: Optional[bool] = None
    # It ran without asking: "full_access" or "accept_edits" was on.
    autoApproved: Optional[Literal["full_access", "accept_edits"]] = None
    # A structured warning's locale key and params (#7116), so a reopened chat
    # renders the saved warning in the reader's language, not its English label.
    key: Optional[str] = None
    params: Optional[Dict[str, str]] = None
    active: bool = False
    planSteps: Optional[List[str]] = None
    planNarrations: Optional[List[str]] = None
    currentStep: Optional[int] = None
    # An update_plan list: each stage's "pending", "in_progress" or "completed".
    stageStatuses: Optional[List[Literal["pending", "in_progress", "completed"]]] = None
    narration: Optional[str] = None
    # The narration is the model's own words for the step, shown untranslated.
    modelTitle: Optional[bool] = None
    timestamp: int = 0
    commandOutput: Optional[CommandOutputResponse] = None
    fileList: Optional[FileListResponse] = None
    mcpServer: Optional[str] = None
    mcpServerLabel: Optional[str] = None
    mcpTool: Optional[str] = None
    mcpOutput: Optional[McpOutputResponse] = None
    latencyMs: Optional[float] = None
    # Render-map card persistence (#2109): populated ONLY when the source
    # tool_result event carried a ``render`` kind (e.g. "table") —
    # render-less tool results keep today's summary-only persistence, a
    # deliberate retention cap since a full tool payload can carry raw email
    # bodies. Without these fields pydantic's default extra='ignore' would
    # silently drop them on every read, so a reload could never rehydrate a
    # card from history.
    render: Optional[str] = None
    data: Optional[Any] = None
    # A finished status the user waited on (a download); a reopened chat still shows it.
    kept: Optional[bool] = None
    # A model the call needed and didn't find; a reopened chat still offers it.
    needsModel: Optional[str] = None


class TurnRouteResponse(BaseModel):
    """The model a ``hybrid`` turn was routed to, and why."""

    model: str
    reason: str = ""
    # True once the classifier has failed several turns in a row.
    degraded: bool = False
    # A one-line warning for the user when ``degraded``; empty otherwise.
    notice: str = ""


class InferenceStatsResponse(BaseModel):
    """LLM inference performance metrics for a message."""

    tokens_per_second: float = 0
    time_to_first_token: float = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # The agent's own step count for the turn, not the number of activity rows.
    steps: Optional[int] = None
    # The model that wrote the answer; unset on answers saved before it was recorded.
    model: Optional[str] = None
    # How long the answer took: from the turn's opening message, less waiting_seconds;
    # for one kept from "Retry with…", how long its model took, loading included.
    seconds: Optional[float] = None
    # True only for an answer kept from "Retry with…".
    retried: Optional[bool] = None
    # Seconds the turn sat on the user's answer to a permission prompt.
    waiting_seconds: Optional[float] = None
    # Where the turn was answered, as the footer says it: "on your GPU", "via Fireworks AI".
    place: Optional[str] = None
    # Set on a ``hybrid`` session's turns.
    route: Optional[TurnRouteResponse] = None


class TurnSummaryPage(BaseModel):
    """A web page the turn read, or a search hit when it read none."""

    url: str
    title: Optional[str] = None
    kind: str  # page | search_result


class TurnSummaryDocument(BaseModel):
    """A document the turn's answer drew passages from."""

    name: str
    path: str
    pages: List[int] = Field(default_factory=list)
    passages: int = 0


class TurnSummaryFile(BaseModel):
    """A file the turn created or changed."""

    path: str
    name: str
    # False for a script or program, which the default app would run.
    openable: bool = False
    # Modification time when the turn ended, to tell a later change or undo.
    mtime: Optional[float] = None


class TurnSummaryOutput(BaseModel):
    """Something the turn made besides a file: an image, an indexed document,
    a memory or a scheduled task."""

    kind: str  # image | document | memory | schedule
    name: str
    path: Optional[str] = None
    detail: Optional[str] = None
    # The memory's id, so the panel can tell whether it was forgotten since.
    ref: Optional[str] = None


class TurnSummaryModel(BaseModel):
    """Where the turn's model ran."""

    remote: bool
    provider: str
    provider_name: str
    name: str


class TurnSummaryLiveData(BaseModel):
    """How the turn's internet tools fared."""

    attempted: int = 0
    failed: int = 0


class TurnSummaryCost(BaseModel):
    """What the turn cost."""

    # local | estimate | unknown | unreported (priced, no usage sent) | no_reply
    kind: str
    usd: Optional[float] = None


class TurnSummaryResponse(BaseModel):
    """Sources, files and data flow of one turn, for the side rail (#5222)."""

    pages: List[TurnSummaryPage] = Field(default_factory=list)
    documents: List[TurnSummaryDocument] = Field(default_factory=list)
    files: List[TurnSummaryFile] = Field(default_factory=list)
    sites: List[str] = Field(default_factory=list)
    outputs: List[TurnSummaryOutput] = Field(default_factory=list)
    live_data: TurnSummaryLiveData = Field(default_factory=TurnSummaryLiveData)
    cost: TurnSummaryCost
    # Absent when the turn's model location could not be determined.
    model: Optional[TurnSummaryModel] = None
    # Why the summary could not be built; the rest is then empty.
    error: Optional[str] = None


class AutomationOrigin(BaseModel):
    """The automation a message came from, and when it was due (epoch seconds)."""

    name: str
    #: One of ``gaia.automations.store.KINDS``; "" for a notice from GAIA itself.
    kind: str
    due_at: float
    late: bool


class MessageResponse(BaseModel):
    """A single message."""

    id: int
    session_id: str
    role: str
    content: str
    created_at: str
    rag_sources: Optional[List[SourceInfo]] = None
    agent_steps: Optional[List[AgentStepResponse]] = None
    stats: Optional[InferenceStatsResponse] = None
    turn_summary: Optional[TurnSummaryResponse] = None
    page_elements: Optional[List[PageElement]] = None
    # Notices from indexing files into the document library during this turn.
    library_notices: Optional[List[str]] = None
    # The user's Stop ended this reply before it finished.
    stopped: bool = False
    # A model failure ended this reply's turn; its content says why.
    failed: bool = False
    # The native program that answered, or the recorded id on a historical turn.
    agent_program: Optional[str] = None
    # The named cause of a failed turn (``model_server_down``), when one was named.
    failure: Optional[str] = None
    # Whether asking again could succeed, when the failure was classified; None is unknown.
    retryable: Optional[bool] = None
    # On a question asked again without getting an answer: the earlier question,
    # still in the chat with its answer.
    retry_of: Optional[int] = None
    # This reply holds only the reason its question got no answer.
    no_answer: bool = False
    # Set when an automation delivered this message rather than a turn.
    automation: Optional[AutomationOrigin] = None


class MessageListResponse(BaseModel):
    """List of messages for a session."""

    messages: List[MessageResponse]
    total: int


# ── Documents ───────────────────────────────────────────────────────────────


class DocumentResponse(BaseModel):
    """A document in the library."""

    id: str
    filename: str
    filepath: str
    file_size: int
    chunk_count: int
    indexed_at: str
    last_accessed_at: Optional[str] = None
    sessions_using: int = 0
    indexing_status: str = (
        "complete"  # pending | indexing | complete | failed | cancelled | missing
    )
    last_error: Optional[str] = None
    # Set with last_error when retrying can't help until the file is fixed:
    # "corrupted", "encrypted", "empty" (no extractable text), "empty_file"
    # (nothing to index), "unsupported_workbook" (.xls or password-protected)
    # or "workbook_too_large" (past the .xlsx size, row or cell caps).
    # "model_server_down" / "model_server_busy" / "model_server_failed": the
    # file is fine; retry later. "disk_full": free some space, then retry.
    # "embedder_missing": download the document search model before retrying.
    error_kind: Optional[str] = None


class DocumentListResponse(BaseModel):
    """List of documents."""

    documents: List[DocumentResponse]
    total: int
    total_size_bytes: int
    total_chunks: int


class DocumentUploadRequest(BaseModel):
    """Request to index a document by path."""

    filepath: str


class AttachDocumentRequest(BaseModel):
    """Request to attach a document to a session."""

    document_id: str


# ── File Browsing ──────────────────────────────────────────────────────────


class FileEntry(BaseModel):
    """A single file or folder entry in a directory listing."""

    name: str
    path: str
    type: str = Field(..., description="Either 'file' or 'folder'")
    size: int = 0
    extension: Optional[str] = None
    modified: Optional[str] = None


class QuickLink(BaseModel):
    """A quick-access link to a common filesystem location."""

    name: str
    path: str
    icon: str = "folder"


class FolderRefusal(BaseModel):
    """Structured reason a chat cannot be given a browsed folder."""

    code: Literal[
        "filesystem_root",
        "home_directory",
        "contains_protected",
        "inside_protected",
    ]
    target: str
    protected_path: Optional[str] = None


class BrowseResponse(BaseModel):
    """Response from the file/folder browse endpoint."""

    current_path: str
    parent_path: Optional[str] = None
    entries: List[FileEntry]
    quick_links: List[QuickLink] = Field(default_factory=list)
    # Why a chat can't be given this folder (home, a drive root, ...); None if it can.
    folder_refusal: Optional[str] = None
    folder_refusal_detail: Optional[FolderRefusal] = None


# ── Folder Indexing ────────────────────────────────────────────────────────


class IndexFolderRequest(BaseModel):
    """Request to index all supported documents in a folder."""

    folder_path: str
    recursive: bool = True


SkippedReason = Literal["unsupported_type", "credential_file"]


class SkippedFile(BaseModel):
    """One file left out of folder indexing, with the reason it was left out."""

    file: str
    reason: SkippedReason


class FolderFailure(BaseModel):
    """One file folder indexing couldn't add, with the error kind the UI translates."""

    file: str
    # ``corrupted``, ``encrypted``, ``empty``, ``empty_file``,
    # ``unsupported_workbook``, ``workbook_too_large``, ``model_server_down``,
    # ``model_server_busy``, ``model_server_failed``, ``embedder_missing`` or ``disk_full``;
    # None when the failure has no kind and only ``errors`` explains it.
    kind: Optional[str] = None


class IndexFolderResponse(BaseModel):
    """Response from folder indexing operation."""

    indexed: int = 0
    failed: int = 0
    # Files in the folder that aren't a type GAIA indexes.
    skipped: int = 0
    # Named skipped files, grouped by reason in the UI. ``reason`` is either
    # ``unsupported_type`` or ``credential_file``.
    skipped_files: List[SkippedFile] = Field(default_factory=list)
    skipped_files_truncated: bool = False
    # Images in the folder: GAIA reads them only when picked one by one.
    skipped_images: int = 0
    documents: List[DocumentResponse] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    # One entry per ``errors`` entry, in the same order.
    failures: List[FolderFailure] = Field(default_factory=list)


IndexJobFileState = Literal[
    "queued", "extracting", "embedding", "done", "failed", "cancelled"
]


class IndexJobFile(BaseModel):
    """One file of a folder indexing job, and how far it has got."""

    # Shown to the user: the path relative to the folder.
    file: str
    state: IndexJobFileState
    # The library row, once the file is indexed.
    doc_id: Optional[str] = None
    chunk_count: int = 0
    # While embedding: chunks embedded so far, and how many there are.
    chunks_done: Optional[int] = None
    chunks_total: Optional[int] = None
    # While extracting a PDF: pages read so far, and the page count.
    pages_done: Optional[int] = None
    pages_total: Optional[int] = None
    # Why the file failed, in words, and the kind the UI translates.
    error: Optional[str] = None
    error_kind: Optional[str] = None


class IndexFolderJobResponse(IndexFolderResponse):
    """A folder indexing job: the counts of ``IndexFolderResponse`` so far, plus each file.

    ``POST /api/documents/index-folder`` answers with it at once, while
    ``state`` is ``running``; ``GET /api/documents/index-jobs/{job_id}``
    returns the same shape as the job goes on. ``documents`` lists the files
    indexed so far, and the library lists them as soon as each finishes.
    """

    job_id: str
    state: Literal["running", "done", "cancelled", "failed"]
    # Why the job as a whole failed (``state`` is ``failed``); per-file
    # failures are in ``errors``.
    error: Optional[str] = None
    folder: str
    recursive: bool = True
    files: List[IndexJobFile] = Field(default_factory=list)
    total: int = 0


class IndexJobListResponse(BaseModel):
    """The folder jobs the server knows, running ones first."""

    jobs: List[IndexFolderJobResponse] = Field(default_factory=list)


class IndexJobCancelResponse(BaseModel):
    """Confirmation that a folder job was told to stop; files already added stay."""

    cancelled: bool
    job_id: str


# ── File Search & Preview ─────────────────────────────────────────────


class FileSearchResult(BaseModel):
    """A single file search result."""

    name: str
    path: str
    size: int
    size_display: str
    extension: str
    modified: str
    directory: str


class FileSearchResponse(BaseModel):
    """Response from file search."""

    results: List[FileSearchResult]
    total: int
    query: str
    searched_locations: List[str] = Field(default_factory=list)
    truncated: bool = False


class OpenFileRequest(BaseModel):
    """Request to open a file or folder in the system file explorer."""

    path: str
    reveal: bool = True
    # Open the file itself in its default app; documents and images only.
    launch: bool = False
    # The chat asking: a folder it was granted opens even outside the home folder.
    session_id: Optional[str] = None


class FileStatusRequest(BaseModel):
    """Paths whose current state the side rail re-checks."""

    paths: List[str] = Field(..., max_length=50)


class FileStatusEntry(BaseModel):
    """Whether a file exists now, and when it last changed."""

    path: str
    # None when the path is outside the home folder and was not checked.
    exists: Optional[bool] = None
    mtime: Optional[float] = None


class FileStatusResponse(BaseModel):
    """Current state of each requested path, in request order."""

    files: List[FileStatusEntry]


class FilePreviewResponse(BaseModel):
    """Response with file content preview."""

    path: str
    name: str
    size: int
    size_display: str
    extension: str
    modified: str
    is_text: bool
    preview_lines: List[str] = Field(default_factory=list)
    total_lines: Optional[int] = None
    columns: Optional[List[str]] = None
    row_count: Optional[int] = None
    encoding: Optional[str] = None


# ── File Upload ──────────────────────────────────────────────────────────


class FileUploadResponse(BaseModel):
    """Response from a file upload."""

    filename: str
    original_name: str
    url: str
    size: int
    content_type: str
    is_image: bool


# ── Paired devices ──────────────────────────────────────────────────────────


class DevicePairingOffer(BaseModel):
    """What the PC's pairing QR code carries, as compact JSON.

    Everything a device needs to pair: where the PC listens, the certificate
    to pin, and a single-use invitation that dies at ``exp``.
    """

    v: int = Field(description="Format version")
    name: str = Field(description="The PC's name, to show on the device")
    pc_id: str = Field(description="Stays the same for this PC, across resets")
    origins: List[str] = Field(
        description="``https://<home-network IPv4>:<port>`` for each address"
    )
    pin: str = Field(description="SHA-256 of the listener's certificate, in hex")
    invite: str = Field(description="The single-use invitation")
    exp: int = Field(description="When the invitation dies, in Unix seconds")


class DevicePairRequest(BaseModel):
    """A device redeeming the invitation it scanned."""

    invitation: str = Field(min_length=1, max_length=64)
    device_name: str = Field(min_length=1, max_length=256)
    platform: DevicePlatform


class DevicePairResponse(BaseModel):
    """The device's token, returned once. The device waits for Allow on the PC."""

    device_id: str
    token: str
    pc_name: str
    pc_id: str
    status: DeviceStatus
    # When a device still pending stops working.
    expires_at: str


class PairedDevice(BaseModel):
    """A paired device, as the PC lists it. Never carries a token or its hash."""

    id: str
    name: str
    platform: DevicePlatform
    status: DeviceStatus
    created_at: str
    last_seen_at: Optional[str] = None
    # Set while pending: when it stops working unless allowed.
    expires_at: Optional[str] = None
    # How many changes it made on this PC that are still on record.
    changes_count: int = 0


class PairedDeviceList(BaseModel):
    """Every paired device."""

    devices: List[PairedDevice]


class DeviceRemoved(BaseModel):
    """A device the PC unpaired: how many of its changes stay on the PC."""

    changes_count: int


class DeviceChange(BaseModel):
    """One change a paired device made on the PC; ``params`` never hold a secret."""

    id: str
    kind: str
    params: Dict[str, Union[str, int, float, bool, None]]
    at: str


class DeviceChangeList(BaseModel):
    """A device's changes, newest first, and how many it has on record."""

    changes: List[DeviceChange]
    total: int


class FailedRedemption(BaseModel):
    """A pairing attempt that failed, and why; the device saw one refusal."""

    at: str
    address: str
    reason: PairFailureReason


class AwayRouteStatus(BaseModel):
    """An away route as the PC sees it: on or off, and why it failed."""

    kind: AwayRouteKind
    on: bool
    #: Turned on by the PC; with ``on`` false it waits for its network to start.
    wanted: bool = False
    origin: Optional[str] = None
    error_code: Optional[str] = None


class DeviceAccessStatus(BaseModel):
    """What the PC shows about access from the home network. Carries no secret."""

    listening: bool
    #: Left on, but waiting for a home network to start; ``error_detail`` says why.
    waiting_for_home: bool = False
    port: int
    error_code: Optional[ListenerErrorCode] = None
    error_detail: Optional[str] = None
    pairing_open: bool
    pairing_expires_at: Optional[str] = None
    idle_expiry_days: int
    pending_expiry_minutes: int
    failed_redemptions: List[FailedRedemption] = Field(default_factory=list)
    routes: List[AwayRouteStatus] = Field(default_factory=list)


class DeviceFeature(BaseModel):
    """Whether phones and tablets may be used with this PC (``device_pairing``)."""

    enabled: bool


class DeviceOrigin(BaseModel):
    """One origin a paired device may reach this PC at."""

    kind: RouteKind
    origin: str


class DeviceRoutes(BaseModel):
    """Every origin a paired device may reach this PC at now."""

    origins: List[DeviceOrigin]
