# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which parts of the GAIA agent run: a mode (light, balanced, full) plus overrides.

One table, ``harness_modes.json`` beside this module, read by the config loader,
the Agent UI backend, the daemon and both harnesses. The terminal UI carries the
same file as ``tui/internal/catalog/harness_modes.json`` and gaiacpp what
automatic leaves out per model as ``cpp/src/model_limits.inc``.
``util/sync_harness_modes.py`` writes both;
``tests/unit/test_harness_modes.py`` fails if they drift.

``harness_mode`` in ``~/.gaia/config.json`` picks the mode. ``None`` is
automatic: :func:`auto_size` looks the chat model, where it runs and this PC's
installed RAM up in the table's ``auto`` rows. ``harness_parts`` holds the parts
the user switched away from that; an empty dict is the mode as shipped. A part
this version doesn't know is dropped rather than refused, so a config written by
a newer GAIA still loads.

The size alone decides what runs. ``models`` in the table records what was
measured per chat model: a part known not to work on it is reported
(:meth:`HarnessSetup.for_model`), never switched off against the user's choice.

While ``image_reading`` is off, the chat model is its text-only twin: the same
weights registered without the vision projector (:func:`sync_chat_model`).
"""

from __future__ import annotations

import json
import math
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Tuple

from gaia.logger import get_logger

log = get_logger(__name__)

_SPEC = json.loads(
    (Path(__file__).with_name("harness_modes.json")).read_text(encoding="utf-8")
)

MODES: Tuple[str, ...] = tuple(_SPEC["modes"])
PARTS: Tuple[str, ...] = tuple(p["id"] for p in _SPEC["parts"])
EMBEDDER_MB: int = _SPEC["embedder_mb"]


@dataclass(frozen=True)
class AutoRow:
    """One line of the automatic lookup; an absent condition fits anything."""

    size: str
    models: Tuple[str, ...] = ()
    device: Optional[str] = None
    max_ram_gb: Optional[float] = None
    plus: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelRecord:
    """What was measured of one chat model."""

    #: The prompt leaves out tools and text another tool covers.
    small: bool = False
    #: The modes GAIA's feature tests ran at on it.
    measured: Tuple[str, ...] = ()
    #: Mode -> part -> why it isn't reliable: ``failed_tests`` or ``not_tested``.
    unreliable: Mapping[str, Mapping[str, str]] = field(default_factory=dict)


def shipped_auto_rows() -> Tuple[AutoRow, ...]:
    """The table's automatic lookup, in order."""
    return tuple(
        AutoRow(
            size=row["size"],
            models=tuple(row.get("models", ())),
            device=row.get("device"),
            max_ram_gb=row.get("max_ram_gb"),
            plus=tuple(row.get("plus", ())),
        )
        for row in _SPEC["auto"]["rows"]
    )


def shipped_models() -> Dict[str, ModelRecord]:
    """The table's measurements: chat model -> its record."""
    return {
        model: ModelRecord(row["small"], tuple(row["measured"]), row["unreliable"])
        for model, row in _SPEC["models"]["ids"].items()
    }


AUTO_ROWS: Tuple[AutoRow, ...] = shipped_auto_rows()
MODELS: Dict[str, ModelRecord] = shipped_models()
_UNKNOWN_MODEL = ModelRecord()
#: Chat model -> the same weights without the vision projector.
TEXT_TWINS: Dict[str, str] = dict(_SPEC["text_twins"]["models"])
#: Installed RAM in GB for :func:`auto_size`, in place of what the OS reports.
RAM_ENV = "GAIA_HARNESS_RAM_GB"
_SAVES_MB: Dict[str, int] = {p["id"]: p["saves_mb"] for p in _SPEC["parts"]}
APPLIES_TO: Dict[str, Tuple[str, ...]] = {
    p["id"]: tuple(p["applies_to"]) for p in _SPEC["parts"]
}
_EMBEDDER_USERS: Dict[str, Tuple[str, ...]] = {
    p["id"]: tuple(p["loads_embedder_on"]) for p in _SPEC["parts"]
}
_GAIACPP_FLAGS: Dict[str, Tuple[str, ...]] = {
    p["id"]: tuple(p["gaiacpp_flags_when_off"]) for p in _SPEC["parts"]
}

#: llama.cpp flags for a chat model when ``full_model_server`` is off: one slot,
#: 2 context checkpoints instead of 16, a 256-token batch and an 8-bit KV cache.
#: Measured on Qwen3.5 2B at 32K: 4.7 GB -> 2.5 GB, same writing speed.
COMPACT_LLAMACPP_ARGS = (
    "--parallel 1 --cache-ram 0 --ctx-checkpoints 2 "
    "-ub 256 -b 256 -fa on -ctk q8_0 -ctv q8_0"
)
#: The largest window a compact model server loads a chat model with.
COMPACT_CONTEXT = 32768

