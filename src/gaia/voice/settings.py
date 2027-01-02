# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The saved voice settings a reply is spoken with."""

from __future__ import annotations

from gaia.config import GaiaConfig


def saved_voice() -> tuple:
    """What is saved right now, as (voice, speed, chime), read before each reply."""
    from gaia.audio.lemonade_tts import DEFAULT_VOICE

    config = GaiaConfig.load()
    return (
        config.read_aloud_voice or DEFAULT_VOICE,
        config.read_aloud_speed / 100,
        config.voice_chime,
    )
