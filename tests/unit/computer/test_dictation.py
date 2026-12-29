# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Speech input never sends a chat or starts desktop control on its own."""

import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.audio import lemonade_asr, lemonade_tts
from gaia.ui.routers import speech


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setattr(
        speech.GaiaConfig, "load", lambda: SimpleNamespace(read_aloud_auto=False)
    )
    app = FastAPI()
    app.include_router(speech.router)
    with TestClient(app) as client:
        yield lambda body: client.post(
            "/api/speech/dictate", content=body, headers={"Content-Type": "audio/pcm"}
        )


@pytest.mark.parametrize("size,status", [(0, 400), (6401, 400), (1920002, 413)])
def test_invalid_audio(post, size, status):
    assert post(bytes(size)).status_code == status


def test_full_minute_keeps_final_instruction(monkeypatch, post):
    transcribe = Mock(return_value="Don't book anything.")
    monkeypatch.setattr(speech, "_dictate", transcribe)
    pcm = bytes(60 * 16000 * 2 - 2) + b"\x01\x02"
    assert post(pcm).json() == {"text": "Don't book anything."}
    transcribe.assert_called_once_with(pcm)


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


def test_dictation_prepares_only_enabled_replies(monkeypatch, post, caplog):
    monkeypatch.setattr(speech, "_dictate", lambda pcm: "Find the grid")
    monkeypatch.setattr(speech, "speech_output_unproven_reason", lambda: None)
    voice = Mock()
    monkeypatch.setattr(lemonade_tts, "LemonadeTTSClient", lambda **kwargs: voice)
    assert post(bytes(6400)).status_code == 200
    voice.prepare_installed_voice.assert_not_called()
    monkeypatch.setattr(
        speech.GaiaConfig, "load", lambda: SimpleNamespace(read_aloud_auto=True)
    )
    with speech._prepare_lock:
        assert post(bytes(6400)).status_code == 200
    voice.prepare_installed_voice.assert_not_called()
    voice.prepare_installed_voice.side_effect = ConnectionError("unavailable")
    assert post(bytes(6400)).json() == {"text": "Find the grid"}
    assert "Voice preparation after dictation failed" in caplog.text
    voice.prepare_installed_voice.side_effect = None
    assert post(bytes(6400)).status_code == 200
    assert voice.prepare_installed_voice.call_count == 2
    monkeypatch.setattr(speech, "_dictate", lambda pcm: "")
    assert post(bytes(6400)).status_code == 422
    assert voice.prepare_installed_voice.call_count == 2


def test_single_spoken_reply_does_not_require_auto_read(monkeypatch):
    app = FastAPI()
    app.include_router(speech.router)
    monkeypatch.setattr(speech, "_dictate", lambda pcm: "Show the timer")
    monkeypatch.setattr(speech, "speech_output_unproven_reason", lambda: None)
    settings = SimpleNamespace(read_aloud_auto=False)
    monkeypatch.setattr(speech.GaiaConfig, "load", lambda: settings)
    voice = Mock()
    monkeypatch.setattr(lemonade_tts, "LemonadeTTSClient", lambda **kwargs: voice)
    with TestClient(app) as client:
        for query in ("?spoken_reply=true", "", "?spoken_reply=false"):
            reply = client.post(
                "/api/speech/dictate" + query,
                content=bytes(6400),
                headers={"Content-Type": "audio/pcm"},
            )
            assert reply.json() == {"text": "Show the timer"}
            voice.prepare_installed_voice.assert_called_once_with()
            assert settings.read_aloud_auto is False


def test_voice_preparation_uses_only_installed_local_kokoro(monkeypatch):
    monkeypatch.setattr(lemonade_tts, "refuse_unless_speech_offered", lambda: None)
    client = lemonade_tts.LemonadeTTSClient(
        base_url="http://127.0.0.1:1234/v1", timeout=12
    )
    health = {
        "max_models": {"tts": 1},
        "all_models_loaded": [{"type": "transcription"}],
    }
    entry = {
        "id": client.model,
        "recipe": "kokoro",
        "downloaded": True,
        "labels": ["tts"],
    }
    check = Mock(return_value=health)
    load = Mock()
    local = Mock()
    monkeypatch.setattr(client, "_get_json", check)
    monkeypatch.setattr(client, "_post_json", load)
    monkeypatch.setattr(client, "_refuse_unless_local", local)
    monkeypatch.setattr(client, "catalog", lambda: [entry])
    base = client.base_url
    client.base_url = "https://example.org"
    assert not client.prepare_installed_voice()
    check.assert_not_called()
    client.base_url = base
    for limits in (None, 1, {}, {"tts": 0}, {"tts": True}):
        check.return_value = dict(health, max_models=limits)
        assert not client.prepare_installed_voice()
    for loaded in (None, [{}], [{"type": "tts"}]):
        check.return_value = dict(health, all_models_loaded=loaded)
        assert not client.prepare_installed_voice()
    check.return_value = health
    for field, value in (("downloaded", False), ("recipe", "cloud"), ("labels", [])):
        original = entry[field]
        entry[field] = value
        assert not client.prepare_installed_voice()
        entry[field] = original
    load.assert_not_called()
    assert client.prepare_installed_voice()
    local.assert_called_once()
    load.assert_called_once_with(
        f"{base}/load",
        {"model_name": client.model},
        what="voice preparation",
        timeout=12,
    )
