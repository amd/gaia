# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Speech in, speech out and reading an image, on a real Lemonade Server.

Every other test of these mocks the HTTP layer, so a model that loads but
answers wrongly would pass them. These send real audio and a real image to
real models and check what comes back says what the input said.

Opt-in, because each test pulls a model the first time:

    GAIA_RUN_MEDIA_LIVE=1 pytest tests/integration/test_media_live.py -v

Once opted in nothing skips: a server that is down or a model that won't pull
fails the test, so a CI run can't go green having tested nothing.
"""

import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gaia" / "media"
VOICE_MEMO = FIXTURES / "facilities_update.wav"
SIGN = FIXTURES / "bakery_sign.png"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("GAIA_RUN_MEDIA_LIVE") != "1",
        reason="Opt in with GAIA_RUN_MEDIA_LIVE=1 (pulls real models)",
    ),
]


def _transcribe(wav: Path, tmp_path: Path) -> str:
    from gaia.audio.lemonade_asr import LemonadeASRClient
    from gaia.audio.media import to_wav16k_mono

    asr = LemonadeASRClient()
    asr.ensure_model()
    clip = to_wav16k_mono(wav, tmp_path / f"{wav.stem}-16k.wav")
    return asr.transcribe(clip, language="en").text.lower()


def test_whisper_transcribes_a_voice_memo(tmp_path):
    text = _transcribe(VOICE_MEMO, tmp_path)

    for said in ("fire drill", "thursday", "parking lot"):
        assert said in text, f"{said!r} is in the recording but not in: {text}"


def test_kokoro_speech_is_understood_by_whisper(tmp_path):
    from gaia.audio.lemonade_tts import LemonadeTTSClient

    tts = LemonadeTTSClient()
    tts.ensure_model()
    spoken = tmp_path / "spoken.wav"
    seconds = tts.synthesize_to_wav(
        "The blue heron landed beside the old lighthouse this morning.", spoken
    )
    assert seconds > 2, f"{seconds:.1f}s of audio is too short for that sentence"

    text = _transcribe(spoken, tmp_path)

    for said in ("heron", "lighthouse"):
        assert said in text, f"Kokoro said {said!r}; Whisper heard: {text}"


def test_gemma_reads_the_text_on_a_sign():
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
    from gaia.llm.vlm_client import VLMClient

    vlm = VLMClient(vlm_model=DEFAULT_MODEL_NAME)
    assert vlm.check_availability(), f"{DEFAULT_MODEL_NAME} is not on the server"

    text = vlm.extract_from_image(SIGN.read_bytes()).lower()

    for shown in ("halvorsen", "cardamom"):
        assert shown in text, f"{shown!r} is on the sign but not in: {text}"
