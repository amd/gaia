# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Images, speech and transcription on a cloud provider the user added."""

import base64
import io
import json
import struct
import wave
import zlib
from unittest import mock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import config as config_mod
from gaia.audio import cloud_audio, lemonade_asr, lemonade_tts
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.llm import cloud_keys, cloud_media, local_only
from gaia.llm.cloud_media import CloudMediaError
from gaia.llm.local_only import CloudDisabledError

VENICE = {
    "id": "venice",
    "name": "Venice",
    "base_url": "https://api.venice.ai/api/v1",
    "auth_header_name": "Authorization",
    "auth_header_prefix": "Bearer ",
}
OTHER = {
    "id": "other",
    "name": "Other",
    "base_url": "https://api.example.com/v1",
    "auth_header_name": "X-Key",
    "auth_header_prefix": "",
}


def _write(doc):
    config_mod.GAIA_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_mod.GAIA_CONFIG_FILE.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def venice(monkeypatch):
    """Venice added with a key; cloud allowed."""
    _write({"cloud_providers": [VENICE, OTHER]})
    monkeypatch.setattr(
        cloud_keys, "recall_key", lambda p: "sk-test" if p == "venice" else None
    )
    monkeypatch.setattr(local_only, "cloud_blocked", lambda: False)


def _pick(**values):
    GaiaConfig.save_keys(values)


def _response(status=200, body=None, content=b"", headers=None):
    response = mock.Mock()
    response.status_code = status
    response.headers = headers or {}
    response.content = content
    response.json = mock.Mock(return_value=body)
    if body is None:
        response.json.side_effect = ValueError("not json")
    return response


def _png(width=64, height=64):
    raw = b"".join(
        b"\x00" + bytes(v for x in range(width) for v in (x * 4 % 256, y * 4 % 256, 90))
        for y in range(height)
    )

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


# --- choices and resolution -------------------------------------------------


def test_parse_choice_takes_provider_and_model():
    assert cloud_media.parse_choice("venice:openai/whisper-large-v3") == (
        "venice",
        "openai/whisper-large-v3",
    )
    with pytest.raises(ValueError, match="<provider>:<model>"):
        cloud_media.parse_choice("z-image-turbo")


def test_nothing_saved_runs_on_this_pc(venice):
    for feature in cloud_media.FEATURES:
        assert cloud_media.resolve(feature) is None


def test_resolve_returns_the_proven_model(venice):
    _pick(image_cloud_model="venice:z-image-turbo")
    choice = cloud_media.resolve(cloud_media.IMAGE)
    assert choice.provider_name == "Venice"
    assert choice.model.id == "z-image-turbo"
    assert choice.headers() == {"Authorization": "Bearer sk-test"}


def test_removed_provider_is_an_error_not_a_fallback(venice):
    _pick(speech_cloud_model="gone:tts-xai-v1")
    with pytest.raises(CloudMediaError, match="no longer an added provider"):
        cloud_media.resolve(cloud_media.SPEECH)


def test_untested_model_is_refused(venice):
    with pytest.raises(CloudMediaError, match="hasn't tested"):
        cloud_media.resolve(cloud_media.IMAGE, "venice:hunyuan-image-v3")
    # The same model on a provider GAIA never measured is refused too.
    with pytest.raises(CloudMediaError, match="hasn't tested"):
        cloud_media.resolve(cloud_media.IMAGE, "other:z-image-turbo")


def test_local_only_refuses_a_saved_cloud_choice(venice, monkeypatch):
    _pick(transcription_cloud_model="venice:openai/whisper-large-v3")
    monkeypatch.setattr(local_only, "cloud_blocked", lambda: True)
    with pytest.raises(CloudDisabledError):
        cloud_media.resolve(cloud_media.TRANSCRIPTION)
    assert cloud_media.choices(cloud_media.TRANSCRIPTION) == []


