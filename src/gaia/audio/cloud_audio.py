# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Speech and transcription on a cloud provider the user picked in Settings.

The clients here stand in for :class:`LemonadeTTSClient` and
:class:`LemonadeASRClient`, so read-aloud, dictation, ``text_to_speech`` and
``transcribe_media`` keep one code path; only the request goes elsewhere. Use
:func:`speech_client` and :func:`transcription_client`, which return the local
client unless the user chose a cloud model for that feature.
"""

from __future__ import annotations

import contextlib
from typing import Any, Callable, Dict, List, Optional

import requests

from gaia.audio.lemonade_asr import (
    DEFAULT_ASR_MODEL,
    LemonadeASRClient,
    LemonadeASRError,
    NpuPart,
)
from gaia.audio.lemonade_tts import (
    DEFAULT_TTS_MODEL,
    LemonadeTTSClient,
    LemonadeTTSError,
)
from gaia.llm import cloud_media
from gaia.llm.cloud_media import CloudChoice
from gaia.tool_cancellation import run_cancellable

#: One request carries at most this much audio: 10 minutes of 16 kHz mono WAV
#: is ~19 MB, under the 25 MB upload limit OpenAI-style APIs share.
CLOUD_CHUNK_SECONDS = 10 * 60

TRANSCRIBE_TIMEOUT = 600


class CloudTTSClient(LemonadeTTSClient):
    """Speech from the provider's ``/audio/speech``, in the voice chosen in Settings."""

    def __init__(self, choice: CloudChoice, voice: Optional[str] = None):
        super().__init__(model=choice.model.id, timeout=cloud_media.REQUEST_TIMEOUT)
        self.choice = choice
        self.base_url = choice.base_url
        voice = voice or choice.model.default_voice
        if voice not in choice.model.voices:
            raise LemonadeTTSError(
                f"{voice!r} is not a {choice.model.label} voice on "
                f"{choice.provider_name}. Choose a voice in Settings › Voice."
            )
        self.voice = voice

    def ensure_model(self, say: Optional[Callable[[str], None]] = None) -> None:
        self.choice.headers()

    def check_model_available(self) -> None:
        self.choice.headers()

    def _speech_response(
        self, text: str, voice: str, speed: float, response_format: str
    ) -> requests.Response:
        if not text or not text.strip():
            raise ValueError("text to speak must not be empty.")
        return cloud_media.post(
            self.choice,
            "/audio/speech",
            "speech",
            error_cls=LemonadeTTSError,
            json={
                "model": self.choice.model.id,
                "input": text,
                "voice": self.voice,
                "speed": speed,
                "response_format": response_format,
            },
        )

    def _pcm_rate(self, content_type: str) -> int:
        if not content_type.lower().startswith(("audio/pcm", "audio/l16")):
            raise LemonadeTTSError(
                f"{self.choice.provider_name} returned "
                f"'{content_type or 'no content type'}' for raw speech; expected "
                "audio/pcm. Try again, or choose This PC in Settings › Voice."
            )
        return self.choice.model.pcm_rate


