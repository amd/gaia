# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA persistent configuration.

Written by ``gaia init`` and ``gaia config set``, read at runtime by
LemonadeManager, the CLI model resolver, and the Agent UI.
Stored at ``~/.gaia/config.json``.
"""

import copy
import json
import logging
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Optional, Tuple

# Re-exported: the resolver lives in a leaf module so gaia.logger can use it.
from gaia.harnesses import HARNESSES, canonical_harness
from gaia.home import (  # noqa: F401  pylint: disable=unused-import
    default_gaia_home,
    devices_dir,
    env_path,
    gaia_home,
)
from gaia.utils.file_lock import (
    FileLockError,
    file_lock,
    lock_dir_unwritable,
    write_text_atomic,
)

log = logging.getLogger(__name__)


def mcp_servers_path() -> Path:
    """Return GAIA's global MCP server list, ``<gaia_home>/mcp_servers.json``."""
    return gaia_home() / "mcp_servers.json"


def gaia_agents_dir() -> Path:
    """Return the folder installed agents live in, ``<gaia_home>/agents``."""
    return gaia_home() / "agents"


# Location is overridable for tests / non-standard installs. GAIA_CONFIG_FILE
# wins outright, then GAIA_CONFIG_DIR; otherwise config.json lives in
# ``gaia_home()``, so a run with its own GAIA_HOME never touches ~/.gaia/config.json.
GAIA_CONFIG_DIR = env_path(os.environ.get("GAIA_CONFIG_DIR")) or gaia_home()
GAIA_CONFIG_FILE = (
    env_path(os.environ.get("GAIA_CONFIG_FILE")) or GAIA_CONFIG_DIR / "config.json"
)

#: Where the image tool saves what it generates, below ``GAIA_CONFIG_DIR``.
GENERATED_IMAGES_SUBDIR = Path("cache", "sd", "images")


def generated_images_dir() -> Path:
    """Return the folder the image tool saves into, read at call time."""
    return GAIA_CONFIG_DIR / GENERATED_IMAGES_SUBDIR


# Read-aloud speed, as a percentage of Kokoro's normal speed.
READ_ALOUD_MIN_SPEED = 50
READ_ALOUD_MAX_SPEED = 200

_PLATFORM_NAMES = {"darwin": "macOS", "win32": "Windows", "linux": "Linux"}


def _current_platform() -> str:
    return sys.platform


def speech_output_unproven_reason(platform: Optional[str] = None) -> Optional[str]:
    """Why GAIA doesn't offer its local voice on this platform, or None where it does.

    The voice is read-aloud, dictation and ``text_to_speech``; *platform* is a
    ``sys.platform`` value and defaults to this PC's.
    """
    platform = platform or _current_platform()
    if platform in GaiaConfig.TESTED_SPEECH_OUTPUT_PLATFORMS:
        return None
    name = _PLATFORM_NAMES.get(platform, platform)
    proven = " and ".join(
        _PLATFORM_NAMES[p] for p in GaiaConfig.TESTED_SPEECH_OUTPUT_PLATFORMS
    )
    return (
        f"Reading aloud and dictation aren't offered on {name} yet, because GAIA "
        f"hasn't verified its local voice there. They work on {proven}; follow "
        f"https://github.com/amd/gaia/issues/8831 for {name}."
    )


class GaiaConfigError(Exception):
    """Raised when the persistent config exists but cannot be used.

    A *missing* config file is not an error (defaults are used); a *present
    but corrupt/unreadable* file is, so it surfaces loudly instead of being
    silently swallowed into defaults.
    """


class DamagedConfigError(GaiaConfigError):
    """The config file is not a readable JSON object, so no setting in it can be used."""

    def __init__(self, config_file: Path, reason: str):
        self.reason = reason
        super().__init__(
            f"GAIA config at {config_file} is damaged: {reason}. Fix the file by "
            "hand, or run `gaia repair settings` to set it aside and start with "
            "default settings (then re-apply with `gaia config set ...`)."
        )


#: The most image-generation steps a saved setting may ask for.
IMAGE_MAX_STEPS = 100

_IMAGE_SIZE_RE = re.compile(r"^([1-9][0-9]{1,4})x([1-9][0-9]{1,4})$")


def parse_image_size(size: str) -> Tuple[int, int]:
    """``(width, height)`` for a ``WIDTHxHEIGHT`` string; raises ValueError otherwise."""
    match = _IMAGE_SIZE_RE.match(str(size).strip())
    if not match:
        raise ValueError(
            f"Image size must be WIDTHxHEIGHT, such as 1024x1024, got {size!r}."
        )
    return int(match.group(1)), int(match.group(2))


def check_image_setting(key: str, value: Any) -> Any:
    """*value* for ``image_model``, ``image_size`` or ``image_steps``, with
    ``auto`` or empty meaning the model's default; raises on anything else.

    Only the shape is checked here: whether a model takes a size needs
    Lemonade's catalog, which :mod:`gaia.sd.settings` reads.
    """
    word = str(value if value is not None else "").strip()
    if not word or word.lower() == "auto":
        return None
    if key == "image_model":
        return word
    if key == "image_size":
        try:
            width, height = parse_image_size(word)
        except ValueError as e:
            raise GaiaConfigError(f"image_size: {e}") from e
        return f"{width}x{height}"
    try:
        steps = int(word)
    except ValueError as e:
        raise GaiaConfigError(
            f"image_steps must be a whole number from 1 to {IMAGE_MAX_STEPS}, or auto; "
            f"got {value!r}."
        ) from e
    if not 1 <= steps <= IMAGE_MAX_STEPS:
        raise GaiaConfigError(
            f"image_steps must be from 1 to {IMAGE_MAX_STEPS}, or auto; got {steps}."
        )
    return steps


def check_read_aloud_voice(value: Any) -> Optional[str]:
    """A Kokoro voice id, or None for the default voice; raises on any other value."""
    from gaia.audio.lemonade_tts import KOKORO_VOICES

    voice = str(value or "").strip()
    if not voice:
        return None
    if voice not in KOKORO_VOICES:
        raise GaiaConfigError(
            f"read_aloud_voice must be a Kokoro voice, got {value!r}. "
            f"Use one of: {', '.join(KOKORO_VOICES)}."
        )
    return voice


#: ``max_context_tokens`` bounds: 0 is no cap; anything else lies between these.
MAX_CONTEXT_TOKENS_MIN = 8192
MAX_CONTEXT_TOKENS_MAX = 16_777_216


def check_max_context_tokens(value: int, where: str = "gaia config") -> int:
    """*value* when it is a context cap GAIA accepts (0 = no cap); raises otherwise."""
    if value != 0 and not MAX_CONTEXT_TOKENS_MIN <= value <= MAX_CONTEXT_TOKENS_MAX:
        raise GaiaConfigError(
            f"{where}: max_context_tokens is a number of tokens from "
            f"{MAX_CONTEXT_TOKENS_MIN:,} to {MAX_CONTEXT_TOKENS_MAX:,}, or 0 for no "
            f"cap, but it is {value:,}. Run `gaia config set max_context_tokens 0` "
            "to use each model's full window."
        )
    return value


def check_read_aloud_speed(value: int) -> int:
    """*value* when it is a read-aloud speed GAIA accepts; raises otherwise."""
    if not READ_ALOUD_MIN_SPEED <= value <= READ_ALOUD_MAX_SPEED:
        raise GaiaConfigError(
            "read_aloud_speed is a percentage of normal speed from "
            f"{READ_ALOUD_MIN_SPEED} to {READ_ALOUD_MAX_SPEED}, got {value}."
        )
    return value