#: The Python agent's tools each part owns, as ``deny_tools`` patterns.
GAIAPY_TOOL_PATTERNS: Dict[str, Tuple[str, ...]] = {
    "document_search": (
        "query_documents",
        "query_specific_file",
        "index_document",
        "index_directory",
        "list_indexed_documents",
        "search_indexed_chunks",
        "summarize_document",
        "dump_document",
        "rag_status",
        "evaluate_retrieval",
        "index_codebase",
        "search_code_index",
        "get_index_status",
        "clear_code_index",
    ),
    "image_reading": ("analyze_image", "answer_question_about_image"),
    "pictures": (
        "generate_image",
        "edit_image",
        "create_image_variation",
        "upscale_image",
        "list_sd_models",
        "get_generation_history",
    ),
    "media": (
        "generate_music",
        "generate_sound_effect",
        "list_audio_generation_models",
        "dictate_document",
        "text_to_speech",
        "transcribe_media",
        "analyze_transcript",
        "export_transcript",
        "refine_transcript",
    ),
    # The send-email and calendar skills bring their own tools; without these
    # tools the skills can't load.
    "email": (
        "check_mailbox_access",
        "list_inbox",
        "search_email",
        "read_email",
        "list_mail_folders",
        "get_thread",
        "list_connected_mailboxes",
        "list_waiting_on_you",
        "send-email/list_drafts",
        "send-email/create_draft",
        "send-email/update_draft",
        "send-email/discard_draft",
        "send-email/send_draft",
        "send-email/send_now",
        "send-email/reply_to_message",
        "send-email/forward_message",
        "calendar/list_calendar_events",
        "calendar/check_calendar_availability",
        "calendar/create_calendar_event",
        "calendar/update_calendar_event",
        "calendar/cancel_calendar_event",
    ),
}


def validate_mode(mode: Optional[str]) -> Optional[str]:
    """``mode`` if this version knows it (None is automatic), else a ValueError."""
    if mode is None or mode in MODES:
        return mode
    raise ValueError(
        f"harness_mode must be one of {', '.join(MODES)}, or unset for "
        f"automatic, got {mode!r}. Choose it in the Agent UI under Settings › "
        "Abilities, with /features in the TUI, or with "
        "`gaia config set harness_mode light`."
    )


def validate_parts(parts: object) -> Dict[str, bool]:
    """``parts`` as part -> bool. A part this version doesn't know is dropped."""
    if not isinstance(parts, Mapping):
        raise ValueError(
            f"harness_parts must map part names to true or false, got {parts!r}."
        )
    out: Dict[str, bool] = {}
    for name, value in parts.items():
        if name not in PARTS:
            continue
        if not isinstance(value, bool):
            raise ValueError(
                f"harness_parts.{name} must be true or false, got {value!r}."
            )
        out[name] = value
    return out


def mode_parts(mode: str) -> Dict[str, bool]:
    """Every part's value in ``mode`` as shipped."""
    if mode not in MODES:
        validate_mode(mode)
    return dict(_SPEC["modes"][mode])


def _same_model(a: Optional[str], b: Optional[str]) -> bool:
    """Compare model ids the way Lemonade lists them: no ``user.``, any case."""

    def norm(m: Optional[str]) -> str:
        return (m or "").strip().lower().removeprefix("user.")

    return bool(a) and norm(a) == norm(b)


def model_record(model: Optional[str]) -> ModelRecord:
    """What was measured of *model*; a text-only twin is judged as its original."""
    wanted = vision_original(model) or model
    return next(
        (r for m, r in MODELS.items() if _same_model(wanted, m)), _UNKNOWN_MODEL
    )


def model_device(model: Optional[str], cloud: bool = False) -> str:
    """Where *model* runs, as the table's rows name it."""
    if cloud:
        return "cloud"
    return "npu" if (model or "").strip().lower().endswith("-flm") else "gpu"


def _windows_installed_kb() -> Optional[int]:
    """RAM fitted to this PC per its firmware, in KiB; None when Windows can't say."""
    import ctypes

    kb = ctypes.c_ulonglong(0)
    if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kb)):
        return kb.value
    return None


