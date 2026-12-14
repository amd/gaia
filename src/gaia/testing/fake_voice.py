# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A scripted stand-in for :class:`gaia.voice.session.VoiceSession`.

It needs no Lemonade, so a phone's native voice engine can be checked end to
end against a throwaway backend (``python -m gaia.testing.dev_backend
--fake-voice``): the pinned TLS socket, the bearer on the upgrade, mic framing,
speech playback, ``playback`` on/off and a clean ``stop``.

The script: ``ready`` at start; then, every :data:`HEARD_SECONDS` of mic audio,
``speech_started``, ``speech_stopped`` and ``final`` with :data:`HEARD_TEXT`;
in voice mode that is followed by ``speaking``, :data:`REPLY_SECONDS` of a
440 Hz tone as 24 kHz PCM16 in 100 ms frames, and ``speaking_done``.
"""

from __future__ import annotations

import math
from typing import Callable, List, Optional, Tuple

from gaia.logger import get_logger
from gaia.voice.audio import ASR_RATE, TTS_RATE
from gaia.voice.session import AudioSink, EventSink, VoiceOptions

log = get_logger(__name__)

HEARD_TEXT = "hello from the phone"
HEARD_SECONDS = 1.0
REPLY_SECONDS = 1.0
TONE_HZ = 440.0
FRAME_BYTES = TTS_RATE // 10 * 2


def tone(seconds: float = REPLY_SECONDS, hz: float = TONE_HZ) -> bytes:
    """A sine at half scale as PCM16 LE mono at 24 kHz."""
    count = int(TTS_RATE * seconds)
    return b"".join(
        int(16383 * math.sin(2 * math.pi * hz * i / TTS_RATE)).to_bytes(
            2, "little", signed=True
        )
        for i in range(count)
    )


class FakeVoiceSession:
    """Speaks the voice socket's protocol from a fixed script; see the module doc."""

    def __init__(
        self,
        target,
        options: VoiceOptions,
        *,
        emit: EventSink,
        sink: Optional[AudioSink],
        synthesizer=None,
        catalog: Optional[Callable[[], List[dict]]] = None,
        listener_factory=None,
        voice_settings: Optional[Callable[[], Tuple[str, float, bool]]] = None,
    ):
        del target, synthesizer, catalog, listener_factory, voice_settings
        self.options = options
        self._emit = emit
        self._sink = sink
        self._heard_bytes = 0
        self._in_speech = False
        self.expecting_answer = False
        #: Every ``playback`` the client sent, in order, for a smoke test to check.
        self.playback_log: List[bool] = []
        #: Mic frame sizes received, for a smoke test to check the framing.
        self.frame_sizes: List[int] = []
        self.commands: List[str] = []

    @property
    def speaks(self) -> bool:
        return self.options.purpose == "voice" and self.options.speak

    async def start(self) -> None:
        await self._emit(
            {
                "type": "ready",
                "purpose": self.options.purpose,
                "asr_model": "fake",
                "speech": self.speaks,
            }
        )

    async def close(self) -> None:
        log.info(
            "fake voice session closed: %d mic frames %s, playback %s, commands %s",
            len(self.frame_sizes),
            sorted(set(self.frame_sizes)),
            self.playback_log,
            self.commands,
        )

    async def feed_mic(self, frame: bytes) -> None:
        self.frame_sizes.append(len(frame))
        if not self._in_speech:
            self._in_speech = True
            await self._emit({"type": "speech_started"})
        self._heard_bytes += len(frame)
        if self._heard_bytes >= int(ASR_RATE * HEARD_SECONDS) * 2:
            await self._heard()

    async def commit(self) -> None:
        self.commands.append("commit")
        if self._in_speech:
            await self._heard()

    async def speak(self, text: str, kind: str = "spoken") -> None:
        self.commands.append(f"speak:{kind}")
        await self._emit({"type": "spoken_piece", "kind": kind, "text": text})

    async def speak_end(self) -> None:
        self.commands.append("speak_end")

    async def interrupt(self) -> None:
        self.commands.append("interrupt")
        if self._sink is not None:
            await self._sink.flush()

    def playback(self, on: bool) -> None:
        self.playback_log.append(on)

    async def _heard(self) -> None:
        self._heard_bytes = 0
        self._in_speech = False
        await self._emit({"type": "speech_stopped"})
        await self._emit({"type": "final", "text": HEARD_TEXT})
        if not self.speaks or self._sink is None:
            return
        await self._emit({"type": "speaking", "kind": "spoken"})
        pcm = tone()
        for start in range(0, len(pcm), FRAME_BYTES):
            await self._sink.write(pcm[start : start + FRAME_BYTES])
        await self._emit({"type": "speaking_done"})


def install() -> None:
    """Make the Agent UI's voice route open fake sessions; for a throwaway backend only."""
    import gaia.voice.session as session

    session.VoiceSession = FakeVoiceSession  # type: ignore[misc,assignment]
    log.warning("Voice sessions are FAKE in this backend: no speech recognition or TTS")
