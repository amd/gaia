# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which of the Python agent's tools its chat model is offered.

Which size a model gets is data: ``src/gaia/harness_modes.json``. This module
only turns what that size leaves out into the tools to withhold and the line
telling the model to say so.
"""

from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional

from gaia import harness_modes

#: Withheld from a ``small`` model beside its parts, to keep its prompt short:
#: files still answer data questions, and installed skills still load.
SMALL_MODEL_WITHHELD: FrozenSet[str] = frozenset(
    {
        "create_table",
        "insert_data",
        "query_data",
        "list_tables",
        "drop_table",
        "search_skill_hub",
        "install_skill",
        "remove_skill",
    }
)


@dataclass(frozen=True)
class ModelFeatures:
    """What one chat model is offered."""

    #: Parts of ``harness_modes.json`` left out on this model.
    not_offered: FrozenSet[str] = frozenset()
    #: Parts off for any other reason: the user's choice, or this PC's memory.
    turned_off: FrozenSet[str] = frozenset()
    #: A small model, which also goes without ``SMALL_MODEL_WITHHELD``.
    small: bool = False

    def offers(self, part: str) -> bool:
        """Whether *part* runs."""
        return part not in self.not_offered and part not in self.turned_off


FULL = ModelFeatures()


def features_for_model(model_id: Optional[str]) -> ModelFeatures:
    """What *model_id* is offered under the saved features.

    Features the user chose are not the model's to change, so then only the
    ``small`` prompt follows the model. With no model named, nothing is left out.
    """
    if not model_id:
        return FULL
    setup = harness_modes.current(model_id)
    by_model = frozenset() if setup.decided else frozenset(setup.model_off)
    off = {
        p
        for p, on in setup.parts.items()
        if not on and p in PART_LABELS and "gaiapy" in harness_modes.APPLIES_TO[p]
    }
    return ModelFeatures(
        not_offered=frozenset(off & by_model),
        turned_off=frozenset(off - by_model),
        small=harness_modes.model_record(model_id).small,
    )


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


#: How the model names each part to the user when it is asked for one it lacks.
PART_LABELS: Dict[str, str] = {
    "memory": "remembering things across chats",
    "document_search": "searching the document library",
    "image_reading": "reading pictures",
    "web": "looking things up on the web",
    "skills": "skills",
    "pictures": "creating pictures",
    "media": "making music, sound or speech",
    "email": "email (reading the inbox, replying or sending) or the calendar",
}


def withheld_features_prompt(features: ModelFeatures) -> str:
    """The system-prompt block naming what is off, and why; empty when nothing is.

    Without it a small model asked for a missing feature improvises with the shell or
    connector setup instead of telling the user a larger model is needed.
    """
    missing: List[str] = [
        label for part, label in PART_LABELS.items() if part in features.not_offered
    ]
    if features.small:
        missing += [
            "scratchpad tables",
            "finding or installing new skills from the skill library",
        ]
    text = ""
    if missing:
        text += (
            "\n**NOT ON THIS MODEL:** The model in use isn't offered "
            f"{', '.join(missing)}. Asked for one → say this model can't do it and that "
            "a larger model can (the user picks one in the model list), then stop. Never "
            "work around it with the shell, scripts or connector setup, and never make up "
            "a result.\n"
        )
    turned_off = [
        label for part, label in PART_LABELS.items() if part in features.turned_off
    ]
    if turned_off:
        text += (
            f"\n**TURNED OFF:** {', '.join(turned_off)}. Asked for one → say it is off "
            "and that the user can turn it on in Settings › Abilities › Features (or with /features "
            "in the terminal app), then stop. Never work around it or make up a result.\n"
        )
    return text


def withheld_tools(features: ModelFeatures) -> FrozenSet[str]:
    """Every tool *features* turns off."""
    tools = set(SMALL_MODEL_WITHHELD) if features.small else set()
    for part in features.not_offered:
        tools.update(harness_modes.gaiapy_part_patterns(part))
    return frozenset(tools)