def installed_ram_gb() -> Optional[float]:
    """Installed RAM in GiB; ``GAIA_HARNESS_RAM_GB`` overrides it.

    On Windows this is the RAM fitted to the PC, so memory handed to an
    integrated GPU still counts. Elsewhere it is what the OS can use.
    """
    raw = os.environ.get(RAM_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError as e:
            raise ValueError(f"{RAM_ENV} must be a number of GB, got {raw!r}.") from e
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{RAM_ENV} must be a number above 0, got {raw!r}.")
        return value
    if sys.platform == "win32":
        kb = _windows_installed_kb()
        if kb:
            return kb / 2**20
        log.warning(
            "Windows did not report the installed RAM; using the RAM it can use."
        )
    try:
        import psutil

        return psutil.virtual_memory().total / 2**30
    except (ImportError, OSError) as e:
        log.warning("Cannot read this PC's installed RAM (%s).", e)
        return None


def auto_size(
    ram_gb: Optional[float], model: Optional[str], cloud: bool = False
) -> AutoRow:
    """The table's row for *model* on this PC; RAM that can't be read is no limit."""
    wanted = vision_original(model) or model
    device = model_device(model, cloud)
    for row in AUTO_ROWS:
        if row.device not in (None, device):
            continue
        if row.max_ram_gb is not None and (ram_gb is None or ram_gb > row.max_ram_gb):
            continue
        if not row.models or any(_same_model(wanted, m) for m in row.models):
            return row
    return AutoRow("full")


def auto_mode(
    ram_gb: Optional[float], chat_model: Optional[str], cloud: bool = False
) -> Tuple[str, str]:
    """``(mode, why)`` for a PC with ``ram_gb`` of RAM and ``chat_model`` as its chat model.

    ``why`` is ``ram`` (any local model would get this mode here), ``model``,
    ``cloud`` or ``unknown_ram``.
    """
    row = auto_size(ram_gb, chat_model, cloud)
    if ram_gb is not None and row.size == auto_size(ram_gb, None).size:
        return row.size, "ram"
    if row.device == "cloud":
        return row.size, "cloud"
    return row.size, "model" if row.models else "unknown_ram"


def auto_parts_off(model: Optional[str], cloud: bool = False) -> Tuple[str, ...]:
    """The parts automatic leaves out for *model* whatever the PC's RAM.

    What an agent started with no features chosen goes by: gaiacpp on its own
    command line, and either agent once a turn names another model.
    """
    row = auto_size(None, model, cloud)
    parts = mode_parts(row.size)
    return tuple(p for p in PARTS if not parts[p] and p not in row.plus)


def runs_in_the_cloud(run_mode: Optional[str], chat_model: Optional[str]) -> bool:
    """Whether chat runs on a cloud model: the saved run mode, or the model's id."""
    if run_mode == "cloud" or (chat_model or "").startswith("claude-"):
        return True
    from gaia.llm.lemonade_client import cloud_model_provider

    return cloud_model_provider(chat_model) is not None


@dataclass(frozen=True)
class HarnessSetup:
    """The parts that run, and where they came from."""

    mode: str
    #: What runs: the mode, what automatic adds to it, then the user's switches.
    parts: Dict[str, bool]
    #: Parts the user switched away from that.
    overrides: Dict[str, bool]
    #: Every part before those switches.
    base: Dict[str, bool] = field(default_factory=dict)
    #: Nobody chose the mode: GAIA picked it for this PC and chat model.
    auto: bool = False
    #: Why automatic picked it: ``ram``, ``model``, ``cloud`` or ``unknown_ram``.
    auto_reason: Optional[str] = None
    #: Parts automatic left out because of the chat model, not this PC's RAM.
    model_off: Tuple[str, ...] = ()
    #: Parts known not to work on the chat model -> why (see :class:`ModelRecord`).
    unreliable: Mapping[str, str] = field(default_factory=dict)
    #: Whether GAIA's feature tests ran on the chat model in this mode.
    measured: bool = False

    def for_model(self, model: Optional[str]) -> "HarnessSetup":
        """This setup with what is known of *model* in its mode; no part changes."""
        record = model_record(model)
        known = record.unreliable.get(self.mode, record.unreliable.get("full", {}))
        return replace(self, unreliable=known, measured=self.mode in record.measured)

    @property
    def launch_parts(self) -> Dict[str, bool]:
        """What an agent is started with: ``parts``, plus those it leaves out by itself
        for as long as the model needs that, so a switch to a larger one gives them back.
        """
        return {p: on or p in self.model_off for p, on in self.parts.items()}

    @property
    def decided(self) -> bool:
        """The user chose the mode or a part, so the agent is not to go by the model."""
        return not self.auto or bool(self.overrides)

    @property
    def customized(self) -> bool:
        return bool(self.overrides)

    @property
    def is_full(self) -> bool:
        """Every part on: GAIA as it was before modes existed."""
        return all(self.parts.values())

    def on(self, part: str) -> bool:
        if part not in PARTS:
            raise KeyError(f"unknown harness part {part!r}; known: {', '.join(PARTS)}")
        return self.parts[part]

    def needs_embedder(self, harness: str) -> bool:
        """Whether a part that is on loads the embedding model on ``harness``."""
        return any(self.parts[p] and harness in _EMBEDDER_USERS[p] for p in PARTS)

    def saved_mb(self, harness: str, chat_model: Optional[str] = None) -> int:
        """Memory these settings save against ``full`` on ``harness``, measured.

        Image reading saves nothing on a ``chat_model`` with no text-only build.
        """
        no_twin = bool(chat_model) and not (
            text_twin(chat_model) or vision_original(chat_model)
        )
        saved = sum(
            _SAVES_MB[p]
            for p in PARTS
            if not self.parts[p]
            and harness in APPLIES_TO[p]
            and not (p == "image_reading" and no_twin)
        )
        if FULL.needs_embedder(harness) and not self.needs_embedder(harness):
            saved += EMBEDDER_MB
        return saved


def resolve(
    mode: Optional[str],
    overrides: Mapping[str, object],
    *,
    ram_gb: Optional[float] = None,
    chat_model: Optional[str] = None,
    cloud: bool = False,
) -> HarnessSetup:
    """The parts ``mode`` runs once ``overrides`` are applied.

    ``mode`` None is automatic, looked up from ``ram_gb`` and ``chat_model``.
    """
    reason = None
    chosen = validate_mode(mode)
    plus: Tuple[str, ...] = ()
    if chosen is None:
        chosen, reason = auto_mode(ram_gb, chat_model, cloud)
        plus = auto_size(ram_gb, chat_model, cloud).plus
    base = {**mode_parts(chosen), **dict.fromkeys(plus, True)}
    clean = {k: v for k, v in validate_parts(overrides).items() if base.get(k) != v}
    return HarnessSetup(
        mode=chosen,
        parts={**base, **clean},
        overrides=clean,
        auto=mode is None,
        auto_reason=reason,
        base=base,
        model_off=(
            tuple(
                p for p in auto_parts_off(chat_model, cloud) if not {**base, **clean}[p]
            )
            if mode is None
            else ()
        ),
    )


FULL = resolve("full", {})


def current(
    model: Optional[str] = None, *, cloud: Optional[bool] = None
) -> HarnessSetup:
    """The parts that run here: what ``~/.gaia/config.json`` asks for, or automatic,
    on *model* (default: the one chat runs)."""
    from gaia.config import GaiaConfig

    if os.environ.get("GAIA_FEATURE_TIER", "").strip():
        raise ValueError(
            "GAIA_FEATURE_TIER was removed. Unset it and choose a size under Features."
        )
    cfg = GaiaConfig.load()
    model = model or chat_model_in_use(cfg)
    if cfg.harness_mode is not None:
        setup = resolve(cfg.harness_mode, cfg.harness_parts)
    else:
        setup = resolve(
            None,
            cfg.harness_parts,
            ram_gb=installed_ram_gb(),
            chat_model=model,
            cloud=runs_in_the_cloud(cfg.run_mode, model) if cloud is None else cloud,
        )
    return setup.for_model(model)


def chat_model_in_use(cfg) -> str:
    """The model chat runs with *cfg*: the last one picked, else the default."""
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

    return cfg.last_model or cfg.default_model or DEFAULT_MODEL_NAME


#: gaiacpp's flag for "leave out only what the other flags name".
GAIACPP_DECIDED_FLAG = "--all-features"


def _launched_with(setup: HarnessSetup) -> Mapping[str, bool]:
    # A decided gaiacpp leaves nothing out by itself, so it is told everything.
    return setup.parts if setup.decided else setup.launch_parts


def gaiacpp_flags(setup: HarnessSetup) -> Tuple[str, ...]:
    """gaiacpp command-line flags for ``setup``; empty when automatic runs every part.

    On its own gaiacpp leaves out what automatic would for the model each turn
    runs on, so a choice the user made is passed as one.
    """
    decided = (GAIACPP_DECIDED_FLAG,) if setup.decided else ()
    return decided + tuple(
        f for p in PARTS if not _launched_with(setup)[p] for f in _GAIACPP_FLAGS[p]
    )


def gaiacpp_flags_it_takes(
    setup: HarnessSetup, known: frozenset
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """``(flags, parts left on)`` for a gaiacpp whose ``--help`` lists ``known``.

    An older gaiacpp exits on a flag it doesn't know. Its part stays on in that
    agent, and the caller says so.
    """
    flags: List[str] = []
    left_on: List[str] = []
    if setup.decided and GAIACPP_DECIDED_FLAG in known:
        flags.append(GAIACPP_DECIDED_FLAG)
    # Engines predating --all-features cannot adjust the model's tools
    # themselves. Give them the complete selection for this launch.
    chosen = _launched_with(setup) if GAIACPP_DECIDED_FLAG in known else setup.parts
    # Before the split, --no-media also disabled pictures. Only use it
    # when both switches are off. --no-audio-generation leaves speech on.
    combined = (
        not chosen["pictures"]
        and not chosen["media"]
        and "--no-media" in known
        and not {"--no-pictures", "--no-audio-tools"} <= known
    )
    for part in PARTS:
        wanted = _GAIACPP_FLAGS[part]
        if chosen[part] or not wanted:
            continue
        if combined and part in ("pictures", "media"):
            if part == "media":
                flags.append("--no-media")
        elif wanted[0] in known:
            flags += wanted
        elif part == "pictures" and "--no-image-generation" in known:
            flags.append("--no-image-generation")
        else:
            left_on.append(part)
    return tuple(flags), tuple(left_on)


def gaiapy_tool_patterns(setup: HarnessSetup) -> Tuple[str, ...]:
    """``deny_tools`` patterns that withhold the Python agent's parts that are off."""
    parts = _launched_with(setup)
    patterns = [t for p in PARTS if not parts[p] for t in gaiapy_part_patterns(p)]
    return tuple(dict.fromkeys(patterns))


def gaiapy_part_patterns(part: str) -> Tuple[str, ...]:
    """The Python agent's tools *part* owns; empty for a part with no tools there."""
    from gaia.print_mode import SKILL_TOOL_PATTERNS, WEB_TOOL_PATTERNS

    by_name = {"web": tuple(WEB_TOOL_PATTERNS), "skills": tuple(SKILL_TOOL_PATTERNS)}
    return by_name.get(part) or GAIAPY_TOOL_PATTERNS.get(part, ())


def text_twin(model: Optional[str]) -> Optional[str]:
    """The text-only twin of ``model``, or None when it has none."""
    return next((t for m, t in TEXT_TWINS.items() if _same_model(model, m)), None)


def vision_original(model: Optional[str]) -> Optional[str]:
    """The model ``model`` is the text-only twin of, or None."""
    return next((m for m, t in TEXT_TWINS.items() if _same_model(model, t)), None)


def chat_model_for(setup: HarnessSetup, model: Optional[str]) -> Optional[str]:
    """``model`` as ``setup`` runs it: its text-only twin while image reading is off."""
    if setup.on("image_reading"):
        return vision_original(model) or model
    return text_twin(model) or model


#: Asked before a model moves to its text-only twin: None, or why it can't yet.
TwinCheck = Callable[[str], Optional[str]]


def follow_image_reading(
    setup: HarnessSetup, model: Optional[str], can_use_twin: TwinCheck
) -> Tuple[Optional[str], Optional[str]]:
    """``(model to run, why it stays on the vision build)`` for ``model``.

    A model moves to its twin only once ``can_use_twin`` clears it: the model
    server must have the twin registered before anything is pointed at it.
    """
    target = chat_model_for(setup, model)
    if target == model or vision_original(target) is None:
        return target, None
    problem = can_use_twin(target)
    return (model, problem) if problem else (target, None)


def sync_chat_model(
    setup: HarnessSetup, can_use_twin: TwinCheck
) -> Tuple[Dict[str, Tuple[str, str]], List[str]]:
    """Point the saved chat model at the build ``setup`` runs.

    Rewrites ``default_model`` and ``last_model`` in ``~/.gaia/config.json`` between
    a model and its text-only twin. Returns ``(key -> (was, now), problems)``.
    """
    from gaia.config import GaiaConfig

    cfg = GaiaConfig.load()
    changes: Dict[str, Tuple[str, str]] = {}
    problems: List[str] = []
    for key in ("default_model", "last_model"):
        was = getattr(cfg, key)
        if not was:
            continue
        now, problem = follow_image_reading(setup, was, can_use_twin)
        if problem and problem not in problems:
            problems.append(problem)
        if now != was:
            changes[key] = (was, now)
    if changes:
        GaiaConfig.save_keys({k: now for k, (_, now) in changes.items()})
        log.info("Chat model follows image reading: %s", changes)
    return changes, problems
