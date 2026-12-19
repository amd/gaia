# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Terminal microphone protocol without accessing audio hardware."""

import io
import json
import threading
import wave
from types import SimpleNamespace

import pytest

from gaia.audio import dictation_worker as worker


class Input:
    def __init__(self, overflow=False):
        self.overflow = overflow
        self.slow = True
        self.ready = threading.Event()
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def read(self, frames):
        self.ready.set()
        if self.slow:
            threading.Event().wait(0.001)
        return bytes(frames * 2), self.overflow


@pytest.mark.parametrize("stop", [b"s", b"", b"c"])
def test_explicit_stop_only(stop, capsys):
    audio = Input()

    def finish():
        assert audio.ready.wait(2)
        return stop

    if stop == b"s":
        assert worker._record(audio, finish)
    else:
        with pytest.raises(ValueError, match="cancelled"):
            worker._record(audio, finish)
    assert audio.closed
    assert json.loads(capsys.readouterr().out) == {"listening": True}


def test_dropped_audio_and_limit():
    for overflow, message in [(True, "dropped"), (False, "60 seconds")]:
        stream = Input(overflow)
        stream.slow = False
        done = threading.Event()
        try:
            with pytest.raises(ValueError, match=message):
                worker._record(stream, lambda: done.wait(5))
        finally:
            done.set()
        assert stream.closed


@pytest.mark.parametrize(
    "rate,frames", [(16000, 16000), (48000, 48000), (16000, 500), (16000, 960001)]
)
def test_wav_to_local_draft(rate, frames, tmp_path, monkeypatch, capsys):
    path = tmp_path / "recording.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(bytes(frames * 2))
    request = json.dumps({"wav": str(path)}).encode()
    monkeypatch.setattr(
        worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(request))
    )

    def recognize(pcm):
        assert rate == frames == 16000 and len(pcm) == 32000
        return "Compare fares"

    monkeypatch.setattr("gaia.ui.routers.speech._dictate", recognize)
    assert worker.serve() == 0
    result = json.loads(capsys.readouterr().out)
    if rate == frames == 16000:
        assert result == {"text": "Compare fares"}
    else:
        assert "error" in result
