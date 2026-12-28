# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which parts of the GAIA agent run: a mode (light, balanced, full) plus overrides.

One table, ``harness_modes.json`` beside this module, read by the config loader,
the Agent UI backend, the daemon and both harnesses. The terminal UI carries the
same file as ``tui/internal/catalog/harness_modes.json``;
``tests/unit/test_harness_modes.py`` fails if they drift.

``harness_mode`` in ``~/.gaia/config.json`` picks the mode. ``None`` is
automatic: :func:`auto_mode` chooses from this PC's installed RAM and the chat
model, so a small PC runs light without anyone setting it. ``harness_parts``
holds the parts the user switched away from their mode's value; an empty dict is
the mode as shipped. A part this version doesn't know is dropped rather than
refused, so a config written by a newer GAIA still loads.

``switches`` in the table are off until the user turns them on and belong to no
mode. ``harness_switches`` holds the ones that are on (switch -> bool).

While ``image_reading`` is off, the chat model is its text-only twin: the same
weights registered without the vision projector (:func:`sync_chat_model`).
"""

from __future__ import annotations

import json
import math
import os
import sys
from dataclasses import dataclass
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
_AUTO = _SPEC["auto"]
#: Chat model -> the same weights without the vision projector.
TEXT_TWINS: Dict[str, str] = dict(_SPEC["text_twins"]["models"])
#: Installed RAM in GB for :func:`auto_mode`, in place of what the OS reports.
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
#: Off until the user turns them on; no mode sets them.
SWITCHES: Tuple[str, ...] = tuple(s["id"] for s in _SPEC["switches"])
#: Switch -> the harnesses it does anything on.
SWITCH_APPLIES_TO: Dict[str, Tuple[str, ...]] = {
    s["id"]: tuple(s["applies_to"]) for s in _SPEC["switches"]
}
_GAIACPP_SWITCH_FLAGS: Dict[str, Tuple[str, ...]] = {
    s["id"]: tuple(s["gaiacpp_flags_when_on"]) for s in _SPEC["switches"]
}
#: Feature tier -> part -> what a chat model on that tier loses of it (``all``
#: or ``pictures``), whatever the mode.
MODEL_LIMITS: Dict[str, Dict[str, str]] = {
    tier: dict(limits)
    for tier, limits in _SPEC["model_limits"].items()
    if tier != "comment"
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
    "media": (
        "generate_image",
        "edit_image",
        "create_image_variation",
        "upscale_image",
        "list_sd_models",
        "get_generation_history",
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


def validate_switches(switches: object) -> Dict[str, bool]:
    """``switches`` as switch -> bool. One this version doesn't know is dropped."""
    if not isinstance(switches, Mapping):
        raise ValueError(
            "harness_switches must map switch names to true or false, "
            f"got {switches!r}."
        )
    out: Dict[str, bool] = {}
    for name, value in switches.items():
        if name not in SWITCHES:
            continue
        if not isinstance(value, bool):
            raise ValueError(
                f"harness_switches.{name} must be true or false, got {value!r}."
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


def auto_mode(
    ram_gb: Optional[float], chat_model: Optional[str], cloud: bool = False
) -> Tuple[str, str]:
    """``(mode, why)`` for a PC with ``ram_gb`` of RAM and ``chat_model`` as its chat model.

    ``why`` is ``ram``, ``model`` (a small model on a small PC), ``cloud`` (the
    chat model runs elsewhere, so the PC's RAM is not spent on it) or
    ``unknown_ram``.
    """
    if ram_gb is None:
        return _AUTO["unknown_ram_mode"], "unknown_ram"
    if ram_gb <= _AUTO["light_max_ram_gb"]:
        by_ram = "light"
    elif ram_gb <= _AUTO["balanced_max_ram_gb"]:
        by_ram = "balanced"
    else:
        by_ram = "full"
    if cloud:
        floor = _AUTO["cloud_min_mode"]
        if MODES.index(by_ram) < MODES.index(floor):
            return floor, "cloud"
        return by_ram, "ram"
    light_model = any(_same_model(chat_model, m) for m in _AUTO["light_models"])
    if light_model and ram_gb <= _AUTO["light_models_max_ram_gb"]:
        return "light", "ram" if by_ram == "light" else "model"
    return by_ram, "ram"


def not_offered(chat_model: Optional[str], harness: str) -> Dict[str, str]:
    """Parts ``chat_model`` doesn't get on ``harness`` whatever the mode, and how.

    Part -> ``all`` (it never runs on this model) or ``pictures`` (it runs
    without creating pictures). Follows the model's feature tier, including a
    tier forced with ``GAIA_FEATURE_TIER`` or Settings › Advanced › Developer.
    No ``chat_model`` means the one an agent runs when none is saved.
    """
    from gaia.agents.base.model_features import tier_for_model
    from gaia.llm.lemonade_client import resolve_default_chat_model

    model = chat_model or resolve_default_chat_model()
    limits = MODEL_LIMITS.get(tier_for_model(model), {})
    unavailable = {p: kind for p, kind in limits.items() if harness in APPLIES_TO[p]}
    # A positive override lets a compact model use helpers when the mode
    # permits them. A mode that turns them off still passes --max-helpers 0.
    if harness == "gaiacpp" and "helpers" in unavailable:
        raw = os.environ.get("GAIA_MAX_HELPERS", "").lstrip().removeprefix("+")
        count = raw.lstrip("0")
        if (
            0 < len(count) <= 2
            and count.isascii()
            and count.isdigit()
            and int(count) <= 64
        ):
            del unavailable["helpers"]
    return unavailable


def runs_in_the_cloud(run_mode: Optional[str], chat_model: Optional[str]) -> bool:
    """Whether chat runs on a cloud model: the saved run mode, or the model's id."""
    if run_mode == "cloud":
        return True
    from gaia.llm.lemonade_client import cloud_model_provider

    return cloud_model_provider(chat_model) is not None


@dataclass(frozen=True)
class HarnessSetup:
    """The parts that run, and where they came from."""

    mode: str
    parts: Dict[str, bool]
    #: Parts switched away from the mode's value.
    overrides: Dict[str, bool]
    #: Nobody chose the mode: GAIA picked it for this PC and chat model.
    auto: bool = False
    #: Why automatic picked it: ``ram``, ``model``, ``cloud`` or ``unknown_ram``.
    auto_reason: Optional[str] = None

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

    ``mode`` None is automatic, chosen from ``ram_gb`` and ``chat_model``.
    """
    reason = None
    chosen = validate_mode(mode)
    if chosen is None:
        chosen, reason = auto_mode(ram_gb, chat_model, cloud)
    base = mode_parts(chosen)
    clean = {k: v for k, v in validate_parts(overrides).items() if base.get(k) != v}
    return HarnessSetup(
        mode=chosen,
        parts={**base, **clean},
        overrides=clean,
        auto=mode is None,
        auto_reason=reason,
    )


FULL = resolve("full", {})


def current() -> HarnessSetup:
    """The parts that run here: what ``~/.gaia/config.json`` asks for, or automatic."""
    from gaia.config import GaiaConfig

    cfg = GaiaConfig.load()
    if cfg.harness_mode is not None:
        return resolve(cfg.harness_mode, cfg.harness_parts)
    return resolve(
        None,
        cfg.harness_parts,
        ram_gb=installed_ram_gb(),
        chat_model=cfg.default_model,
        cloud=runs_in_the_cloud(cfg.run_mode, cfg.last_model or cfg.default_model),
    )


def gaiacpp_flags(setup: HarnessSetup) -> Tuple[str, ...]:
    """gaiacpp command-line flags for ``setup``; empty when every part is on."""
    return tuple(f for p in PARTS if not setup.on(p) for f in _GAIACPP_FLAGS[p])


def gaiacpp_flags_it_takes(
    setup: HarnessSetup, known: frozenset
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """``(flags, parts left on)`` for a gaiacpp whose ``--help`` lists ``known``.

    An older gaiacpp exits on a flag it doesn't know. Its part stays on in that
    agent, and the caller says so.
    """
    flags: List[str] = []
    left_on: List[str] = []
    for part in PARTS:
        wanted = _GAIACPP_FLAGS[part]
        if setup.on(part) or not wanted:
            continue
        if wanted[0] in known:
            flags += wanted
        else:
            left_on.append(part)
    return tuple(flags), tuple(left_on)


def current_switches() -> Dict[str, bool]:
    """Every switch and whether ``~/.gaia/config.json`` turns it on."""
    from gaia.config import GaiaConfig

    saved = GaiaConfig.load().harness_switches
    return {s: saved.get(s, False) for s in SWITCHES}


def gaiacpp_switch_flags(
    switches: Mapping[str, bool], known: Optional[frozenset] = None
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """``(flags, switches left off)`` for the ``switches`` that are on.

    With ``known`` (the flags a gaiacpp's ``--help`` lists), a switch that
    gaiacpp lacks is left off: an older one exits on a flag it doesn't know.
    """
    flags: List[str] = []
    left_off: List[str] = []
    for switch in SWITCHES:
        wanted = _GAIACPP_SWITCH_FLAGS[switch]
        if not switches.get(switch, False) or not wanted:
            continue
        if known is None or wanted[0] in known:
            flags += wanted
        else:
            left_off.append(switch)
    return tuple(flags), tuple(left_off)


def gaiapy_tool_patterns(setup: HarnessSetup) -> Tuple[str, ...]:
    """``deny_tools`` patterns that withhold the Python agent's parts that are off."""
    from gaia.print_mode import SKILL_TOOL_PATTERNS, WEB_TOOL_PATTERNS

    patterns = []
    if not setup.on("web"):
        patterns += WEB_TOOL_PATTERNS
    if not setup.on("skills"):
        patterns += SKILL_TOOL_PATTERNS
    for part, owned in GAIAPY_TOOL_PATTERNS.items():
        if not setup.on(part):
            patterns += owned
    return tuple(dict.fromkeys(patterns))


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
