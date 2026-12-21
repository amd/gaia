# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Read replies aloud: the voice settings, and speech for one piece of text.

Speech comes from Lemonade's Kokoro model. The settings live in
``~/.gaia/config.json`` so the TUI reads replies in the same voice.
"""

from __future__ import annotations

import asyncio
import io
import logging
import threading
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from gaia.config import (
    READ_ALOUD_MAX_SPEED,
    READ_ALOUD_MIN_SPEED,
    GaiaConfig,
    GaiaConfigError,
    check_read_aloud_speed,
    check_read_aloud_voice,
    speech_output_unproven_reason,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["speech"])

#: Longest text one request may speak; the app splits a reply into pieces
#: this size so the first one plays while the next is made.
MAX_SPEECH_CHARS = 1000


class Voice(BaseModel):
    id: str
    name: str
    accent: str
    gender: str
    quality: str


class SpeechSettings(BaseModel):
    voice: str
    speed: int
    auto: bool
    min_speed: int = READ_ALOUD_MIN_SPEED
    max_speed: int = READ_ALOUD_MAX_SPEED
    voices: List[Voice]
    #: False where GAIA doesn't offer its voice; the app hides Read aloud.
    available: bool = True
    unavailable_reason: Optional[str] = None


class SpeechSettingsUpdate(BaseModel):
    voice: Optional[str] = None
    speed: Optional[int] = None
    auto: Optional[bool] = None


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_SPEECH_CHARS)
    voice: Optional[str] = None
    speed: Optional[int] = None


def _settings(config: GaiaConfig) -> SpeechSettings:
    from gaia.audio.lemonade_tts import DEFAULT_VOICE, voice_catalog

    unproven = speech_output_unproven_reason()
    return SpeechSettings(
        voice=config.read_aloud_voice or DEFAULT_VOICE,
        speed=config.read_aloud_speed,
        auto=config.read_aloud_auto,
        voices=[Voice(**v) for v in voice_catalog()],
        available=unproven is None,
        unavailable_reason=unproven,
    )


def _load_config() -> GaiaConfig:
    try:
        return GaiaConfig.load()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/speech/settings", response_model=SpeechSettings)
def get_speech_settings() -> SpeechSettings:
    """The read-aloud voice, speed and auto-read choice, with every voice offered."""
    return _settings(_load_config())


@router.put("/api/speech/settings", response_model=SpeechSettings)
def update_speech_settings(body: SpeechSettingsUpdate) -> SpeechSettings:
    """Save any of voice, speed and auto-read; the others keep their value."""
    values: Dict[str, object] = {}
    try:
        if body.voice is not None:
            values["read_aloud_voice"] = check_read_aloud_voice(body.voice)
        if body.speed is not None:
            values["read_aloud_speed"] = check_read_aloud_speed(body.speed)
        if body.auto is not None:
            values["read_aloud_auto"] = body.auto
    except GaiaConfigError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not values:
        return _settings(_load_config())
    try:
        return _settings(GaiaConfig.save_keys(values))
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


class SpeechModel(BaseModel):
    """Whether the voice model is on this PC, so a first read can say it downloads."""

    downloaded: bool
    size_gb: Optional[float] = None


def _speech_model() -> SpeechModel:
    from gaia.audio.lemonade_tts import (
        LemonadeTTSClient,
        LemonadeTTSError,
        refuse_unless_speech_offered,
    )
    from gaia.installer.model_choice import download_size_gb

    refuse_unless_speech_offered()
    client = LemonadeTTSClient()
    entry = next((m for m in client.catalog() if m.get("id") == client.model), None)
    if entry is None:
        raise LemonadeTTSError(
            f"Lemonade at {client.base_url} has no voice model '{client.model}'. "
            "Update Lemonade Server, then try again."
        )
    return SpeechModel(
        downloaded=entry.get("downloaded") is True,
        size_gb=download_size_gb(client.model, entry.get("size")),
    )


@router.get("/api/speech/model", response_model=SpeechModel)
async def get_speech_model() -> SpeechModel:
    from gaia.audio.lemonade_tts import LemonadeTTSError, SpeechUnavailableError

    try:
        return await asyncio.to_thread(_speech_model)
    except ConnectionError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except SpeechUnavailableError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except LemonadeTTSError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


def _speak(text: str, voice: str, speed: int) -> bytes:
    from gaia.audio.lemonade_tts import LemonadeTTSClient, write_wav

    client = LemonadeTTSClient()
    client.ensure_model()
    samples, rate = client.synthesize(text, voice=voice, speed=speed / 100)
    buffer = io.BytesIO()
    write_wav(buffer, samples, rate)
    return buffer.getvalue()


@router.post(
    "/api/speech",
    response_class=Response,
    responses={200: {"content": {"audio/wav": {}}, "description": "The spoken text."}},
)
async def speak(body: SpeakRequest) -> Response:
    """Speak *text* as a 16-bit mono WAV, in the saved voice unless one is named."""
    from gaia.audio.lemonade_tts import (
        DEFAULT_VOICE,
        LemonadeTTSError,
        SpeechUnavailableError,
    )
    from gaia.llm.local_only import CloudDisabledError

    if not body.text.strip():
        raise HTTPException(status_code=422, detail="There is no text to read aloud.")
    config = _load_config()
    try:
        voice = check_read_aloud_voice(body.voice or config.read_aloud_voice)
        speed = check_read_aloud_speed(
            body.speed if body.speed is not None else config.read_aloud_speed
        )
    except GaiaConfigError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        audio = await asyncio.to_thread(
            _speak, body.text, voice or DEFAULT_VOICE, speed
        )
    except ConnectionError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except SpeechUnavailableError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except (LemonadeTTSError, CloudDisabledError) as e:
        logger.error("Read aloud failed: %s", e)
        raise HTTPException(status_code=502, detail=str(e)) from e
    return Response(content=audio, media_type="audio/wav")


def _dictate(pcm: bytes) -> str:
    """Short local dictation only. Never trigger a model download for a recording."""
    import tempfile
    import wave
    from pathlib import Path
    from urllib.parse import urlsplit

    from gaia.audio.lemonade_asr import LemonadeASRClient, LemonadeASRError

    try:
        client = LemonadeASRClient(timeout=30)
        if urlsplit(client.base_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise HTTPException(403, "Dictation requires a local speech server.")
        if client.model not in client.available_models():
            raise HTTPException(409, f"Download {client.model} to use local dictation.")
        with tempfile.TemporaryDirectory(prefix="gaia-speech-") as folder:
            path = Path(folder) / "command.wav"
            with wave.Wave_write(str(path)) as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", ""))
                writer.writeframes(pcm)
            return client.transcribe(path, language="en", require_timestamps=False).text
    except (LemonadeASRError, ConnectionError, OSError, ValueError) as exc:
        raise HTTPException(
            503, "Local speech recognition failed. Check Lemonade."
        ) from exc


_prepare_lock = threading.Lock()


def _prepare_spoken_reply(spoken_reply: bool = False) -> None:
    """Overlap local voice startup with the turn, after returning the transcript."""
    if not _prepare_lock.acquire(blocking=False):
        return
    try:
        # A single voice command requests playback independently of the
        # persistent "read every reply" preference.
        if not spoken_reply and not GaiaConfig.load().read_aloud_auto:
            return
        if speech_output_unproven_reason():
            return
        from gaia.audio.lemonade_tts import LemonadeTTSClient

        if LemonadeTTSClient(timeout=12).prepare_installed_voice():
            logger.info("Prepared the local voice after dictation")
    except (OSError, RuntimeError, ValueError, GaiaConfigError) as exc:
        # Playback has its own error reporting. A failed speculative load
        # must not invalidate an already transcribed recording.
        logger.warning("Voice preparation after dictation failed: %s", exc)
    finally:
        _prepare_lock.release()


@router.post("/api/speech/dictate")
async def dictate(
    request: Request, background_tasks: BackgroundTasks, spoken_reply: bool = False
) -> Dict[str, str]:
    """Accept up to one minute of 16 kHz mono signed little-endian PCM."""
    if request.headers.get("content-type") != "audio/pcm":
        raise HTTPException(415, "Expected raw PCM audio.")
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > 60 * 16000 * 2:
            raise HTTPException(413, "Dictation is limited to 60 seconds.")
        pcm.extend(chunk)
    if len(pcm) < 6400 or len(pcm) % 2:
        raise HTTPException(400, "Incomplete voice command.")
    text = await asyncio.to_thread(_dictate, bytes(pcm))
    if not text:
        raise HTTPException(422, "No speech detected.")
    background_tasks.add_task(_prepare_spoken_reply, spoken_reply)
    return {"text": text}