VOICE_TURN_TAKING = ("hands_free", "push_to_talk")
VOICE_MIN_SILENCE_MS = 300
VOICE_MAX_SILENCE_MS = 1200
VOICE_MAX_VOLUME = 100
_VOICE_LANGUAGE_RE = re.compile(r"^(auto|[a-z]{2})$")
_VOICE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
#: Checked when the file is read, so a bad value names its key at startup.
_VOICE_KEYS = (
    "voice_language",
    "voice_asr_model",
    "voice_turn_taking",
    "voice_silence_ms",
    "voice_volume",
)


def check_voice_language(value: Any) -> Optional[str]:
    """An ISO 639-1 code, ``auto``, or None to follow the app's language."""
    language = str(value or "").strip().lower()
    if not language:
        return None
    if not _VOICE_LANGUAGE_RE.match(language):
        raise GaiaConfigError(
            f"voice_language must be a two-letter language code such as 'en' or "
            f"'ar', or 'auto', got {value!r}."
        )
    return language


def check_voice_asr_model(value: Any) -> str:
    """``auto`` or a Lemonade model id."""
    model = str(value or "").strip()
    if not model:
        return "auto"
    if model != "auto" and not _VOICE_MODEL_RE.match(model):
        raise GaiaConfigError(
            f"voice_asr_model must be 'auto' or a Lemonade model id, got {value!r}."
        )
    return model


def check_voice_turn_taking(value: Any) -> str:
    word = str(value or "").strip().lower()
    if word not in VOICE_TURN_TAKING:
        raise GaiaConfigError(
            f"voice_turn_taking must be one of {', '.join(VOICE_TURN_TAKING)}, "
            f"got {value!r}."
        )
    return word


def check_voice_silence_ms(value: int) -> int:
    if not VOICE_MIN_SILENCE_MS <= value <= VOICE_MAX_SILENCE_MS:
        raise GaiaConfigError(
            f"voice_silence_ms is how long a pause ends your turn, from "
            f"{VOICE_MIN_SILENCE_MS} to {VOICE_MAX_SILENCE_MS} ms, got {value}."
        )
    return value


def check_voice_volume(value: int) -> int:
    if not 0 <= value <= VOICE_MAX_VOLUME:
        raise GaiaConfigError(
            f"voice_volume is how loud GAIA speaks in voice mode, from 0 to "
            f"{VOICE_MAX_VOLUME}, got {value}."
        )
    return value


class UnsafeGaiaHomeError(RuntimeError):
    """The resolved GAIA home is not a directory GAIA may own files in.

    Every caller that creates, serves or deletes files under the GAIA home
    raises this, so one ``except`` covers the uninstaller and the Agent UI
    alike.
    """


# Why a GAIA home is structurally unsafe, as returned by
# :func:`unsafe_gaia_home_reason`.
GAIA_HOME_IS_FS_ROOT = "fs_root"
GAIA_HOME_HOLDS_USER_HOME = "user_home"


def _is_server_providers(value: Any) -> bool:
    """True for ``{server address: [provider ids]}``, the saved yes per server."""
    return isinstance(value, dict) and all(
        isinstance(url, str)
        and url
        and isinstance(ids, list)
        and all(isinstance(v, str) for v in ids)
        for url, ids in value.items()
    )


def unsafe_gaia_home_reason(resolved: Path, user_home: Path) -> Optional[str]:
    """Return why owning files under ``resolved`` is unsafe, or None if it isn't.

    Shared so the uninstaller and the Agent UI cannot drift on the question,
    while each keeps its own wording and its own remedy. Both paths treat
    ``<GAIA_HOME>/documents`` as GAIA's to delete, and under ``GAIA_HOME=$HOME``
    that resolves onto the real ``Documents`` folder on Windows and APFS.

    Args:
        resolved: The GAIA home, already resolved to an absolute path.
        user_home: The user's home directory, already resolved.

    Returns:
        ``GAIA_HOME_IS_FS_ROOT``, ``GAIA_HOME_HOLDS_USER_HOME``, or None.
    """
    if resolved == resolved.parent:
        return GAIA_HOME_IS_FS_ROOT
    if resolved == user_home or user_home.is_relative_to(resolved):
        return GAIA_HOME_HOLDS_USER_HOME
    return None


#: Config keys naming a model for the ``hybrid`` router (see gaia.llm.hybrid).
#: The longest chat retention a person can choose: about ten years.
CHAT_RETENTION_MAX_DAYS = 3650

HYBRID_MODEL_KEYS = (
    "hybrid_cheap_model",
    "hybrid_strong_model",
    "hybrid_classifier_model",
)


def _harness_parts_example() -> str:
    """A ``harness_parts`` value quoted for the shells this OS has."""
    plain = """'{"web":false}'"""
    if sys.platform != "win32":
        return plain
    # Windows PowerShell 5.1 and cmd.exe drop inner quotes that aren't escaped.
    return (
        r"""'{\"web\":false}' in Windows PowerShell, """
        r""""{\"web\":false}" in Command Prompt, """
        f"or {plain} in PowerShell 7.3+ and Git Bash"
    )