def test_choices_list_only_proven_models_on_added_providers(venice):
    speech = cloud_media.choices(cloud_media.SPEECH)
    assert [c["value"] for c in speech] == ["venice:tts-xai-v1", "venice:tts-kokoro"]
    assert all(c["has_key"] for c in speech)
    assert "eve" in speech[0]["voices"]
    assert [c["value"] for c in cloud_media.choices(cloud_media.TRANSCRIPTION)] == [
        "venice:openai/whisper-large-v3"
    ]


def test_missing_key_names_the_fix(venice, monkeypatch):
    monkeypatch.setattr(cloud_keys, "recall_key", lambda p: None)
    choice = cloud_media.resolve(cloud_media.IMAGE, "venice:z-image-turbo")
    with pytest.raises(CloudMediaError, match="no API key for Venice"):
        choice.headers()


@pytest.mark.parametrize(
    "status,match",
    [
        (401, "refused GAIA's API key"),
        (402, "out of credit"),
        (404, "no longer offers"),
        (429, "rate-limiting"),
        (500, "returned 500 for image: boom"),
    ],
)
def test_http_errors_say_what_to_do(venice, status, match):
    choice = cloud_media.resolve(cloud_media.IMAGE, "venice:z-image-turbo")
    response = _response(status, {"error": {"message": "boom"}})
    with pytest.raises(CloudMediaError, match=match):
        cloud_media.raise_for_status(choice, response, "image")


# --- images -------------------------------------------------------------------


def test_generate_image_request_shape(venice):
    choice = cloud_media.resolve(cloud_media.IMAGE, "venice:z-image-turbo")
    png = _png()
    reply = _response(body={"data": [{"b64_json": base64.b64encode(png).decode()}]})
    with mock.patch("gaia.llm.cloud_media.requests.post", return_value=reply) as post:
        assert cloud_media.generate_image(choice, "a red apple", "1536x1024") == png
    url = post.call_args.args[0]
    kwargs = post.call_args.kwargs
    assert url == "https://api.venice.ai/api/v1/images/generations"
    assert kwargs["headers"] == {"Authorization": "Bearer sk-test"}
    assert kwargs["allow_redirects"] is False
    assert kwargs["json"] == {
        "model": "z-image-turbo",
        "prompt": "a red apple",
        "n": 1,
        "size": "1536x1024",
        "response_format": "b64_json",
        "output_format": "png",
    }


def test_generate_image_refuses_an_unoffered_size(venice):
    choice = cloud_media.resolve(cloud_media.IMAGE, "venice:z-image-turbo")
    with mock.patch("gaia.llm.cloud_media.requests.post") as post:
        with pytest.raises(CloudMediaError, match="not 640x480"):
            cloud_media.generate_image(choice, "x", "640x480")
    post.assert_not_called()


def test_blurred_image_is_not_saved(venice):
    choice = cloud_media.resolve(cloud_media.IMAGE, "venice:z-image-turbo")
    reply = _response(
        body={"data": [{"b64_json": base64.b64encode(_png()).decode()}]},
        headers={"x-venice-is-blurred": "true"},
    )
    with mock.patch("gaia.llm.cloud_media.requests.post", return_value=reply):
        with pytest.raises(CloudMediaError, match="blurred"):
            cloud_media.generate_image(choice, "x", "1024x1024")


def _sd_agent(tmp_path):
    from gaia.sd.mixin import SDToolsMixin

    class Agent(SDToolsMixin):
        pass

    agent = Agent()
    agent.init_sd(output_dir=str(tmp_path), follow_user_settings=True)
    return agent


def test_image_tool_uses_the_cloud_choice(venice, tmp_path):
    _pick(image_cloud_model="venice:z-image-turbo", image_cloud_size="1024x1536")
    agent = _sd_agent(tmp_path)
    agent.sd_client = mock.Mock()
    png = _png()
    with mock.patch(
        "gaia.llm.cloud_media.generate_image", return_value=png
    ) as generate:
        result = agent._generate_image("a lighthouse")
    assert result["status"] == "success", result
    assert result["provider"] == "Venice"
    assert generate.call_args.args[1:] == ("a lighthouse", "1024x1536")
    assert open(result["image_path"], "rb").read() == png
    agent.sd_client.load_model.assert_not_called()