class CloudASRClient(LemonadeASRClient):
    """Transcription from the provider's ``/audio/transcriptions``, with timestamps."""

    max_chunk_seconds = CLOUD_CHUNK_SECONDS

    def __init__(self, choice: CloudChoice):
        super().__init__(model=choice.model.id, timeout=TRANSCRIBE_TIMEOUT)
        self.choice = choice
        self.base_url = choice.base_url

    def available_models(self) -> List[str]:
        return [self.choice.model.id]

    def ensure_model(
        self,
        say: Optional[Callable[[str], None]] = None,
        on_percent: Optional[Callable[[int], None]] = None,
    ) -> bool:
        self.choice.headers()
        return False

    def is_loaded(self) -> bool:
        return True

    def load(self) -> None:
        return None

    def npu_part(self) -> Optional[NpuPart]:
        return None

    def _refuse_unless_local(self) -> None:
        from gaia.llm.local_only import assert_provider_permitted

        assert_provider_permitted(self.choice.provider)

    @contextlib.contextmanager
    def _slot_lease(self):
        # No local model slot to share.
        yield None

    def _post_multipart(self, url: str, files: Dict, data: Dict) -> Dict[str, Any]:
        form = {
            "model": self.choice.model.id,
            "response_format": "json",
            "timestamps": "true",
        }
        if data.get("language"):
            form["language"] = data["language"]
        # One chunk can run for minutes; Stop must not wait for it.
        response = run_cancellable(
            lambda: cloud_media.post(
                self.choice,
                "/audio/transcriptions",
                "transcription",
                timeout=self.timeout,
                error_cls=LemonadeASRError,
                files=files,
                data=form,
            )
        )
        try:
            payload = response.json()
        except ValueError as e:
            raise LemonadeASRError(
                f"{self.choice.provider_name} answered the transcription request "
                "with something other than JSON. Try again."
            ) from e
        return _as_verbose_json(payload, self.choice)


def _as_verbose_json(payload: Any, choice: CloudChoice) -> Dict[str, Any]:
    """The provider's ``timestamps`` reply in the verbose_json shape GAIA parses."""
    stamps = payload.get("timestamps") if isinstance(payload, dict) else None
    segments = stamps.get("segment") if isinstance(stamps, dict) else None
    if not isinstance(segments, list):
        raise LemonadeASRError(
            f"{choice.provider_name} returned a transcript without segment "
            f"timestamps from {choice.model.id}, which GAIA needs for timed "
            "transcripts and subtitles. Choose This PC in Settings › Voice."
        )
    # No words: the provider gives no word confidence, and GAIA won't invent one.
    out_segments = [
        {
            "start": float(raw.get("start", 0.0)),
            "end": float(raw.get("end", 0.0)),
            "text": str(raw.get("text", "")),
        }
        for raw in segments
        if isinstance(raw, dict)
    ]
    return {
        "text": str(payload.get("text") or ""),
        "duration": float(payload.get("duration") or 0.0),
        "language": str(payload.get("language") or ""),
        "segments": out_segments,
    }


def voice_for(client: LemonadeTTSClient, voice: str) -> str:
    """The voice *client* speaks in: the cloud voice chosen in Settings, else *voice*.

    Kokoro voice ids name this PC's voices, so a cloud client uses its own.
    """
    return client.voice if isinstance(client, CloudTTSClient) else voice


def speech_client(
    base_url: Optional[str] = None, model: str = DEFAULT_TTS_MODEL
) -> LemonadeTTSClient:
    """The client for the saved speech choice: this PC's Kokoro, or a cloud voice.

    Raises:
        CloudDisabledError: A cloud voice is chosen and Local only is on.
        CloudMediaError: The chosen provider or model is no longer usable.
    """
    from gaia.audio import lemonade_tts
    from gaia.config import GaiaConfig

    choice = cloud_media.resolve(cloud_media.SPEECH)
    if choice is None:
        return lemonade_tts.LemonadeTTSClient(base_url=base_url, model=model)
    return CloudTTSClient(choice, GaiaConfig.load().speech_cloud_voice)


def transcription_client(model: Optional[str] = None) -> LemonadeASRClient:
    """The client for the saved transcription choice, unless *model* names a local one.

    Raises:
        CloudDisabledError: A cloud model is chosen and Local only is on.
        CloudMediaError: The chosen provider or model is no longer usable.
    """
    from gaia.audio import lemonade_asr

    if model and model != DEFAULT_ASR_MODEL:
        return lemonade_asr.LemonadeASRClient(model=model)
    choice = cloud_media.resolve(cloud_media.TRANSCRIPTION)
    if choice is None:
        return lemonade_asr.LemonadeASRClient(model=model or DEFAULT_ASR_MODEL)
    return CloudASRClient(choice)