@dataclass
class GaiaConfig:
    """Persistent GAIA configuration.

    Attributes:
        profile: Last ``gaia init`` profile used (e.g. 'chat', 'npu').
        default_device: Default inference device ('cpu', 'gpu', 'npu').
            GPU is the default — it's the most broadly available accelerated
            path on AMD hardware.
        embedding_device: Where every chat embeds documents and memory.
            ``None`` (the default) is the GPU on every PC; only a device in
            ``TESTED_EMBEDDING_DEVICES`` can be set. Changing it re-embeds
            stored memory.
        default_model: Persistent default model ID for model-bearing commands
            (``gaia chat`` / ``gaia llm`` / ``gaia prompt``) and for new
            Agent UI sessions (``ChatDatabase.create_session``). ``None``
            means "fall back to each caller's built-in default". An
            explicit ``--model`` flag, or an explicit model picked in the
            UI, always wins over this value.
        full_access: Start every session with confirmation prompts off, so the
            agent runs gated tools without asking. Opt-in and OFF by default.

            This is the ONLY thing that turns full access on without someone
            asking for it on that launch, which is why it lives here and
            nowhere else: ``~/.gaia/config.json`` is the user's own file. A
            project-local ``.env`` or a checked-in config must never be able to
            switch off another person's confirmation prompts. The TUI still
            shows its banner on every frame while it is on.
        ask_mode: Start every new Agent UI chat in Ask, where every gated call
            asks. Off by default, so new chats start in Auto, where GAIA
            decides which gated calls need asking (``gaia.ui.auto_mode``);
            ``full_access`` wins when both are set. The terminal UI has no
            Auto yet: it starts in accept edits, or in ask when this is on.
        last_provider: Provider of the model last chosen in the TUI
            (``local``, ``fireworks``, ``amd``, ``claude``, ...). Saved with
            ``last_model`` after every switch the agent confirms.
        last_model: Model id last chosen in the TUI, restored on its next
            launch. A restore that fails is reported, never replaced with
            another model. ``gaia config set last_model ""`` forgets it.
        lemonade_mode: ``"gaia"`` runs GAIA's own private Lemonade;
            ``"external"`` uses the server at ``lemonade_base_url`` and never
            starts one. ``None`` means nobody has chosen yet (behaves as
            ``"gaia"``). See :mod:`gaia.llm.lemonade_choice`.
        lemonade_base_url: The user's Lemonade Server, for ``external`` mode.
        lemonade_api_key_stored: Its API key is in the OS credential store.
            The key itself is never written here.
        lemonade_models_dir: The Hugging Face hub folder GAIA's own Lemonade
            keeps models in, chosen in setup to reuse models already on the PC.
            ``None`` is Lemonade's default. See :mod:`gaia.llm.models_folder`.
        lemonade_env_url_ignored: The ``LEMONADE_BASE_URL`` value the person
            chose GAIA's own server over in the Agent UI. While the variable
            still holds it, GAIA ignores the variable (and ``LEMONADE_API_KEY``
            with it); any other value applies again.
        lemonade_idle_timeout_minutes: Stop GAIA's own Lemonade Server once no
            GAIA process has held it, and it has served no request, for this
            many minutes, so its memory goes back to the system. 0 keeps it
            running until ``gaia daemon stop``. Never applies to a server
            ``LEMONADE_BASE_URL`` names.
        hidden_idle_unload_minutes: Unload every model from GAIA's own Lemonade
            Server once every open GAIA app has had its window hidden (in the
            tray or minimised) and the server has served no request for this
            many minutes, so a GAIA left in the tray gives its memory back.
            The next message loads the model again. 0 keeps models loaded for
            as long as an app is open.
        llamacpp_backend: The llama.cpp backend GAIA asks Lemonade for when it
            loads a local chat model. Only ``TESTED_LLAMACPP_BACKENDS``
            (``vulkan``) can be set, or any backend while
            ``experimental_backends`` is on; a value saved before a backend was
            withdrawn still loads. ``None`` (set it to ``auto``) leaves the
            choice to Lemonade. Takes effect on the next load; the embedding
            model keeps its own.
        experimental_backends: Offer Lemonade backends GAIA hasn't tested
            (engines such as gufo and Loom, llama.cpp on ROCm, CPU or Metal)
            and their models, tagged "Untested backend"; a model GAIA's evals
            cover on such an engine (Qwen4 on Loom) is offered without it.
            Off shows only the tested ones; a backend or model already chosen
            keeps loading.
        flagship_agent: the native GAIA engine, ``gaiacpp``. The former
            ``gaiapy`` setting resolves to the same engine on load.
        cloud_reasoning_effort: ``off`` (the default) sends cloud models no
            ``reasoning_effort``, leaving each at its provider's default.
            ``low``, ``medium`` or ``high`` turns on a one-time probe per cloud
            model and sends that effort to each one seen reasoning, at the cost
            of more tokens and slower replies.
        context_sizes: Context window, in tokens, the user chose per local
            model in the Agent UI (model id -> tokens). Every load of that
            model uses it; a model not listed gets GAIA's automatic size.
        max_context_tokens: The largest window GAIA gives any model on its
            own: the automatic size of a local model and the window a cloud
            turn's history is fitted to. 0 (the default) is no cap, so each
            model gets its full window where memory allows. Never takes a
            local model below its smallest window; a size chosen for one model
            in ``context_sizes`` and ``GAIA_CTX_SIZE`` win over it.
        thinking_levels: How hard a local model thinks before it answers, as
            the user chose per model in the Agent UI (model id -> level). A
            model not listed thinks as it does by default.
        chat_sampling: Per-model chat overrides shared by Agent UI, the TUI
            and gaiacpp. Omitted controls retain their model defaults.
        undo_retention_days: Keep the copies that let a turn's file changes be
            undone for this many days.
        undo_max_mb: Keep at most this many megabytes of those copies; the
            oldest turns go first. The size limit never removes the newest turn.
        chat_retention_days: Delete chats, TUI sessions, messaging
            transcripts and saved gaiacpp sessions once they are older than
            this many days. 0, the default, keeps everything.
        skipped_models: Models the user chose not to download. ``gaia init``
            and first-run setup leave them out until the user asks for one.
        users_server_providers: Cloud providers the user let GAIA register,
            and hold the key for, on their own Lemonade Server (``external``
            mode), keyed by that server's address (``scheme://host:port``),
            so a yes for one server is not a yes for another. GAIA changes
            nothing else on that server. A list saved by an older GAIA names
            no server, so it loads as no yes at all.
        vision_model: Model that reads scans and images, when the user chose
            one in setup. ``None`` uses the chat model if it reads images,
            else Gemma.
        project_context: How much of a repository's CLAUDE.md, AGENTS.md and
            ``.claude/skills`` the agent puts in its prompt: ``full``, ``off``,
            or ``None`` (set it to ``auto``) to decide per model. See
            :mod:`gaia.project_context`.
        image_model: The Lemonade model GAIA creates images with when the
            request names none. ``None`` uses SDXL-Turbo. The Agent UI and the
            TUI share it.
        image_size: ``WIDTHxHEIGHT`` for those images, or ``None`` (set it to
            ``auto``) for the model's own default.
        image_steps: Generation steps, or ``None`` (``auto``) for the model's
            default. More steps add detail and time.
        read_aloud_voice: The Kokoro voice replies are read aloud in, e.g.
            ``af_bella``. ``None`` uses the default voice. The Agent UI and the
            TUI share it.
        read_aloud_speed: How fast replies are read aloud, as a percentage of
            normal speed (50-200).
        read_aloud_auto: Read every finished reply aloud without being asked.
        dynamic_tools: Start a flagship session on its most-used tools, in short
            form, and add the few each request needs, so the first reply reads
            less. ``GAIA_TOOL_LIST=jump`` instead moves to every tool at most
            once. Applies to new sessions. ``GAIA_DYNAMIC_TOOLS`` overrides it.
        history_compaction: Summarize a chat's older turns into one note once
            they outgrow the model's context window, instead of dropping them
            from its view, in every harness mode. ``GAIA_HISTORY_COMPACTION``
            (``on`` or ``off``) overrides it. See
            :mod:`gaia.agents.base.history_compaction`.
        feedback_after_errors: After an unexpected error, the apps offer to send
            feedback about it and ``gaia`` prints a line naming ``gaia feedback``.
            Nothing is sent by itself either way.
        developer_mode: Let GAIA work on its own source: the flagship loads
            its engineering skill and tools. Runs only on a DeepSeek model
            served by Fireworks; see :mod:`gaia.developer_mode`.
            ``GAIA_DEVELOPER_MODE`` overrides it.
        developer_coder: Who does a developer-mode fix: ``gaia`` (GAIA on
            DeepSeek) or ``claude-code`` (the Claude Code CLI).
        feature_tier: Force one feature tier (``full`` or ``compact``) for every
            chat model, in place of the model's own. A developer setting: small
            models have not passed the evals for the tools ``full`` adds.
            ``GAIA_FEATURE_TIER`` overrides it.
        developer_coder_model: The model GAIA fixes on when it is the coder;
            one of ``developer_mode.CODER_MODELS``. Unset, the recommended one.
        device_pairing: Show device pairing, still in development: a phone or
            tablet pairs by QR code and reaches GAIA over pinned TLS on the
            home network. Off by default and, like ``full_access``, honored
            only from this file: no environment variable or ``.env`` turns it
            on, because it lets the PC open a listener on the network. It
            only shows the feature; the listener starts when the PC turns it
            on.
        hybrid_cheap_model: Model the ``hybrid`` model id runs a turn on when
            the classifier judges it routine. ``None`` uses
            ``amd.DeepSeek-V4.1-Flash``. See :mod:`gaia.llm.hybrid`.
        hybrid_strong_model: Model ``hybrid`` runs every other turn on.
            ``None`` uses ``amd.Claude-Opus-5-5``.
        hybrid_classifier_model: Model that labels each turn for ``hybrid``.
            ``None`` uses the cheap model.
        hybrid_classifier_timeout: Seconds ``hybrid`` waits for the label
            (1-120) before running the turn on the strong model.
        hybrid_policy: How readily ``hybrid`` uses the cheap model:
            ``quality`` (default) or ``balanced``, which also sends
            medium-difficulty code changes to it.
        run_mode: Where chat last ran, ``local`` or ``cloud`` (see
            :mod:`gaia.run_modes`). A record: the running chat model decides.
        run_profiles: The chat model each run mode uses when it differs from
            that mode's default (mode -> ``{"chat": model id}``).
        remote_profiles: The chat model the Agent UI's AMD LLM Gateway or Cloud
            reopens on while ``run_profiles["cloud"]`` holds the other one
            (``gateway``/``cloud`` -> ``{"chat": model id}``).
        reduced_motion: Turn off the terminal UI's animations — the shimmer on
            the live status line, a pending prompt's pulse, and the spinner.
            ``GAIA_TUI_REDUCED_MOTION=1`` does the same for one launch.
        harness_mode: Which parts of the agent run: ``light``, ``balanced`` or
            ``full``. ``None`` is automatic: chosen from this PC's RAM and chat
            model. See :mod:`gaia.harness_modes`. The
            Agent UI and the TUI share it.
        harness_parts: Parts switched away from that mode's value (part ->
            on/off). Empty runs the mode as shipped.
        voice_language: The language you speak to GAIA in, as a two-letter code
            or ``auto``. ``None`` follows the app's language.
        voice_asr_model: The speech recognizer, ``auto`` or a Lemonade model id.
        voice_turn_taking: ``hands_free`` (a pause ends your turn) or
            ``push_to_talk``.
        voice_silence_ms: How long a pause ends your turn (300-1200).
        voice_status_updates: Speak a short line before each step in voice mode.
        voice_captions: Show live captions in voice mode.
        voice_volume: How loud GAIA speaks in voice mode, 0-100.
        voice_chime: Play a short tone when GAIA has heard you.
        voice_wake_word: In hands-free voice mode, answer only when addressed
            ("Hey GAIA") or just after GAIA spoke.
    """

    profile: str = "chat"
    default_device: str = "gpu"
    embedding_device: Optional[str] = None
    default_model: Optional[str] = None
    vision_model: Optional[str] = None
    full_access: bool = False
    ask_mode: bool = False
    last_provider: Optional[str] = None
    last_model: Optional[str] = None
    lemonade_mode: Optional[str] = None
    lemonade_base_url: Optional[str] = None
    lemonade_api_key_stored: bool = False
    lemonade_models_dir: Optional[str] = None
    lemonade_env_url_ignored: Optional[str] = None
    lemonade_idle_timeout_minutes: int = 15
    hidden_idle_unload_minutes: int = 15
    llamacpp_backend: Optional[str] = None
    experimental_backends: bool = False
    cloud_reasoning_effort: str = "off"
    context_sizes: Dict[str, int] = field(default_factory=dict)
    max_context_tokens: int = 0
    thinking_levels: Dict[str, str] = field(default_factory=dict)
    chat_sampling: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    undo_retention_days: int = 7
    undo_max_mb: int = 500
    chat_retention_days: int = 0
    skipped_models: List[str] = field(default_factory=list)
    users_server_providers: Dict[str, List[str]] = field(default_factory=dict)
    project_context: Optional[str] = None
    image_model: Optional[str] = None
    image_size: Optional[str] = None
    image_steps: Optional[int] = None
    read_aloud_voice: Optional[str] = None
    read_aloud_speed: int = 100
    read_aloud_auto: bool = False
    dynamic_tools: bool = True
    history_compaction: bool = True
    feedback_after_errors: bool = True
    developer_mode: bool = False
    developer_coder: str = "gaia"
    developer_coder_model: Optional[str] = None
    feature_tier: Optional[str] = None
    flagship_agent: Optional[str] = None
    device_pairing: bool = False
    hybrid_cheap_model: Optional[str] = None
    hybrid_strong_model: Optional[str] = None
    hybrid_classifier_model: Optional[str] = None
    hybrid_classifier_timeout: int = 15
    hybrid_policy: str = "quality"
    run_mode: Optional[str] = None
    run_profiles: Dict[str, Dict[str, str]] = field(default_factory=dict)
    remote_profiles: Dict[str, Dict[str, str]] = field(default_factory=dict)
    reduced_motion: bool = False
    harness_mode: Optional[str] = None
    harness_parts: Dict[str, bool] = field(default_factory=dict)
    #: The user has been told once that GAIA picked a mode below Full.
    features_notice_seen: bool = False
    voice_language: Optional[str] = None
    voice_asr_model: str = "auto"
    voice_turn_taking: str = "hands_free"
    voice_silence_ms: int = 500
    voice_status_updates: bool = True
    voice_captions: bool = True
    voice_wake_word: bool = True
    voice_volume: int = 100
    voice_chime: bool = True
    #: The mode the last launch ran, automatic or chosen. ``None`` until the
    #: first launch: nothing earlier ran, so there is no drop to tell about.
    harness_last_mode: Optional[str] = None

    #: Field values as last read from or written to the file (not a field).
    _loaded: ClassVar[Optional[dict]] = None

    #: Strings accepted for a boolean field, and what each means. Anything
    #: else raises — "false" silently meaning True is the exact accident this
    #: table exists to prevent, and it would turn confirmation prompts OFF.
    _BOOL_WORDS = {
        "true": True,
        "yes": True,
        "on": True,
        "1": True,
        "false": False,
        "no": False,
        "off": False,
        "0": False,
    }

    @classmethod
    def _is_bool_field(cls, key: str) -> bool:
        """True when *key* is declared ``bool``."""
        declared = {f.name: f.type for f in fields(cls)}.get(key)
        return declared is bool or declared == "bool"

    @classmethod
    def _is_int_field(cls, key: str) -> bool:
        """True when *key* is declared ``int``."""
        declared = {f.name: f.type for f in fields(cls)}.get(key)
        return declared is int or declared == "int"

    @classmethod
    def _coerce(cls, key: str, value: Any) -> Any:
        """Convert a raw value to the type the field declares.

        The CLI hands every value through as a string, so a ``bool`` field
        given ``"false"`` would otherwise be stored truthy and read back as
        enabled.
        """
        if key == "lemonade_mode":
            return cls._coerce_lemonade_mode(value)
        if key == "lemonade_base_url":
            return cls._coerce_lemonade_url(value)
        if key == "skipped_models":
            return cls._coerce_model_list(value)
        if key == "users_server_providers":
            return cls._coerce_server_providers(value)
        if key == "project_context":
            return cls._check_project_context(value, "gaia config", "Use one of those.")
        if key in ("image_model", "image_size", "image_steps"):
            return check_image_setting(key, value)
        if key == "read_aloud_voice":
            return check_read_aloud_voice(value)
        if key == "read_aloud_speed":
            return check_read_aloud_speed(cls._whole_number(key, value))
        if key == "max_context_tokens":
            return check_max_context_tokens(cls._whole_number(key, value))
        if key in HYBRID_MODEL_KEYS:
            return cls._check_hybrid_model(key, value, "gaia config")
        if key == "hybrid_classifier_timeout":
            return cls._check_hybrid_timeout(
                cls._whole_number(key, value), "gaia config"
            )
        if key == "hybrid_policy":
            return cls._check_hybrid_policy(value, "gaia config")
        if key == "embedding_device":
            return cls._check_embedding_device(value, "gaia config", offering=True)
        if key == "voice_language":
            return check_voice_language(value)
        if key == "voice_asr_model":
            return check_voice_asr_model(value)
        if key == "voice_turn_taking":
            return check_voice_turn_taking(value)
        if key == "voice_silence_ms":
            return check_voice_silence_ms(cls._whole_number(key, value))
        if key == "voice_volume":
            return check_voice_volume(cls._whole_number(key, value))
        if cls._is_int_field(key):
            return cls._whole_number(key, value)
        if not cls._is_bool_field(key) or isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word not in cls._BOOL_WORDS:
            raise GaiaConfigError(
                f"Config key '{key}' is a true/false setting, but got {value!r}. "
                f"Use one of: {', '.join(sorted(cls._BOOL_WORDS))}."
            )
        return cls._BOOL_WORDS[word]

    @staticmethod
    def _coerce_lemonade_mode(value: Any) -> Optional[str]:
        from gaia.llm.lemonade_choice import MODES

        word = str(value or "").strip().lower()
        if not word:
            return None
        if word not in MODES:
            raise GaiaConfigError(
                f"lemonade_mode must be one of {', '.join(MODES)}, got {value!r}. "
                "'gaia' runs GAIA's own Lemonade; 'external' uses the one at "
                "lemonade_base_url."
            )
        return word

    @staticmethod
    def _coerce_lemonade_url(value: Any) -> Optional[str]:
        from gaia.llm.lemonade_choice import (
            LemonadeChoiceError,
            normalize_external_url,
        )

        if value is None or not str(value).strip():
            return None
        try:
            return normalize_external_url(str(value))
        except LemonadeChoiceError as e:
            raise GaiaConfigError(f"lemonade_base_url: {e}") from e

    @staticmethod
    def _coerce_model_list(value: Any) -> List[str]:
        """A list of model ids; the CLI passes them comma-separated."""
        if isinstance(value, str):
            value = [v for v in (p.strip() for p in value.split(",")) if v]
        if not isinstance(value, list) or not all(
            isinstance(v, str) and v.strip() for v in value
        ):
            raise GaiaConfigError(
                f"skipped_models takes model ids, comma-separated, but got {value!r}."
            )
        return list(dict.fromkeys(v.strip() for v in value))

    @staticmethod
    def _coerce_server_providers(value: Any) -> Dict[str, List[str]]:
        """Server address -> cloud provider ids; the CLI passes it as JSON."""
        if isinstance(value, str):
            try:
                value = json.loads(value) if value.strip() else {}
            except json.JSONDecodeError as e:
                raise GaiaConfigError(
                    "users_server_providers takes a JSON object mapping your "
                    "server's address to provider ids, for example "
                    '\'{"http://localhost:13305": ["amd"]}\', or {} to take '
                    f"every yes back. Got {value!r}: {e}"
                ) from e
        if not _is_server_providers(value):
            raise GaiaConfigError(
                "users_server_providers maps your server's address to provider "
                'ids, for example {"http://localhost:13305": ["amd"]}, but got '
                f"{value!r}."
            )
        return {
            url: list(dict.fromkeys(v.strip() for v in ids if v.strip()))
            for url, ids in value.items()
        }

    @staticmethod
    def _whole_number(key: str, value: Any) -> int:
        """*value* as a non-negative int, or a GaiaConfigError naming *key*."""
        if isinstance(value, bool):
            number = None
        elif isinstance(value, int):
            number = value
        else:
            try:
                number = int(str(value).strip())
            except ValueError:
                number = None
        if number is None or number < 0:
            raise GaiaConfigError(
                f"Config key '{key}' takes a whole number of 0 or more, but got "
                f"{value!r}."
            )
        return number

    #: Built-in llama.cpp backend names; ``auto`` (or empty) is stored as None.
    LLAMACPP_BACKEND_CHOICES = ("auto", "vulkan", "rocm", "metal", "cpu")
    #: Any safe backend name Lemonade reports when ``experimental_backends`` is on.
    _LLAMACPP_BACKEND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
    #: The ones GAIA's evals cover, and so the only ones a user may newly choose
    #: unless ``experimental_backends`` is on. A file saved with another still
    #: loads, so no install stops starting.
    TESTED_LLAMACPP_BACKENDS = ("vulkan",)
    #: ``sys.platform`` values where the Kokoro voice is proven to speak whole
    #: replies; elsewhere read-aloud, dictation and its setup offer are withheld.
    TESTED_SPEECH_OUTPUT_PLATFORMS = ("win32", "linux")

    @classmethod
    def _check_llamacpp_backend(
        cls, value: Any, where: str, *, allow_any_name: bool = False
    ) -> Optional[str]:
        """Normalise a ``llamacpp_backend`` value, raising on anything else."""
        if value is None:
            return None
        word = str(value).strip().lower()
        if word in ("", "auto"):
            return None
        valid = (
            bool(cls._LLAMACPP_BACKEND_NAME_RE.fullmatch(word))
            if allow_any_name
            else word in cls.LLAMACPP_BACKEND_CHOICES
        )
        if not valid:
            raise GaiaConfigError(
                f"{where}: 'llamacpp_backend' must be one of "
                f"{', '.join((*cls.TESTED_LLAMACPP_BACKENDS, 'auto'))}, "
                f"but it is {value!r}. "
                "Run `gaia config set llamacpp_backend auto` to let Lemonade choose."
            )
        return word

    #: Values ``flagship_agent`` can be set to: the harnesses this version can run.
    FLAGSHIP_AGENT_CHOICES = tuple(h.name for h in HARNESSES if h.runnable)

    #: The shape of a harness name, so a name a newer GAIA saved still loads.
    _HARNESS_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")

    @classmethod
    def _check_flagship_agent(
        cls, value: Any, where: str, *, setting: bool = False
    ) -> Optional[str]:
        """Normalise a ``flagship_agent`` value.

        Loading keeps any well-formed name, even one this version can't run, so a
        config a newer GAIA wrote never stops this one from starting; launching it
        raises instead (``gaia.harnesses.require_runnable``). Setting accepts only
        the harnesses this version can run.
        """
        if value is None:
            return None
        word = (
            canonical_harness(value.strip().lower())
            if isinstance(value, str)
            else value
        )
        if setting and word not in cls.FLAGSHIP_AGENT_CHOICES:
            raise GaiaConfigError(
                f"{where}: 'flagship_agent' must be one of "
                f"{', '.join(cls.FLAGSHIP_AGENT_CHOICES)}, but it is {value!r}."
            )
        if not isinstance(word, str) or not cls._HARNESS_NAME.fullmatch(word):
            raise GaiaConfigError(
                f"{where}: 'flagship_agent' must be one of "
                f"{', '.join(cls.FLAGSHIP_AGENT_CHOICES)}, but it is {value!r}. "
                "Change it to one of those, or delete the 'flagship_agent' line "
                "to go back to the default."
            )
        return word

    #: Devices an embedder has a build for. A saved one still loads.
    EMBEDDING_DEVICE_CHOICES = ("gpu", "npu")
    #: The ones whose search GAIA has proven, and so the only ones it offers.
    #: The NPU build (embed-gemma-300m-FLM on FastFlowLM 1.0.7) ranked documents
    #: no better than chance; add it back once a newer build passes.
    TESTED_EMBEDDING_DEVICES = ("gpu",)

    @classmethod
    def _check_embedding_device(
        cls, value: Any, where: str, *, offering: bool = False
    ) -> Optional[str]:
        """Normalise an ``embedding_device`` value; ``auto`` (or empty) is None.

        *offering* refuses a device GAIA hasn't proven, for a new choice; a
        value already saved is read without it.
        """
        if value is None:
            return None
        word = str(value).strip().lower()
        if word in ("", "auto"):
            return None
        allowed = (
            cls.TESTED_EMBEDDING_DEVICES if offering else cls.EMBEDDING_DEVICE_CHOICES
        )
        if word not in allowed:
            raise GaiaConfigError(
                f"{where}: 'embedding_device' must be "
                f"{' or '.join(('auto',) + allowed)}, but it is {value!r}. "
                "Set it to auto to embed on the GPU."
            )
        return word

    #: Values ``cloud_reasoning_effort`` accepts; ``off`` sends no effort.
    CLOUD_REASONING_EFFORT_CHOICES = ("off", "low", "medium", "high")

    @classmethod
    def _check_cloud_reasoning_effort(cls, value: Any, where: str) -> str:
        """Normalise a ``cloud_reasoning_effort`` value, raising on anything else."""
        word = str(value).strip().lower() if isinstance(value, str) else value
        if word not in cls.CLOUD_REASONING_EFFORT_CHOICES:
            raise GaiaConfigError(
                f"{where}: 'cloud_reasoning_effort' must be one of "
                f"{', '.join(cls.CLOUD_REASONING_EFFORT_CHOICES)}, but it is "
                f"{value!r}. Run `gaia config set cloud_reasoning_effort off` to "
                "restore the default."
            )
        return word

    @staticmethod
    def _check_project_context(value: Any, where: str, remedy: str) -> Optional[str]:
        """``full`` or ``off``; ``auto`` (or empty) is stored as None."""
        from gaia.project_context import (
            AUTO,
            ProjectContextError,
            normalize_project_context,
        )

        try:
            word = normalize_project_context(value, where, remedy)
        except ProjectContextError as e:
            raise GaiaConfigError(str(e)) from e
        return None if word == AUTO else word

    @staticmethod
    def _check_hybrid_model(key: str, value: Any, where: str) -> Optional[str]:
        """A hybrid model id; empty means the default (stored as None)."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise GaiaConfigError(
                f"{where}: '{key}' must be a model id, but it is {value!r}."
            )
        value = value.strip()
        if value.lower() == "hybrid":
            raise GaiaConfigError(
                f"{where}: '{key}' can't be 'hybrid', which would route to itself. "
                f'Set it to a concrete model id, or "" for the default.'
            )
        return value or None

    @staticmethod
    def _check_hybrid_timeout(value: int, where: str) -> int:
        if not 1 <= value <= 120:
            raise GaiaConfigError(
                f"{where}: 'hybrid_classifier_timeout' must be 1-120 seconds, but "
                f"it is {value}. Run `gaia config set hybrid_classifier_timeout 15` "
                "for the default."
            )
        return value

    @staticmethod
    def _check_hybrid_policy(value: Any, where: str) -> str:
        from gaia.llm.hybrid import DEFAULT_POLICY, POLICIES

        word = value.strip().lower() if isinstance(value, str) else value
        if word not in POLICIES:
            raise GaiaConfigError(
                f"{where}: 'hybrid_policy' must be one of {', '.join(POLICIES)}, "
                f"but it is {value!r}. Run `gaia config set hybrid_policy "
                f"{DEFAULT_POLICY}` for the default."
            )
        return word

    @staticmethod
    def _check_run_modes(data: dict, where: str) -> None:
        from gaia.run_modes import (
            RunModeError,
            check_mode,
            check_profiles,
            check_remote_profiles,
        )

        try:
            if data.get("run_mode") is not None:
                check_mode(data["run_mode"])
            if "run_profiles" in data:
                check_profiles(data["run_profiles"], where)
            if "remote_profiles" in data:
                check_remote_profiles(data["remote_profiles"], where)
        except RunModeError as e:
            raise GaiaConfigError(
                str(e) if str(e).startswith(where) else f"{where}: {e}"
            ) from e

    @staticmethod
    def _check_context_sizes(value: Any, config_file: Path) -> None:
        if not isinstance(value, dict) or not all(
            isinstance(k, str)
            and isinstance(v, int)
            and not isinstance(v, bool)
            and v > 0
            for k, v in value.items()
        ):
            raise GaiaConfigError(
                f"GAIA config at {config_file}: 'context_sizes' must map model ids "
                f"to a positive number of tokens, but it is {value!r}. Fix it by "
                "hand, or delete the key to go back to automatic sizes."
            )

    @staticmethod
    def _check_thinking_levels(value: Any, config_file: Path) -> None:
        if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in value.items()
        ):
            raise GaiaConfigError(
                f"GAIA config at {config_file}: 'thinking_levels' must map model ids "
                f'to a level such as "low" or "high", but it is {value!r}. Fix it '
                "by hand, or delete the key to go back to each model's default."
            )

    @classmethod
    def field_names(cls) -> List[str]:
        """Return the configurable field names (drives the CLI ``config`` cmd)."""
        return [f.name for f in fields(cls)]

    @staticmethod
    def config_path(path: Optional[Path] = None) -> Path:
        """Resolve the config file path.

        An explicit ``path`` (e.g. from ``--config``) wins; otherwise the
        module default (``GAIA_CONFIG_FILE``, itself env-overridable).
        """
        return Path(path) if path else GAIA_CONFIG_FILE

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "GaiaConfig":
        """Load config from the resolved config file.

        Returns defaults when the file does not exist (a fresh install is not
        an error). Raises :class:`GaiaConfigError` when the file exists but is
        unreadable or not valid JSON — a corrupt config must fail loudly with
        an actionable message, not silently degrade to defaults.
        """
        config_file = cls.config_path(path)
        if not config_file.parent.is_dir():
            return cls()._snapshot()
        try:
            with file_lock(config_file):
                text = cls._read_text(config_file)
        except FileLockError as e:
            if not lock_dir_unwritable(e):
                raise GaiaConfigError(str(e)) from e
            # The directory is read-only to this user, so none of their GAIA
            # processes can replace the file mid-read.
            text = cls._read_text(config_file)
        if text is None:
            return cls()._snapshot()
        return cls._from_doc(cls._parse_doc(text, config_file), config_file)

    @staticmethod
    @contextmanager
    def _locked(config_file: Path) -> Iterator[None]:
        """Hold the cross-process lock on *config_file*, or raise GaiaConfigError."""
        try:
            with file_lock(config_file):
                yield
        except FileLockError as e:
            raise GaiaConfigError(str(e)) from e

    @staticmethod
    def _read_text(config_file: Path) -> Optional[str]:
        """The file's text, or None when it does not exist. Caller holds the lock."""
        try:
            return config_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError as e:
            raise DamagedConfigError(config_file, f"it is not text: {e}") from e
        except OSError as e:
            raise GaiaConfigError(
                f"Cannot read GAIA config at {config_file}: {e}. "
                f"Check file permissions, or delete it to reset to defaults."
            ) from e

    @staticmethod
    def _parse_doc(text: str, config_file: Path) -> dict:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise DamagedConfigError(config_file, f"it is not valid JSON: {e}") from e

        if not isinstance(data, dict):
            raise DamagedConfigError(
                config_file, f"it must be a JSON object, got {type(data).__name__}"
            )
        return data

    @classmethod
    def _from_doc(cls, data: dict, config_file: Path) -> "GaiaConfig":
        from gaia.llm import retired_models

        data = copy.deepcopy(data)
        retired_models.move_saved(data)
        known = set(cls.field_names())
        for key, value in data.items():
            # Strict, as the TUI's reader is: a string is never a true/false
            # setting on disk, so "yes" cannot mean on here and off there.
            if key in known and cls._is_bool_field(key):
                if not isinstance(value, bool):
                    raise GaiaConfigError(
                        f"GAIA config at {config_file}: '{key}' must be true or "
                        f"false (unquoted), but it is {value!r}. Fix it by hand, "
                        f"or delete the key to go back to the default."
                    )
            if key in known and cls._is_int_field(key):
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise GaiaConfigError(
                        f"GAIA config at {config_file}: '{key}' must be a whole "
                        f"number of 0 or more (unquoted), but it is {value!r}. "
                        "Fix it by hand, or delete the key to go back to the "
                        "default."
                    )
        mode = data.get("lemonade_mode")
        if mode is not None and mode not in ("gaia", "external"):
            raise GaiaConfigError(
                f"GAIA config at {config_file}: 'lemonade_mode' must be \"gaia\" "
                f'or "external", but it is {mode!r}. Fix or delete that key in '
                "the file, then retry."
            )
        if "context_sizes" in data:
            cls._check_context_sizes(data["context_sizes"], config_file)
        if "thinking_levels" in data:
            cls._check_thinking_levels(data["thinking_levels"], config_file)
        if "chat_sampling" in data:
            from gaia.llm.chat_sampling import validate_sampling

            choices = data["chat_sampling"]
            if not isinstance(choices, dict):
                raise GaiaConfigError(
                    f"GAIA config at {config_file}: chat_sampling must map model IDs to settings."
                )
            for model, values in choices.items():
                try:
                    validate_sampling(values, stored=True)
                except ValueError as exc:
                    raise GaiaConfigError(
                        f"GAIA config at {config_file}: invalid chat_sampling for {model}: {exc}"
                    ) from exc
        if "skipped_models" in data:
            skipped = data["skipped_models"]
            if not isinstance(skipped, list) or not all(
                isinstance(v, str) for v in skipped
            ):
                raise GaiaConfigError(
                    f"GAIA config at {config_file}: 'skipped_models' must be a "
                    f"list of model ids, but it is {skipped!r}. Fix it by hand, "
                    "or delete the key to download every model setup needs."
                )
        if "users_server_providers" in data:
            allowed = data["users_server_providers"]
            if isinstance(allowed, list) and all(isinstance(v, str) for v in allowed):
                # An older GAIA's list names no server: a yes for it is a yes for none.
                if allowed:
                    log.info(
                        "Ignoring users_server_providers %s from %s: it names no "
                        "server, so GAIA asks again before changing yours.",
                        allowed,
                        config_file,
                    )
                data = {**data, "users_server_providers": {}}
            elif not _is_server_providers(allowed):
                raise GaiaConfigError(
                    f"GAIA config at {config_file}: 'users_server_providers' must "
                    "map your server's address to cloud provider ids, but it is "
                    f"{allowed!r}. Fix it by hand, or delete the key so GAIA asks "
                    "again."
                )
        cls._check_run_modes(data, f"GAIA config at {config_file}")
        if "custom_models" in data:
            from gaia.llm.custom_models import validate_entries

            validate_entries(data["custom_models"], config_file)
        if "cloud_providers" in data:
            from gaia.llm.cloud_providers import validate_entries as check_providers

            check_providers(data["cloud_providers"], config_file)
        kwargs = {k: v for k, v in data.items() if k in known}
        if "llamacpp_backend" in kwargs:
            kwargs["llamacpp_backend"] = cls._check_llamacpp_backend(
                kwargs["llamacpp_backend"],
                f"GAIA config at {config_file}",
                allow_any_name=True,
            )
        if "cloud_reasoning_effort" in kwargs:
            kwargs["cloud_reasoning_effort"] = cls._check_cloud_reasoning_effort(
                kwargs["cloud_reasoning_effort"], f"GAIA config at {config_file}"
            )
        if "flagship_agent" in kwargs:
            kwargs["flagship_agent"] = cls._check_flagship_agent(
                kwargs["flagship_agent"], f"GAIA config at {config_file}"
            )
        if "embedding_device" in kwargs:
            kwargs["embedding_device"] = cls._check_embedding_device(
                kwargs["embedding_device"], f"GAIA config at {config_file}"
            )
        where = f"GAIA config at {config_file}"
        for key in HYBRID_MODEL_KEYS:
            if key in kwargs:
                kwargs[key] = cls._check_hybrid_model(key, kwargs[key], where)
        if "hybrid_classifier_timeout" in kwargs:
            kwargs["hybrid_classifier_timeout"] = cls._check_hybrid_timeout(
                kwargs["hybrid_classifier_timeout"], where
            )
        if "max_context_tokens" in kwargs:
            check_max_context_tokens(kwargs["max_context_tokens"], where)
        if "hybrid_policy" in kwargs:
            kwargs["hybrid_policy"] = cls._check_hybrid_policy(
                kwargs["hybrid_policy"], where
            )
        if "project_context" in kwargs:
            kwargs["project_context"] = cls._check_project_context(
                kwargs["project_context"],
                f"GAIA config at {config_file}",
                "Fix or delete that key in the file, then retry.",
            )
        if "harness_mode" in kwargs or "harness_parts" in kwargs:
            kwargs.update(
                cls._check_harness(
                    kwargs.get("harness_mode"),
                    kwargs.get("harness_parts", {}),
                    f"GAIA config at {config_file}",
                )
            )
        for key in _VOICE_KEYS:
            if key in kwargs:
                try:
                    kwargs[key] = cls._coerce(key, kwargs[key])
                except GaiaConfigError as e:
                    raise GaiaConfigError(
                        f"GAIA config at {config_file}: {e} Fix or delete that "
                        "key in the file, then retry."
                    ) from e
        return cls(**kwargs)._snapshot()

    @staticmethod
    def _check_harness(mode: Any, parts: Any, where: str) -> dict:
        """Valid ``harness_mode`` and ``harness_parts`` values, or a GaiaConfigError."""
        from gaia import harness_modes

        try:
            return {
                "harness_mode": harness_modes.validate_mode(mode),
                "harness_parts": harness_modes.validate_parts(parts),
            }
        except ValueError as e:
            raise GaiaConfigError(f"{where}: {e}") from e

    def _snapshot(self) -> "GaiaConfig":
        """Record the values as read, so :meth:`save` writes only what changed."""
        # Per-instance on purpose; the ClassVar keeps it out of fields().
        self._loaded = {  # type: ignore[misc]
            f.name: getattr(self, f.name) for f in fields(self)
        }
        return self

    def _changed(self) -> dict:
        loaded = self._loaded
        current = {f.name: getattr(self, f.name) for f in fields(self)}
        if loaded is None:
            return current
        return {k: v for k, v in current.items() if loaded.get(k) != v}

    @staticmethod
    def _write_doc(config_file: Path, doc: dict) -> None:
        """Atomically replace *config_file* with *doc*. Caller holds the lock."""
        write_text_atomic(config_file, json.dumps(doc, indent=2) + "\n")

    @classmethod
    def update(
        cls,
        mutate: Callable[["GaiaConfig"], None],
        path: Optional[Path] = None,
        *,
        on_unreadable: Optional[Callable[[GaiaConfigError], None]] = None,
    ) -> "GaiaConfig":
        """Apply *mutate* to the config on disk as one locked read-modify-write.

        The file is re-read under the lock, so a key another process saved
        since this one last loaded survives, and so do keys this class does not
        declare. Every declared field is then written. Returns the result.

        Args:
            on_unreadable: When given, an unreadable or invalid file is reported
                to it and replaced by defaults instead of raising. Only
                ``gaia init``, the recovery path, passes it.
        """
        config_file = cls.config_path(path)
        with cls._locked(config_file):
            try:
                text = cls._read_text(config_file)
                doc = {} if text is None else cls._parse_doc(text, config_file)
                config = cls._from_doc(doc, config_file)
            except GaiaConfigError as e:
                if on_unreadable is None:
                    raise
                on_unreadable(e)
                doc, config = {}, cls()
            mutate(config)
            doc.update({f.name: getattr(config, f.name) for f in fields(config)})
            cls._write_doc(config_file, doc)
        log.info(f"Saved GAIA config to {config_file}")
        return config._snapshot()

    @classmethod
    def edit_doc(
        cls, mutate: Callable[[dict], None], path: Optional[Path] = None
    ) -> "GaiaConfig":
        """Apply *mutate* to the raw JSON document as one locked read-modify-write.

        Unlike :meth:`update`, only the keys *mutate* touches change; the
        result is validated before it is written. Returns the new config.
        """
        config_file = cls.config_path(path)
        with cls._locked(config_file):
            text = cls._read_text(config_file)
            doc = {} if text is None else cls._parse_doc(text, config_file)
            mutate(doc)
            config = cls._from_doc(doc, config_file)
            cls._write_doc(config_file, doc)
        log.info(f"Saved GAIA config to {config_file}")
        return config

    @classmethod
    def move_retired_models(cls) -> List[Tuple[str, str]]:
        """Save each retired model choice as its replacement; returns what moved."""
        from gaia.llm import retired_models

        config_file = cls.config_path()
        if not config_file.is_file():
            return []
        with cls._locked(config_file):
            text = cls._read_text(config_file)
        doc = {} if text is None else cls._parse_doc(text, config_file)
        if not retired_models.move_saved(doc):
            return []
        moved: List[Tuple[str, str]] = []
        cls.edit_doc(lambda fresh: moved.extend(retired_models.move_saved(fresh)))
        return moved

    def save(self, path: Optional[Path] = None) -> None:
        """Write the fields changed since this config was loaded.

        Fields left as loaded take whatever the file holds now, so a key
        another process saved in the meantime survives. A config not read from
        a file (``GaiaConfig()``) writes every field.
        """
        values = self._changed()

        def _apply(config: "GaiaConfig") -> None:
            for name, value in values.items():
                setattr(config, name, value)

        self.update(_apply, path)
        self._snapshot()

    @classmethod
    def save_key(
        cls, key: str, value: Any, path: Optional[Path] = None
    ) -> "GaiaConfig":
        """Set one key in the config file, keeping every other key in it.

        Keys this class does not declare (written by a newer GAIA or by the
        TUI) survive, and so does every other declared key exactly as the file
        holds it. Returns the reloaded config.
        """
        return cls.save_keys({key: value}, path)

    @classmethod
    def save_keys(cls, values: dict, path: Optional[Path] = None) -> "GaiaConfig":
        """Set several keys in one locked read-modify-write; see :meth:`save_key`."""
        config_file = cls.config_path(path)
        with cls._locked(config_file):
            text = cls._read_text(config_file)
            doc = {} if text is None else cls._parse_doc(text, config_file)
            config = cls._from_doc(doc, config_file)
            for key, value in values.items():
                config.set(key, value)
                doc[key] = getattr(config, key)
            cls._write_doc(config_file, doc)
        log.info(f"Saved {', '.join(values)} to GAIA config at {config_file}")
        return config._snapshot()

    def get(self, key: str) -> Any:
        """Return the value of a config field, raising on an unknown key."""
        if key not in self.field_names():
            raise GaiaConfigError(
                f"Unknown config key '{key}'. "
                f"Valid keys: {', '.join(self.field_names())}."
            )
        return getattr(self, key)

    @staticmethod
    def _check_developer_choice(key: str, value: Any) -> Optional[str]:
        """A developer setting's value, or a GaiaConfigError naming the choices.

        An empty value clears ``feature_tier`` and ``developer_coder_model``.
        """
        from gaia import developer_mode
        from gaia.agents.base.model_features import TIERS

        choices = {
            "feature_tier": sorted(TIERS),
            "developer_coder": list(developer_mode.CODERS),
            "developer_coder_model": list(developer_mode.CODER_MODELS),
        }[key]
        if value in (None, "") and key != "developer_coder":
            return None
        if value not in choices:
            raise GaiaConfigError(
                f"gaia config: {key} must be one of {', '.join(choices)}; got {value!r}."
            )
        return str(value)

    def set(self, key: str, value: str) -> None:
        """Set a config field, raising on an unknown key or an unusable value."""
        if key not in self.field_names():
            raise GaiaConfigError(
                f"Unknown config key '{key}'. "
                f"Valid keys: {', '.join(self.field_names())}."
            )
        if key == "llamacpp_backend":
            backend = self._check_llamacpp_backend(
                value, "gaia config", allow_any_name=self.experimental_backends
            )
            if (
                backend is not None
                and backend not in self.TESTED_LLAMACPP_BACKENDS
                and not self.experimental_backends
            ):
                raise GaiaConfigError(
                    f"gaia config: llama.cpp's '{backend}' backend isn't one GAIA has "
                    f"tested. Choose {', '.join(self.TESTED_LLAMACPP_BACKENDS)}, or "
                    "auto to let Lemonade pick. To try it anyway, run `gaia config "
                    "set experimental_backends true` first."
                )
            setattr(self, key, backend)
            return
        if key == "cloud_reasoning_effort":
            setattr(self, key, self._check_cloud_reasoning_effort(value, "gaia config"))
            return
        if key == "flagship_agent":
            setattr(
                self,
                key,
                self._check_flagship_agent(value, "gaia config", setting=True),
            )
            return
        if key in ("feature_tier", "developer_coder", "developer_coder_model"):
            setattr(self, key, self._check_developer_choice(key, value))
            return
        if key == "embedding_device":
            setattr(
                self,
                key,
                self._check_embedding_device(value, "gaia config", offering=True),
            )
            return
        if key in ("run_mode", "run_profiles", "remote_profiles"):
            self._check_run_modes({key: value}, "gaia config")
            setattr(self, key, value)
            return
        if key == "harness_mode":
            mode = None if value in (None, "", "auto", "default") else value
            setattr(self, key, self._check_harness(mode, {}, "gaia config")[key])
            return
        if key == "harness_parts":
            raw = value
            if isinstance(value, str):
                try:
                    raw = json.loads(value) if value.strip() else {}
                except json.JSONDecodeError as e:
                    raise GaiaConfigError(
                        "gaia config: harness_parts takes JSON, for example "
                        f"{_harness_parts_example()}. Or choose parts in the Agent UI "
                        "under Settings › Abilities, or with /features in the TUI."
                    ) from e
            setattr(self, key, self._check_harness(None, raw, "gaia config")[key])
            return
        if key == "chat_retention_days":
            days = self._whole_number(key, value)
            if days > CHAT_RETENTION_MAX_DAYS:
                raise GaiaConfigError(
                    "gaia config: chat_retention_days takes 0 (keep everything) "
                    f"or 1-{CHAT_RETENTION_MAX_DAYS} days, not {days}."
                )
            setattr(self, key, days)
            return
        if key == "context_sizes":
            raise GaiaConfigError(
                "context_sizes is set per model: choose a context size in the "
                "Agent UI under Settings › Models, or edit config.json by hand."
            )
        if key == "chat_sampling":
            raise GaiaConfigError(
                "Set chat_sampling per model in Agent UI under Settings › Models."
            )
        if key == "thinking_levels":
            raise GaiaConfigError(
                "thinking_levels is set per model: choose a thinking level in the "
                "Agent UI under Settings › Models, or edit config.json by hand."
            )
        setattr(self, key, self._coerce(key, value))

    def resolve_model(
        self, cli_value: Optional[str], builtin_default: Optional[str]
    ) -> Optional[str]:
        """Resolve the effective model with documented precedence.

        Highest wins: explicit ``--model`` flag > config ``default_model`` >
        the command's built-in default.
        """
        if cli_value:
            return cli_value
        if self.default_model:
            return self.default_model
        return builtin_default