def test_image_tool_reports_a_cloud_failure_without_falling_back(venice, tmp_path):
    _pick(image_cloud_model="venice:z-image-turbo")
    agent = _sd_agent(tmp_path)
    agent.sd_client = mock.Mock()
    with mock.patch(
        "gaia.llm.cloud_media.generate_image",
        side_effect=CloudMediaError("Venice is rate-limiting requests (429)."),
    ):
        result = agent._generate_image("a lighthouse")
    assert result == {
        "status": "error",
        "error": "Venice is rate-limiting requests (429).",
    }
    agent.sd_client.load_model.assert_not_called()
    agent.sd_client.generate_image.assert_not_called()


def test_image_tool_under_local_only_refuses(venice, tmp_path, monkeypatch):
    _pick(image_cloud_model="venice:z-image-turbo")
    monkeypatch.setattr(local_only, "cloud_blocked", lambda: True)
    agent = _sd_agent(tmp_path)
    agent.sd_client = mock.Mock()
    result = agent._generate_image("a lighthouse")
    assert result["status"] == "error"
    assert "Local only" in result["error"]
    agent.sd_client.generate_image.assert_not_called()


def test_naming_another_model_stays_local(venice, tmp_path):
    _pick(image_cloud_model="venice:z-image-turbo")
    agent = _sd_agent(tmp_path)
    assert agent._cloud_image_choice("SDXL-Turbo") is None
    assert agent._cloud_image_choice(None).model.id == "z-image-turbo"


# --- speech -------------------------------------------------------------------


def test_speech_client_is_local_until_a_cloud_voice_is_chosen(venice):
    assert type(cloud_audio.speech_client()) is lemonade_tts.LemonadeTTSClient
    _pick(speech_cloud_model="venice:tts-xai-v1", speech_cloud_voice="ara")
    client = cloud_audio.speech_client()
    assert isinstance(client, cloud_audio.CloudTTSClient)
    assert cloud_audio.voice_for(client, "af_bella") == "ara"


def test_cloud_speech_request_and_pcm_decode(venice):
    _pick(speech_cloud_model="venice:tts-kokoro")
    client = cloud_audio.speech_client()
    pcm = (np.sin(np.arange(24000 * 2) / 10) * 12000).astype("<i2").tobytes()
    reply = _response(content=pcm, headers={"Content-Type": "audio/pcm"})
    with mock.patch("gaia.llm.cloud_media.requests.post", return_value=reply) as post:
        samples, rate = client.synthesize("Hi there.", voice="af_bella", speed=1.25)
    assert rate == 24000
    assert len(samples) == 48000
    assert post.call_args.args[0] == "https://api.venice.ai/api/v1/audio/speech"
    assert post.call_args.kwargs["json"] == {
        "model": "tts-kokoro",
        "input": "Hi there.",
        "voice": "af_bella",
        "speed": 1.25,
        "response_format": "pcm",
    }


def test_cloud_speech_refuses_unexpected_audio(venice):
    _pick(speech_cloud_model="venice:tts-xai-v1")
    client = cloud_audio.speech_client()
    reply = _response(content=b"\x00\x00", headers={"Content-Type": "text/html"})
    with mock.patch("gaia.llm.cloud_media.requests.post", return_value=reply):
        with pytest.raises(lemonade_tts.LemonadeTTSError, match="expected audio/pcm"):
            client.synthesize("Hi there.")


def test_saved_voice_from_another_model_is_refused(venice):
    _pick(speech_cloud_model="venice:tts-xai-v1", speech_cloud_voice="af_bella")
    with pytest.raises(lemonade_tts.LemonadeTTSError, match="not a xAI voice"):
        cloud_audio.speech_client()


# --- transcription ------------------------------------------------------------


def _wav(path, seconds=1.0):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


def test_transcription_client_choice(venice):
    assert type(cloud_audio.transcription_client()) is lemonade_asr.LemonadeASRClient
    _pick(transcription_cloud_model="venice:openai/whisper-large-v3")
    assert isinstance(cloud_audio.transcription_client(), cloud_audio.CloudASRClient)
    # A local model named by the caller stays local.
    named = cloud_audio.transcription_client("Whisper-Base")
    assert type(named) is lemonade_asr.LemonadeASRClient


