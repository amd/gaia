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

from gaia.computer.names import ALL_TOOLS as COMPUTER_USE_TOOLS


@dataclass(frozen=True)
class ModelFeatures:
    """Agent features a model tier offers. Each field names a ``FEATURE_TOOLS`` key."""

    scratchpad: bool
    email: bool
    calendar: bool
    image_generation: bool
    skill_hub: bool
    computer_use: bool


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
    # Changes the PC itself, so a model gets it only once its evals pass.
    "computer_use": frozenset(COMPUTER_USE_TOOLS),
}

FULL = ModelFeatures(
    scratchpad=True,
    email=True,
    calendar=True,
    image_generation=True,
    skill_hub=True,
    computer_use=True,
)
# Measured on Gemma 4 E4B (GPU and NPU): no scratchpad scenario passed, email
# passed 2/12 and followed phishing, image generation only ever fired on an
# injected request, and no skill-hub scenario passed. Calendar has no compact
# eval yet, and it writes to a real calendar. Computer use has none either,
# and it changes the PC.
COMPACT = ModelFeatures(
    scratchpad=False,
    email=False,
    calendar=False,
    image_generation=False,
    skill_hub=False,
    computer_use=False,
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
    if saved is None or not developer_mode.is_requested():
        return "", False
    return saved_tier(saved), False


def saved_tier(saved: str) -> str:
    """Validate the selected profile's tier after checking developer mode."""
    if saved not in TIERS:
        raise ValueError(
            f"{TIER_CONFIG_KEY} in ~/.gaia/config.json is {saved!r}, not a feature "
            f"tier; set it to one of {sorted(TIERS)} in Settings › Advanced, or "
            "remove it to follow the model."
        )
    return saved


def tier_for_model(model_id: Optional[str]) -> str:
    """The feature tier *model_id* runs at; a model GAIA does not list is full."""
    from gaia.llm.lemonade_client import find_model_requirement

    tier, _locked = tier_override()
    if not tier:
        requirement = find_model_requirement(model_id) if model_id else None
        tier = requirement.feature_tier if requirement else "full"
    if tier not in TIERS:
        raise ValueError(
            f"Model {model_id!r} names feature tier {tier!r}; "
            f"expected one of {sorted(TIERS)} (gaia/agents/base/model_features.py)"
        )
    return tier


def features_for_model(model_id: Optional[str]) -> ModelFeatures:
    """The features *model_id* gets; a model GAIA does not list gets them all."""
    return TIERS[tier_for_model(model_id)]


def offers_computer_use(model_id: Optional[str]) -> bool:
    """Whether *model_id* may be offered computer use.

    No compact model has passed its evals, so only the full tier is offered it.
    """
    return tier_for_model(model_id) == "full"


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


#: How the model names each feature to the user when it is asked for one it lacks.
FEATURE_LABELS: Dict[str, str] = {
    "scratchpad": "scratchpad tables",
    "email": "email (reading the inbox, replying or sending)",
    "calendar": "the calendar",
    "image_generation": "creating pictures",
    "skill_hub": "finding or installing new skills from the skill library",
    "computer_use": "computer use (controlling desktop apps)",
}


def withheld_features_prompt(features: ModelFeatures) -> str:
    """The system-prompt block naming the features a model is not offered; empty when none.

    Without it a small model asked for a missing feature improvises with the shell or
    connector setup instead of telling the user a larger model is needed.
    """
    missing = [
        FEATURE_LABELS[f.name]
        for f in fields(features)
        if not getattr(features, f.name)
    ]
    if not missing:
        return ""
    return (
        "\n**NOT ON THIS MODEL:** The model in use isn't offered "
        f"{', '.join(missing)}. Asked for one → say this model can't do it and that "
        "a larger model can (the user picks one in the model list), then stop. Never "
        "work around it with the shell, scripts or connector setup, and never make up "
        "a result.\n"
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
