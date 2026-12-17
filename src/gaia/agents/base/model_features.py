# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which agent features a model gets.

A small model pays for every tool schema on every step and still fails the
features below, so it is not offered them. The tier is a property of the model
(``ModelRequirement.feature_tier``), never the device: Gemma 4 E4B gets the same
features on the GPU and the NPU. Turn a feature on for "compact" once a compact
model passes its evals.
"""

import os
from dataclasses import dataclass, fields
from typing import Dict, FrozenSet, Optional, Tuple


@dataclass(frozen=True)
class ModelFeatures:
    """Agent features a model tier offers. Each field names a ``FEATURE_TOOLS`` key."""

    scratchpad: bool
    email: bool
    calendar: bool
    image_generation: bool
    skill_hub: bool


#: The tools each feature brings, withheld from a model that lacks it.
FEATURE_TOOLS: Dict[str, FrozenSet[str]] = {
    "scratchpad": frozenset(
        {"create_table", "insert_data", "query_data", "list_tables", "drop_table"}
    ),
    "email": frozenset(
        {
            "check_mailbox_access",
            "list_inbox",
            "search_email",
            "read_email",
            "list_mail_folders",
            "get_thread",
            "list_connected_mailboxes",
            "list_waiting_on_you",
            # The bundled send-email skill: a model not offered email can't load it.
            "send-email/list_drafts",
            "send-email/create_draft",
            "send-email/update_draft",
            "send-email/discard_draft",
            "send-email/send_draft",
            "send-email/send_now",
            "send-email/reply_to_message",
            "send-email/forward_message",
        }
    ),
    # The bundled calendar skill's tools: a model not offered them can't load it.
    "calendar": frozenset(
        {
            "calendar/list_calendar_events",
            "calendar/check_calendar_availability",
            "calendar/create_calendar_event",
            "calendar/update_calendar_event",
            "calendar/cancel_calendar_event",
        }
    ),
    "image_generation": frozenset(
        {"generate_image", "list_sd_models", "get_generation_history"}
    ),
    # Installed skills still load and capture_skill stays; only the hub goes.
    "skill_hub": frozenset({"search_skill_hub", "install_skill", "remove_skill"}),
}

FULL = ModelFeatures(
    scratchpad=True, email=True, calendar=True, image_generation=True, skill_hub=True
)
# Measured on Gemma 4 E4B (GPU and NPU): no scratchpad scenario passed, email
# passed 2/12 and followed phishing, image generation only ever fired on an
# injected request, and no skill-hub scenario passed. Calendar has no compact
# eval yet, and it writes to a real calendar.
COMPACT = ModelFeatures(
    scratchpad=False,
    email=False,
    calendar=False,
    image_generation=False,
    skill_hub=False,
)

TIERS: Dict[str, ModelFeatures] = {"full": FULL, "compact": COMPACT}


#: Forces one tier for every model, e.g. to compare the two on one model.
TIER_ENV = "GAIA_FEATURE_TIER"
#: The same choice saved in ``~/.gaia/config.json`` by the Developer screens.
TIER_CONFIG_KEY = "feature_tier"


def tier_override() -> Tuple[str, bool]:
    """``(forced tier or "", locked)``; locked means ``GAIA_FEATURE_TIER`` set it.

    The saved tier counts only while developer mode is asked for.
    """
    tier = os.environ.get(TIER_ENV, "").strip().lower()
    if tier:
        if tier not in TIERS:
            raise ValueError(
                f"{TIER_ENV}={os.environ[TIER_ENV]!r} is not a feature tier; set it "
                f"to one of {sorted(TIERS)}, or unset it to follow the model."
            )
        return tier, True
    from gaia import developer_mode
    from gaia.config import GaiaConfig

    saved = GaiaConfig.load().feature_tier
    # A saved tier is a developer's experiment: it applies only in developer mode.
    if saved is None or not developer_mode.is_requested():
        return "", False
    if saved not in TIERS:
        raise ValueError(
            f"{TIER_CONFIG_KEY} in ~/.gaia/config.json is {saved!r}, not a feature "
            f"tier; set it to one of {sorted(TIERS)} in Settings › Developer, or "
            "remove it to follow the model."
        )
    return saved, False


def features_for_model(model_id: Optional[str]) -> ModelFeatures:
    """The features *model_id* gets; a model GAIA does not list gets them all."""
    from gaia.llm.lemonade_client import find_model_requirement

    tier, _locked = tier_override()
    if not tier:
        requirement = find_model_requirement(model_id) if model_id else None
        tier = requirement.feature_tier if requirement else "full"
    try:
        return TIERS[tier]
    except KeyError as e:
        raise ValueError(
            f"Model {model_id!r} names feature tier {tier!r}; "
            f"expected one of {sorted(TIERS)} (gaia/agents/base/model_features.py)"
        ) from e


#: Models of about 2B or fewer that gaiacpp runs in light mode: compact, with its
#: advanced tools withheld too. Mirrors ``isTinyModel`` in cpp/src/model_registry.cpp.
LIGHT_MODE_MODELS: FrozenSet[str] = frozenset(
    {
        "Qwen3.5-2B-GGUF",
        "user.Qwen3.5-2B-GGUF",
        "qwen3.5-2b-FLM",
        "Qwen3-0.6B-GGUF",
        "user.LFM3-1.7B-GGUF",
    }
)


def _lemonade_key(model_id: str) -> str:
    return model_id.strip().lower().removeprefix("user.")


def light_mode(model_id: Optional[str]) -> bool:
    """Whether gaiacpp runs *model_id* in light mode; a tier forced to "full" turns it off.

    Raises ``ValueError`` when the forced tier is not one GAIA has, as the agent does.
    """
    from gaia.harness_modes import vision_original

    tier, _locked = tier_override()
    if not model_id or tier == "full":
        return False
    key = _lemonade_key(vision_original(model_id) or model_id)
    return key in {_lemonade_key(m) for m in LIGHT_MODE_MODELS}


#: Tools that speak with GAIA's local voice, withheld wherever it isn't proven.
SPEECH_OUTPUT_TOOLS: FrozenSet[str] = frozenset({"dictate_document", "text_to_speech"})


def platform_withheld_tools() -> Dict[str, str]:
    """Tools withheld on this PC whatever the model, each with the reason why."""
    from gaia.config import speech_output_unproven_reason

    reason = speech_output_unproven_reason()
    return dict.fromkeys(sorted(SPEECH_OUTPUT_TOOLS), reason) if reason else {}


def platform_withheld_prompt() -> str:
    """The system-prompt block naming what this PC withholds; empty when nothing is.

    A request with no matching tool and no stated reason gets improvised from
    the shell, so the model is told the capability is off and to say so.
    """
    reason = platform_withheld_tools().get("text_to_speech")
    if not reason:
        return ""
    return (
        f"\n**NO SPEECH OUTPUT ON THIS PC:** {reason} Asked to read aloud, dictate, "
        "or turn text into spoken audio (MP3/WAV) → reply with that and stop. Never "
        "make speech another way: no shell commands (`say`, ffmpeg), scripts, other "
        "tools, installs or downloads.\n"
    )


def withheld_tools(features: ModelFeatures) -> FrozenSet[str]:
    """Every tool of every feature *features* turns off."""
    return frozenset().union(
        *(
            FEATURE_TOOLS[f.name]
            for f in fields(features)
            if not getattr(features, f.name)
        )
    )