def test_cloud_transcription_maps_segment_timestamps(venice, tmp_path):
    _pick(transcription_cloud_model="venice:openai/whisper-large-v3")
    client = cloud_audio.transcription_client()
    body = {
        "text": "Hello there. General Kenobi.",
        "duration": 4.2,
        "timestamps": {
            "segment": [
                {"text": "Hello there.", "start": 0.0, "end": 1.5},
                {"text": "General Kenobi.", "start": 2.0, "end": 4.0},
            ]
        },
    }
    with mock.patch(
        "gaia.llm.cloud_media.requests.post", return_value=_response(body=body)
    ) as post:
        transcript = client.transcribe(_wav(tmp_path / "a.wav"), language="en")
    assert [(s.start, s.end, s.text) for s in transcript.segments] == [
        (0.0, 1.5, "Hello there."),
        (2.0, 4.0, "General Kenobi."),
    ]
    assert transcript.duration == 4.2
    # No word confidence is invented for a provider that reports none.
    assert transcript.words == []
    assert transcript.model == "openai/whisper-large-v3"
    kwargs = post.call_args.kwargs
    assert post.call_args.args[0] == (
        "https://api.venice.ai/api/v1/audio/transcriptions"
    )
    assert kwargs["data"] == {
        "model": "openai/whisper-large-v3",
        "response_format": "json",
        "timestamps": "true",
        "language": "en",
    }
    assert "file" in kwargs["files"]


def test_cloud_transcription_without_timestamps_fails_loudly(venice, tmp_path):
    _pick(transcription_cloud_model="venice:openai/whisper-large-v3")
    client = cloud_audio.transcription_client()
    with mock.patch(
        "gaia.llm.cloud_media.requests.post",
        return_value=_response(body={"text": "hello"}),
    ):
        with pytest.raises(lemonade_asr.LemonadeASRError, match="without segment"):
            client.transcribe(_wav(tmp_path / "a.wav"))


def test_cloud_transcription_can_be_stopped(venice, tmp_path):
    _pick(transcription_cloud_model="venice:openai/whisper-large-v3")
    client = cloud_audio.transcription_client()
    body = {
        "text": "x",
        "timestamps": {"segment": [{"text": "x", "start": 0, "end": 1}]},
    }
    with (
        mock.patch(
            "gaia.audio.cloud_audio.run_cancellable", side_effect=lambda fn: fn()
        ) as cancellable,
        mock.patch(
            "gaia.llm.cloud_media.requests.post", return_value=_response(body=body)
        ),
    ):
        client.transcribe(_wav(tmp_path / "a.wav"))
    cancellable.assert_called_once()


def test_malformed_saved_choice_is_a_clear_error(venice):
    doc = json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))
    _write({**doc, "image_cloud_model": "venice"})
    with pytest.raises(CloudMediaError, match="Choose again in Settings"):
        cloud_media.resolve(cloud_media.IMAGE)


def test_list_sd_models_names_the_cloud_default(venice, tmp_path):
    _pick(image_cloud_model="venice:z-image-turbo")
    agent = _sd_agent(tmp_path)
    agent.sd_client = mock.Mock()
    agent.sd_client.list_sd_models.return_value = [{"id": "SDXL-Turbo"}]
    from gaia.agents.base.tools import _TOOL_REGISTRY

    listed = _TOOL_REGISTRY["list_sd_models"]["function"]()
    assert listed["default_model"] == "z-image-turbo"
    assert listed["models"][0]["provider"] == "Venice"


def test_failed_cloud_image_save_is_an_error(venice, tmp_path):
    _pick(image_cloud_model="venice:z-image-turbo")
    agent = _sd_agent(tmp_path)
    with (
        mock.patch("gaia.llm.cloud_media.generate_image", return_value=_png()),
        mock.patch.object(agent, "_save_image", side_effect=OSError("disk full")),
    ):
        result = agent._generate_image("a lighthouse")
    assert result["status"] == "error"
    assert "disk full" in result["error"]


