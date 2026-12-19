# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Speech input never sends a chat or starts desktop control on its own."""

import wave
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.audio import lemonade_asr
from gaia.ui.routers import speech


@pytest.fixture
def post():
    app = FastAPI()
    app.include_router(speech.router)
    with TestClient(app) as client:
        yield lambda body: client.post(
            "/api/speech/dictate", content=body, headers={"Content-Type": "audio/pcm"}
        )


@pytest.mark.parametrize("size,status", [(0, 400), (6401, 400), (640002, 413)])
def test_invalid_audio(post, size, status):
    assert post(bytes(size)).status_code == status


def test_local_transcript_and_cleanup(monkeypatch, post):
    seen = []

    def transcribe(path, language, require_timestamps):
        assert language == "en" and not require_timestamps
        with wave.open(str(path), "rb") as reader:
            assert (
                reader.getframerate(),
                reader.getnchannels(),
                reader.getnframes(),
            ) == (16000, 1, 16000)
        seen.append(path)
        return SimpleNamespace(text="Open Calculator")

    model = SimpleNamespace(
        base_url="http://127.0.0.1:1234",
        model="asr",
        available_models=lambda: ["asr"],
        transcribe=transcribe,
    )
    monkeypatch.setattr(lemonade_asr, "LemonadeASRClient", lambda **kwargs: model)
    assert post(bytes(32000)).json() == {"text": "Open Calculator"}
    assert not seen[0].exists()
    model.available_models = lambda: []
    assert post(bytes(32000)).status_code == 409
    model.base_url = "https://example.org"
    assert post(bytes(32000)).status_code == 403
    assert len(seen) == 1