def test_cloud_transcription_splits_long_recordings(venice):
    assert cloud_audio.CloudASRClient.max_chunk_seconds == 600


# --- config -------------------------------------------------------------------


@pytest.mark.parametrize(
    "key,value,expected",
    [
        ("image_cloud_model", " venice:z-image-turbo ", "venice:z-image-turbo"),
        ("image_cloud_model", "", None),
        ("image_cloud_size", "1536x1024", "1536x1024"),
        ("speech_cloud_voice", "af_bella", "af_bella"),
    ],
)
def test_config_accepts_cloud_settings(key, value, expected):
    assert GaiaConfig._coerce(key, value) == expected


@pytest.mark.parametrize(
    "key,value",
    [
        ("transcription_cloud_model", "whisper"),
        ("image_cloud_size", "huge"),
        ("speech_cloud_voice", "eve; rm"),
    ],
)
def test_config_refuses_bad_cloud_settings(key, value):
    with pytest.raises(GaiaConfigError):
        GaiaConfig._coerce(key, value)


# --- settings API ---------------------------------------------------------------


@pytest.fixture
def api():
    from gaia.ui.routers.cloud_media import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_settings_lists_choices_and_saves_a_pick(venice, api):
    got = api.get("/api/cloud-media/settings").json()
    assert got["blocked"] is False
    assert got["image"]["value"] is None
    assert [c["value"] for c in got["image"]["choices"]] == ["venice:z-image-turbo"]

    saved = api.put(
        "/api/cloud-media/settings",
        json={"feature": "speech", "value": "venice:tts-xai-v1", "voice": "rex"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["speech"]["value"] == "venice:tts-xai-v1"
    assert GaiaConfig.load().speech_cloud_voice == "rex"

    # Switching to a model without that voice drops it back to the default.
    api.put(
        "/api/cloud-media/settings",
        json={"feature": "speech", "value": "venice:tts-kokoro"},
    )
    assert GaiaConfig.load().speech_cloud_voice is None

    back = api.put("/api/cloud-media/settings", json={"feature": "speech", "value": ""})
    assert back.json()["speech"]["value"] is None


def test_settings_refuse_bad_picks(venice, api):
    bad_voice = api.put(
        "/api/cloud-media/settings",
        json={"feature": "speech", "value": "venice:tts-xai-v1", "voice": "af_bella"},
    )
    assert bad_voice.status_code == 422
    untested = api.put(
        "/api/cloud-media/settings",
        json={"feature": "image", "value": "venice:hunyuan-image-v3"},
    )
    assert untested.status_code == 422
    assert GaiaConfig.load().image_cloud_model is None


def test_settings_under_local_only(venice, api, monkeypatch):
    _pick(image_cloud_model="venice:z-image-turbo")
    monkeypatch.setattr(local_only, "cloud_blocked", lambda: True)
    got = api.get("/api/cloud-media/settings").json()
    assert got["blocked"] is True
    assert got["image"]["value"] == "venice:z-image-turbo"
    assert got["image"]["choices"] == []
    assert "Local only" in got["image"]["problem"]
    refused = api.put(
        "/api/cloud-media/settings",
        json={"feature": "transcription", "value": "venice:openai/whisper-large-v3"},
    )
    assert refused.status_code == 409


def test_read_aloud_route_uses_the_cloud_voice(venice):
    from gaia.ui.routers.speech import router

    _pick(speech_cloud_model="venice:tts-xai-v1")
    app = FastAPI()
    app.include_router(router)
    pcm = (np.ones(24000) * 1000).astype("<i2").tobytes()
    reply = _response(content=pcm, headers={"Content-Type": "audio/pcm"})
    with mock.patch("gaia.llm.cloud_media.requests.post", return_value=reply) as post:
        got = TestClient(app).post("/api/speech", json={"text": "Hi."})
    assert got.status_code == 200, got.text
    assert post.call_args.kwargs["json"]["voice"] == "eve"
    with wave.open(io.BytesIO(got.content)) as handle:
        assert handle.getframerate() == 24000
    model = TestClient(app).get("/api/speech/model").json()
    assert model["downloaded"] is True
