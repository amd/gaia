# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Test step: every chosen model runs for real, not just downloads."""

import base64
import struct
import threading
import wave
import zlib
from unittest.mock import MagicMock, patch

import pytest
import requests

from gaia.installer import init_command, model_choice
from gaia.installer.init_command import (
    ChatModelChoice,
    CheckTimedOut,
    InitCommand,
    InitEvents,
    MemoryShortfall,
    WindowTooSmall,
    WrongAnswer,
    _solid_red_png,
    _test_limit_s,
    _tone_wav,
)
from gaia.llm.lemonade_client import (
    InsufficientMemoryError as LemonadeInsufficientMemory,
)
from gaia.llm.lemonade_client import (
    LemonadeClientError,
    LemonadeUnresponsiveError,
)
from gaia.llm.model_fit import DISK_RESERVE_GB
from gaia.ui import setup_plan, setup_runner


class _Events(InitEvents):
    def __init__(self):
        super().__init__(True)
        self.seen = []

    def emit(self, event, **fields):
        self.seen.append({"event": event, **fields})


@pytest.fixture(autouse=True)
def _fixed_window(monkeypatch):
    """The mocked server and config report no memory; size every window at 64K."""
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.resolve_ctx_size", lambda *_a, **_k: 65536
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.fit_ctx_to_free_memory",
        lambda _model, ctx, *_a, **_k: ctx,
    )


def _command():
    cmd = InitCommand(profile="gaia", yes=True)
    cmd.events = _Events()
    return cmd


def _pixels(png: bytes):
    """The decoded rows of a PNG, read by hand so the test checks the real format."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    at, idat, header = 8, b"", None
    while at < len(png):
        length = struct.unpack(">I", png[at : at + 4])[0]
        tag, data = png[at + 4 : at + 8], png[at + 8 : at + 8 + length]
        crc = struct.unpack(">I", png[at + 8 + length : at + 12 + length])[0]
        assert crc == zlib.crc32(tag + data) & 0xFFFFFFFF
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", data)
        elif tag == b"IDAT":
            idat += data
        at += 12 + length
    return header, zlib.decompress(idat)


def test_the_test_image_is_a_valid_red_png():
    (width, height, depth, colour, *_), raw = _pixels(_solid_red_png(8, 6))
    assert (width, height, depth, colour) == (8, 6, 8, 2)
    assert len(raw) == 6 * (1 + 8 * 3)
    assert raw[0] == 0 and raw[1:4] == b"\xdc\x14\x14"


def test_the_test_image_is_screenshot_sized_but_within_the_cap_a_picture_is_sent_at():
    from gaia.utils.image_fit import MAX_MODEL_IMAGE_PIXELS, fit_image_bytes

    png = _solid_red_png()
    (width, height, *_), _ = _pixels(png)
    assert width * height > MAX_MODEL_IMAGE_PIXELS * 9 // 10
    assert width * height <= MAX_MODEL_IMAGE_PIXELS
    assert fit_image_bytes(png) is png


def test_the_test_tone_is_16khz_mono(tmp_path):
    path = tmp_path / "tone.wav"
    _tone_wav(str(path), seconds=0.1)
    with wave.open(str(path), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getframerate() == 16000
        assert audio.getnframes() == 1600
        assert any(audio.readframes(1600))


def test_the_vision_test_sends_a_real_image_and_needs_the_right_answer():
    client = MagicMock()
    client.chat_completions.return_value = {
        "choices": [{"message": {"content": "Red"}}]
    }
    assert _command()._test_vision(client, "Gemma-4-E4B-it-GGUF") == (True, None)

    kwargs = client.chat_completions.call_args.kwargs
    assert kwargs["auto_download"] is False
    text, image = kwargs["messages"][0]["content"]
    assert text["type"] == "text"
    prefix, encoded = image["image_url"]["url"].split(",", 1)
    assert image["type"] == "image_url" and prefix == "data:image/png;base64"
    assert base64.b64decode(encoded) == _solid_red_png()


@pytest.mark.parametrize(
    "message",
    [
        {"content": "blue"},
        {"content": ""},
    ],
)
def test_a_model_that_answers_wrongly_fails_the_vision_test(message):
    client = MagicMock()
    client.chat_completions.return_value = {"choices": [{"message": message}]}
    ok, error = _command()._test_vision(client, "m")
    assert ok is False and "test image" in error


def test_a_thinking_model_passes_on_its_reasoning():
    client = MagicMock()
    client.chat_completions.return_value = {
        "choices": [{"message": {"reasoning_content": "It looks red."}}]
    }
    assert _command()._test_vision(client, "m")[0] is True


def test_a_stuck_test_stops_at_its_limit():
    release = threading.Event()

    with patch.object(init_command, "_test_limit_s", return_value=0.05):
        ok, error = _command()._within_limit("m", lambda: release.wait(5))
    release.set()
    assert ok is False and isinstance(error, CheckTimedOut)


def test_a_bigger_model_gets_longer():
    assert _test_limit_s("no-such-model") == 300
    assert _test_limit_s("Qwen4-35B-A3B-GGUF") >= 300
    assert _test_limit_s("user.Qwen3.8-Flash-Next-GGUF") > 1000


@pytest.mark.parametrize(
    "error, kind",
    [
        ("boom", "broken"),
        (MemoryShortfall("close apps"), "memory"),
        (CheckTimedOut("too slow"), "stuck"),
        # Loaded but answered badly: not a damaged file, so no re-download.
        (WrongAnswer("Empty response"), "answer"),
        (WindowTooSmall("Context 4096 < 65536 required"), "window"),
    ],
)
def test_a_failed_test_says_what_kind_of_failure(error, kind):
    cmd = _command()
    cmd._emit_test("chat", "m", "failed", error, 1.26)
    event = cmd.events.seen[-1]
    assert event["kind"] == kind and event["error"] == str(error)
    assert event["seconds"] == 1.3


@pytest.mark.parametrize(
    "raised",
    [
        requests.ConnectionError("connection refused"),
        LemonadeUnresponsiveError("no answer"),
    ],
)
def test_a_server_that_stops_answering_is_not_a_broken_model(raised):
    client = MagicMock()
    client.chat_completions.side_effect = raised
    ok, error = _command()._test_vision(client, "m")
    assert ok is False and isinstance(error, CheckTimedOut)
    assert init_command.kind_of_test_failure(error) == "stuck"


def test_a_wrapped_connection_error_is_not_a_broken_model():
    def fail():
        try:
            raise requests.ConnectionError("reset")
        except requests.ConnectionError:
            raise LemonadeClientError("Request failed: reset")

    ok, error = _command()._within_limit("m", fail)
    assert ok is False and init_command.kind_of_test_failure(error) == "stuck"


def test_an_unknown_test_error_is_still_a_broken_model():
    ok, error = _command()._within_limit("m", lambda: 1 / 0)
    assert ok is False and init_command.kind_of_test_failure(error) == "broken"


#: Lemonade's 500 when loom-serve died mid-request, as rc10's setup reported it (#10973).
_WATCHDOG_500 = (
    "Error in chat completions (status 500) from the model server at "
    "http://localhost:13305: "
    '{"error":{"details":{"backend":"loom-serve","code":"backend_watchdog_reset",'
    '"reason":"backend connection failed during request: CURL error: Server '
    'returned nothing (no headers, no data)"},"message":"The backend stopped '
    'responding and was reset","type":"server_error"}}'
)

# Lemonade can report the failed restart without mentioning its watchdog.
_UNAVAILABLE_500 = (
    "Error in chat completions (status 500) from the model server at "
    "http://localhost:13305: "
    '{"error":{"message":"Backend for model m is unavailable","type":"backend_error",'
    '"details":{"code":"backend_unavailable","retryable":true}}}'
)


def _failing_chat(message):
    client = MagicMock()
    client.chat_completions.side_effect = LemonadeClientError(message)
    return client


def _chat_test_command(monkeypatch):
    """A command whose chat test goes straight to the request: no context check."""
    cmd = _command()
    monkeypatch.setitem(init_command.INIT_PROFILES, cmd.profile, {})
    return cmd


@pytest.mark.parametrize("message", [_WATCHDOG_500, _UNAVAILABLE_500])
def test_a_backend_that_crashed_mid_test_is_not_a_broken_model(monkeypatch, message):
    cmd = _chat_test_command(monkeypatch)
    ok, error = cmd._test_model_inference(_failing_chat(message), "m")
    assert ok is False
    assert init_command.kind_of_test_failure(error) == "stuck"
    cmd._emit_test("chat", "m", "failed", error)
    event = cmd.events.seen[-1]
    assert event["kind"] == "stuck" and event["cause"] == "server_crashed"
    # Details starts with the server's own words.
    assert "Error in chat completions (status 500)" in event["error"]


def test_an_unavailable_backend_during_vision_is_also_a_server_failure():
    cmd = _command()
    ok, _ = cmd._run_test(
        "vision", "m", cmd._test_vision, _failing_chat(_UNAVAILABLE_500), "m"
    )
    assert not ok
    event = cmd.events.seen[-1]
    assert event["kind"] == "stuck" and event["cause"] == "server_crashed"


@pytest.mark.parametrize(
    "message",
    [
        _UNAVAILABLE_500.replace("status 500", "status 403"),
        _UNAVAILABLE_500.replace('"details":', '"status_code":403,"details":'),
        _UNAVAILABLE_500.replace("backend_error", "invalid_request_error"),
        _UNAVAILABLE_500.replace("backend_unavailable", "model_missing"),
        _UNAVAILABLE_500.replace(',"retryable":true', ""),
        _UNAVAILABLE_500.replace("true", "false"),
        _UNAVAILABLE_500.replace("true", '"true"'),
        _UNAVAILABLE_500.replace("true", "1"),
        _UNAVAILABLE_500[:-1],
        _UNAVAILABLE_500.replace(": {", ": not JSON {"),
        "Error in chat completions (status 500): backend_unavailable",
    ],
)
def test_only_a_structured_retryable_backend_loss_changes_the_diagnosis(message):
    ok, error = _command()._test_vision(_failing_chat(message), "m")
    assert not ok and init_command.kind_of_test_failure(error) == "broken"


@pytest.mark.parametrize(
    "said",
    [
        # loom-serve's IREE driver failure on Windows (STATUS_GRAPHICS_NO_VIDEO_MEMORY).
        "IREE HAL device event: driver_failure; memory.c:538: libamdf NTSTATUS "
        "status 0xC01E0100; AMD allocation request: byte_length=1073741824",
        # llama-server on Vulkan.
        "ggml_vulkan: Device memory allocation of size 1073741824 failed. "
        "vk::Device::allocateMemory: ErrorOutOfDeviceMemory",
    ],
)
def test_a_graphics_memory_allocation_failure_is_memory_not_a_broken_model(said):
    cmd = _command()
    message = f"Error in chat completions (status 500): {said}"
    ok, error = cmd._test_vision(_failing_chat(message), "m")
    assert ok is False
    assert init_command.kind_of_test_failure(error) == "memory"
    cmd._emit_test("vision", "m", "failed", error)
    assert cmd.events.seen[-1]["cause"] == "graphics_memory"


def test_a_model_file_that_will_not_load_is_still_broken(monkeypatch):
    cmd = _chat_test_command(monkeypatch)
    ok, error = cmd._test_model_inference(
        _failing_chat(
            "Error in chat completions (status 500): llama-server failed to start: "
            "gguf_init_from_file: invalid magic characters"
        ),
        "m",
    )
    assert ok is False and init_command.kind_of_test_failure(error) == "broken"
    cmd._emit_test("chat", "m", "failed", error)
    assert "cause" not in cmd.events.seen[-1]


def test_the_load_check_keeps_a_crash_off_the_broken_list():
    client = MagicMock()
    client.get_model_info.return_value = {"size_gb": 38.0}
    client._ensure_model_loaded.side_effect = LemonadeClientError(_WATCHDOG_500)
    load = init_command._load_model_once(client, "Qwen4-35B-A3B-Loom")
    assert load.loaded is False and load.kind == "stuck"


@pytest.mark.parametrize(
    "job, test",
    [
        ("vision", "_test_vision"),
        ("voice", "_test_model_inference"),
        (None, "_test_model_inference"),
    ],
)
def test_a_retest_repeats_the_test_that_failed(job, test):
    client = MagicMock()
    with patch.object(InitCommand, test, return_value=(False, WrongAnswer("blank"))):
        assert init_command.retest_model(client, "m", job) == (False, "blank", "answer")
    with patch.object(InitCommand, test, return_value=(True, None)):
        assert init_command.retest_model(client, "m", job) == (True, None, None)


def _verify(cmd, client, inference, vision=(True, None)):
    config = MagicMock()
    config.load.return_value.vision_model = None
    with (
        patch.object(cmd, "_test_model_inference", side_effect=inference),
        patch.object(cmd, "_test_vision", return_value=vision),
        patch.object(cmd, "_chat_model", return_value="Gemma-4-E4B-it-GGUF"),
        patch.object(
            cmd,
            "_chat_model_choice",
            return_value=ChatModelChoice(
                model_id="Gemma-4-E4B-it-GGUF", user_set=False, skipped=[]
            ),
        ),
        patch("gaia.config.GaiaConfig", config),
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=client),
        patch(
            "gaia.llm.lemonade_client.fit_ctx_to_free_memory",
            return_value=65536,
        ),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch.object(cmd, "_skip_list", return_value=[]),
    ):
        return cmd._verify_setup()


def _client():
    client = MagicMock()
    client.health_check.return_value = {"status": "ok"}
    client.check_model_available.return_value = True
    return client


def _tests(cmd):
    return [e for e in cmd.events.seen if e["event"] == "test"]


def test_setup_does_not_recommend_deleting_a_model_after_backend_loss(monkeypatch):
    cmd = _command()
    monkeypatch.setitem(
        init_command.INIT_PROFILES, cmd.profile, {"models": ["Gemma-4-E4B-it-GGUF"]}
    )
    client = _client()
    client.chat_completions.side_effect = LemonadeClientError(_UNAVAILABLE_500)
    with cmd.console.capture() as output:
        assert _verify(cmd, client, cmd._test_model_inference) is False
    text = " ".join(output.get().split())
    assert "Restart the model server" in text
    assert "--force-models" not in text


def test_what_the_user_ticked_is_tested_too():
    cmd = _command()
    cmd.extra_models = ["Whisper-Large-v3-Turbo"]
    tested = []
    assert _verify(cmd, _client(), lambda c, m: (tested.append(m) or (True, None)))
    assert "Whisper-Large-v3-Turbo" in tested
    jobs = {(e["job"], e["state"]) for e in _tests(cmd)}
    assert ("speech", "passed") in jobs
    assert ("server", "passed") in jobs
    assert ("vision", "passed") in jobs


def test_an_optional_model_failing_is_reported_but_setup_still_passes():
    cmd = _command()
    cmd.extra_models = ["SDXL-Turbo"]

    def inference(_client, model):
        return (False, "boom") if model == "SDXL-Turbo" else (True, None)

    assert _verify(cmd, _client(), inference) is True
    failed = [e for e in _tests(cmd) if e["state"] == "failed"]
    assert [(e["job"], e["subject"]) for e in failed] == [
        ("image_creation", "SDXL-Turbo")
    ]


def test_a_vision_model_that_can_not_read_an_image_fails_setup():
    cmd = _command()
    assert _verify(cmd, _client(), lambda c, m: (True, None), (False, "wrong")) is False


def test_a_cloud_chat_setup_has_no_vision_test():
    cmd = InitCommand(profile="gaia", yes=True, skip_chat_model=True)
    assert cmd._vision_test_model(MagicMock()) is None


def test_the_runner_keeps_the_test_rows_and_components():
    run = setup_runner.SetupRun(skip_chat_model=False)
    runner = setup_runner.SetupRunner()
    runner._run = run
    runner._on_event({"event": "component", "component": "agent", "state": "active"})
    runner._on_event(
        {"event": "test", "job": "chat", "subject": "m", "state": "running"}
    )
    runner._on_event(
        {
            "event": "test",
            "job": "chat",
            "subject": "m",
            "state": "failed",
            "error": "boom",
            "kind": "broken",
            "seconds": 2.0,
        }
    )
    view = run.view()
    assert view["components"] == {"agent": "active"}
    assert view["tests"] == [
        {
            "job": "chat",
            "subject": "m",
            "state": "failed",
            "error": "boom",
            "kind": "broken",
            "seconds": 2.0,
        }
    ]


def _ran(code, out="", err=""):
    return MagicMock(returncode=code, stdout=out, stderr=err)


@pytest.fixture
def real_agent_turn(monkeypatch):
    real = setup_runner._agent_turn_problem.real
    monkeypatch.setattr(setup_runner, "_agent_turn_problem", real)


@pytest.fixture
def installed_agent():
    with patch(
        "gaia.daemon.sidecars.fetch.verified_native_flagship", return_value=MagicMock()
    ) as sentinel:
        yield sentinel


@pytest.mark.usefixtures("real_agent_turn", "installed_agent")
def test_the_agent_turn_goes_through_the_installed_binary_not_gaia_p():
    with (
        patch("gaia.ui._chat_helpers.relay_one_prompt", return_value="ok") as relay,
        patch.object(setup_runner.subprocess, "run") as run,
    ):
        assert setup_runner._agent_turn_problem("gemma4-it-e4b-FLM") is None
    run.assert_not_called()
    kwargs = relay.call_args.kwargs
    assert kwargs["agent_type"] == "gaia"
    # The turn runs on the model it was given, never the agent's own default.
    assert kwargs["model_id"] == "gemma4-it-e4b-FLM"
    # A test message must not land in the user's memory.
    assert kwargs["memory"] == "off"


@pytest.mark.usefixtures("real_agent_turn")
def test_no_installed_binary_says_the_assistant_is_missing():
    with (
        patch("gaia.daemon.sidecars.fetch.verified_native_flagship", return_value=None),
        patch("gaia.ui._chat_helpers.relay_one_prompt") as relay,
    ):
        assert (
            setup_runner._agent_turn_problem("Gemma-4-E4B-it-GGUF")
            == setup_runner.AGENT_MISSING
        )
    relay.assert_not_called()


@pytest.mark.usefixtures("real_agent_turn", "installed_agent")
@pytest.mark.parametrize(
    "outcome", [RuntimeError("The GAIA agent could not start."), None, "   "]
)
def test_an_agent_turn_that_fails_says_so(outcome):
    kwargs = (
        {"side_effect": outcome}
        if isinstance(outcome, Exception)
        else {"return_value": outcome}
    )
    with patch("gaia.ui._chat_helpers.relay_one_prompt", **kwargs):
        why = setup_runner._agent_turn_problem("Gemma-4-E4B-it-GGUF")
    # The agent's own words, for the log; the screen gets its own sentence.
    assert why == (
        str(outcome) if isinstance(outcome, Exception) else "it ended without an answer"
    )


@pytest.mark.parametrize(
    "model, label",
    [
        ("Gemma-4-E4B-it-GGUF", "verified"),
        ("Qwen4-35B-A3B-GGUF", "verified"),
        # The previous large default stays an option GAIA's evals cover.
        ("Qwen3.6-35B-A3B-GGUF", "verified"),
        ("gemma4-it-e4b-FLM", "verified"),
        ("user.embeddinggemma-300m-GGUF", "verified"),
        ("user.Qwen3.8-Flash-Next-GGUF", "untested"),
        ("Qwen3-VL-4B-Instruct-GGUF", "untested"),
        ("gemma4-it-e2b-FLM", "untested"),
        ("Whisper-Large-v3-Turbo", None),
    ],
)
def test_support_labels(model, label):
    assert model_choice.support_label(model) == label


def test_optional_models_match_the_defaults_they_stand_for():
    from gaia.audio.lemonade_asr import DEFAULT_ASR_MODEL
    from gaia.audio.lemonade_tts import DEFAULT_TTS_MODEL

    assert model_choice.OPTIONAL_MODELS[DEFAULT_ASR_MODEL] == model_choice.ROLE_SPEECH
    assert model_choice.OPTIONAL_MODELS[DEFAULT_TTS_MODEL] == model_choice.ROLE_VOICE
    assert model_choice.OPTIONAL_MODELS["SDXL-Turbo"] == (
        model_choice.ROLE_IMAGE_CREATION
    )


def test_gemma_has_no_image_creation_and_qwen_does():
    assert model_choice.feature_tier("Gemma-4-E4B-it-GGUF") == "compact"
    assert model_choice.feature_tier("gemma4-it-e4b-FLM") == "compact"
    assert model_choice.feature_tier("Qwen4-35B-A3B-GGUF") == "full"


def test_the_saved_vision_model_is_the_one_scans_use(tmp_path, monkeypatch):
    from gaia.config import GaiaConfig
    from gaia.llm import lemonade_client

    config = MagicMock()
    config.vision_model = "Qwen3-VL-4B-Instruct-GGUF"
    monkeypatch.setattr(GaiaConfig, "load", classmethod(lambda cls, *a, **k: config))
    assert lemonade_client.resolve_default_vision_model() == "Qwen3-VL-4B-Instruct-GGUF"


def test_a_model_that_can_not_read_images_is_refused_as_the_vision_model():
    plan = {
        "catalog": [
            {
                "id": "embed",
                "reads_images": False,
                "roles": [model_choice.ROLE_EMBEDDING],
            }
        ]
    }
    with patch.object(setup_plan, "build_plan", return_value=plan):
        with pytest.raises(setup_plan.UnknownModel):
            setup_plan.choose_vision_model("embed")


def _plan_with(entry, reachable=True):
    return {
        "lemonade": {"reachable": reachable},
        "catalog": [entry],
        "disk": {"free_gb": 400},
    }


GEMMA = {
    "id": "Gemma-4-E4B-it-GGUF",
    "name": "Gemma 4 E4B",
    "size_gb": 5.97,
    "source": "huggingface.co/unsloth/gemma",
    "downloaded": False,
}


def test_a_missing_model_is_named_with_its_size_and_source():
    with (
        patch.object(setup_plan, "_job_model", return_value=GEMMA["id"]),
        patch.object(setup_plan, "build_plan", return_value=_plan_with(GEMMA)),
    ):
        need = setup_plan.model_need("vision")
    assert need["needed"] is True
    assert need["model"]["size_gb"] == 5.97
    assert need["model"]["source"].startswith("huggingface.co/")
    assert need["disk_free_gb"] == 400
    assert need["disk_reserve_gb"] == DISK_RESERVE_GB


def test_a_model_on_disk_needs_nothing():
    entry = {**GEMMA, "downloaded": True}
    with (
        patch.object(setup_plan, "_job_model", return_value=GEMMA["id"]),
        patch.object(setup_plan, "build_plan", return_value=_plan_with(entry)),
    ):
        assert setup_plan.model_need("chat")["needed"] is False


def test_nothing_is_asked_when_the_server_is_down_or_chat_is_in_the_cloud():
    with (
        patch.object(setup_plan, "_job_model", return_value=GEMMA["id"]),
        patch.object(
            setup_plan, "build_plan", return_value=_plan_with(GEMMA, reachable=False)
        ),
    ):
        assert setup_plan.model_need("chat")["needed"] is False
    with (
        patch.object(setup_plan, "_job_model", return_value=None),
        patch.object(setup_plan, "build_plan", return_value=_plan_with(GEMMA)),
    ):
        assert setup_plan.model_need("chat")["needed"] is False


def test_backends_come_from_what_lemonade_reports():
    info = {
        "recipes": {
            "llamacpp": {
                "default_backend": "vulkan",
                "backends": {
                    "vulkan": {"state": "installed"},
                    "cpu": {"state": "installable"},
                },
            }
        }
    }
    assert setup_plan._backends(info) == [
        {
            "recipe": "llamacpp",
            "backend": "vulkan",
            "state": "installed",
            "version": None,
            "default": True,
        },
        {
            "recipe": "llamacpp",
            "backend": "cpu",
            "state": "installable",
            "version": None,
            "default": False,
        },
    ]
    assert setup_plan._backends(None) == []


def test_the_runtime_row_names_the_build_lemonade_will_fetch():
    def info(name, backend):
        return {
            "recipes": {
                "llamacpp": {"default_backend": name, "backends": {name: backend}}
            }
        }

    vulkan = setup_plan._llamacpp_component(
        info(
            "vulkan",
            {
                "state": "installed",
                "version": "b11393",
                "release_url": "https://github.com/ggml-org/llama.cpp/releases/tag/b11393",
            },
        )
    )
    assert vulkan == {
        "id": "backend",
        "version": "b11393",
        "size_gb": setup_plan._VULKAN_BACKEND_GB,
        "source": "github.com/ggml-org/llama.cpp",
        "installed": True,
    }
    rocm = setup_plan._llamacpp_component(
        info(
            "rocm",
            {
                "state": "installable",
                "version": "b11580",
                "release_url": "https://github.com/lemonade-sdk/llama.cpp/releases/tag/b11580",
            },
        )
    )
    # A different build of a different size, from a different place.
    assert rocm["size_gb"] is None
    assert rocm["source"] == "github.com/lemonade-sdk/llama.cpp"
    assert rocm["installed"] is False
    assert setup_plan._llamacpp_component(None)["installed"] is None


def test_the_checks_start_the_server_and_fetch_nothing_else():
    cmd = InitCommand(profile="gaia", yes=True, server_only=True)
    cmd.events = _Events()
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_ensure_lemonade_ready", return_value=True),
        patch.object(cmd, "_download_models") as models,
        patch.object(cmd, "_install_pip_extras") as packages,
        patch.object(cmd, "_ensure_profile_agent") as agent,
        patch.object(cmd, "_ensure_llamacpp_backend") as backend,
    ):
        assert cmd.run() == 0
    for fetch in (models, packages, agent, backend):
        fetch.assert_not_called()


def _run_with_failing(step, monkeypatch, tmp_path, skip_chat_model):
    """Run init with *step* failing; returns (exit code, component rows, models mock)."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    cmd = InitCommand(
        profile="gaia",
        yes=True,
        skip_chat_model=skip_chat_model,
        skip_webui_build=True,
    )
    rows = []

    def emit(event, **fields):
        if event == "component":
            rows.append((fields["component"], fields["state"]))

    cmd.events.emit = emit
    client = MagicMock()
    client.health_check.return_value = {"status": "ok"}
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_ensure_lemonade_ready", return_value=True),
        patch.object(
            cmd,
            "_ensure_llamacpp_backend",
            return_value=step != "_ensure_llamacpp_backend",
        ),
        patch.object(
            cmd, "_download_models", return_value=step != "_download_models"
        ) as models,
        patch.object(cmd, "_install_pip_extras", return_value=True),
        patch.object(cmd, "_ensure_profile_agent"),
        patch.object(cmd, "_agent_component_state", return_value="done"),
        patch.object(cmd, "_print_completion", return_value=True),
        patch.object(cmd, "_test_model_inference") as inference,
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=client),
    ):
        code = cmd.run()
    # Loading a model would make Lemonade fetch the backend that just failed.
    inference.assert_not_called()
    return code, rows, models


@pytest.mark.parametrize("step", ["_ensure_llamacpp_backend", "_download_models"])
def test_a_setup_with_no_local_chat_goes_on_without_the_local_pieces(
    step, monkeypatch, tmp_path, capsys
):
    """Nothing local answers chat, so a failed backend or embedder only warns."""
    code, rows, models = _run_with_failing(step, monkeypatch, tmp_path, True)

    assert code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "memory and document search will not work until it is installed" in out
    assert "cloud" not in out
    assert "--skip-chat-model` again to install it" in out
    if step == "_ensure_llamacpp_backend":
        # The row still says it failed, and nothing that needs it is fetched.
        assert ("backend", "failed") in rows
        assert ("backend", "done") not in rows
        models.assert_not_called()


def _completion_lines(monkeypatch, tmp_path, local_models_off):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    cmd = InitCommand(profile="gaia", yes=True, skip_chat_model=True)
    monkeypatch.setattr(init_command, "_native_agent_ready", lambda: True)
    cmd._local_models_off = local_models_off
    printed = []
    cmd._print = lambda msg, end="\n": printed.append(str(msg))
    with patch.object(init_command, "RICH_AVAILABLE", False):
        complete = cmd._print_completion()
    return complete, printed


def test_the_last_line_names_the_local_pieces_setup_went_on_without(
    monkeypatch, tmp_path
):
    """The warning scrolls away; the headline must not read as all done."""
    complete, printed = _completion_lines(monkeypatch, tmp_path, True)

    # Still exit code 0: the setup is usable, it is just not whole.
    assert complete is True
    headlines = [line.strip() for line in printed if "GAIA initialization" in line]
    assert headlines == [
        "GAIA initialization complete, except memory and document search: "
        "the local backend or embedding model is missing (see above)"
    ]


def test_a_whole_setup_still_ends_on_the_plain_headline(monkeypatch, tmp_path):
    complete, printed = _completion_lines(monkeypatch, tmp_path, False)

    assert complete is True
    assert "GAIA initialization complete!" in [line.strip() for line in printed]


def test_a_refused_force_models_is_not_called_a_missing_embedder(
    monkeypatch, tmp_path, capsys
):
    """--force-models against the user's own server is a wrong command: it stops."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    cmd = InitCommand(
        profile="gaia",
        yes=True,
        skip_chat_model=True,
        skip_webui_build=True,
        force_models=True,
    )
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_ensure_lemonade_ready", return_value=True),
        patch.object(cmd, "_ensure_llamacpp_backend", return_value=True),
        patch.object(cmd, "_uses_saved_server", return_value=True),
        patch.object(cmd, "_install_pip_extras") as extras,
        patch.object(cmd, "_ensure_profile_agent"),
        patch.object(cmd, "_print_completion") as completion,
    ):
        code = cmd.run()

    assert code == 1
    out = " ".join(capsys.readouterr().out.split())
    assert "--force-models deletes models" in out
    assert "Setup could not get the embedding model" not in out
    extras.assert_not_called()
    completion.assert_not_called()


def test_a_rerun_says_how_to_get_an_embedder_the_setup_screens_skipped(
    monkeypatch, capsys
):
    """The setup screens can save the embedder as skipped; a rerun names the way back."""
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL

    cmd = InitCommand(profile="gaia", yes=True, skip_chat_model=True)
    monkeypatch.setattr(
        model_choice, "skipped_models", lambda: [DEFAULT_EMBEDDING_MODEL]
    )
    client = MagicMock()
    client.get_required_models.return_value = [DEFAULT_EMBEDDING_MODEL]

    assert cmd._models_to_ensure(client) == []

    out = " ".join(capsys.readouterr().out.split())
    assert f"Skipping {DEFAULT_EMBEDDING_MODEL} (in skipped_models)" in out
    assert f"`gaia init --download-model {DEFAULT_EMBEDDING_MODEL}`" in out


@pytest.mark.parametrize("step", ["_ensure_llamacpp_backend", "_download_models"])
def test_a_local_chat_setup_still_stops_without_them(step, monkeypatch, tmp_path):
    code, rows, _ = _run_with_failing(step, monkeypatch, tmp_path, False)

    assert code == 1
    if step == "_ensure_llamacpp_backend":
        assert ("backend", "failed") in rows


def _run_with_embedder_skipped(monkeypatch, tmp_path, skip_chat_model, skipped):
    """Run init on a fresh home with *skipped* in skipped_models; returns (code, rows, backend, models)."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.setattr(model_choice, "skipped_models", lambda: list(skipped))
    cmd = InitCommand(
        profile="gaia",
        yes=True,
        skip_chat_model=skip_chat_model,
        skip_webui_build=True,
    )
    rows = []

    def emit(event, **fields):
        if event == "component":
            rows.append((fields["component"], fields["state"]))

    cmd.events.emit = emit
    client = MagicMock()
    client.health_check.return_value = {"status": "ok"}
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_ensure_lemonade_ready", return_value=True),
        patch.object(cmd, "_enable_npu_if_present"),
        patch.object(cmd, "_ensure_llamacpp_backend", return_value=True) as backend,
        patch.object(cmd, "_download_models", return_value=True) as models,
        patch.object(cmd, "_install_pip_extras", return_value=True),
        patch.object(cmd, "_ensure_profile_agent"),
        patch.object(cmd, "_agent_component_state", return_value="done"),
        patch.object(cmd, "_print_completion", return_value=True),
        patch.object(cmd, "_verify_setup", return_value=True),
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=client),
    ):
        code = cmd.run()
    return code, rows, backend, models, cmd


def test_a_cloud_setup_with_the_memory_model_off_needs_no_backend(
    monkeypatch, tmp_path, capsys
):
    """Cloud chat and no memory model: nothing runs locally, so llama.cpp isn't fetched."""
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL

    code, rows, backend, models, cmd = _run_with_embedder_skipped(
        monkeypatch, tmp_path, True, [DEFAULT_EMBEDDING_MODEL]
    )

    assert code == 0
    backend.assert_not_called()
    assert not [r for r in rows if r[0] == "backend"]
    # The download step still runs: it reports the skip and how to get it back.
    models.assert_called_once()
    assert cmd._local_models_skipped is True
    out = " ".join(capsys.readouterr().out.split())
    assert "Skipped the llama.cpp backend" in out
    assert "Memory and document search stay off" in out


@pytest.mark.parametrize(
    "skip_chat_model, skipped",
    [
        # A local chat model needs the backend whatever the embedder does.
        (False, ["user.embeddinggemma-300m-GGUF"]),
        # A cloud setup that keeps memory still fetches it.
        (True, []),
    ],
)
def test_the_backend_is_still_fetched_when_something_local_runs(
    skip_chat_model, skipped, monkeypatch, tmp_path
):
    code, rows, backend, _, cmd = _run_with_embedder_skipped(
        monkeypatch, tmp_path, skip_chat_model, skipped
    )

    assert code == 0
    backend.assert_called_once()
    assert ("backend", "done") in rows
    assert cmd._local_models_skipped is False


def test_a_cloud_setup_with_the_memory_model_off_says_so_last(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    cmd = InitCommand(profile="gaia", yes=True, skip_chat_model=True)
    monkeypatch.setattr(init_command, "_native_agent_ready", lambda: True)
    cmd._local_models_skipped = True
    printed = []
    cmd._print = lambda msg, end="\n": printed.append(str(msg))
    with patch.object(init_command, "RICH_AVAILABLE", False):
        assert cmd._print_completion() is True
    headlines = [line.strip() for line in printed if "GAIA initialization" in line]
    assert headlines == [
        "GAIA initialization complete. Memory and document search are off "
        "until you add the memory model"
    ]


def test_a_server_that_will_not_start_fetches_no_agent_either():
    cmd = InitCommand(profile="gaia", yes=True, server_only=True)
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_ensure_lemonade_ready", return_value=False),
        patch.object(cmd, "_ensure_profile_agent") as agent,
    ):
        assert cmd.run() == 1
    agent.assert_not_called()


@pytest.mark.usefixtures("gaia_owned_lemonade")
@pytest.mark.parametrize("ostree", [False, True])
def test_fedora_setup_reports_the_package_without_reinstall(
    monkeypatch, tmp_path, ostree
):
    from gaia.llm import lemonade_embedded as embedded

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    cmd = InitCommand(profile="gaia", yes=True, server_only=True, gaia_lemonade=True)
    cmd.events = _Events()
    with (
        patch.object(cmd, "_choose_lemonade", return_value=True),
        patch.object(cmd, "_replace_outdated_daemon", return_value=True),
        patch.object(embedded, "EmbeddedLemonade") as engine,
    ):
        engine.return_value.status.return_value = embedded.EmbeddedStatus(
            installed=True, running=False, version=embedded.LEMONADE_VERSION
        )
        engine.return_value.start.side_effect = embedded.FedoraOpenSSL3Missing(
            "libcrypto.so.3 missing", ostree=ostree
        )
        assert cmd.run() == 1
    engine.return_value.install.assert_not_called()
    runner = setup_runner.SetupRunner()
    runner._run = setup_runner.SetupRun(skip_chat_model=False)
    for event in cmd.events.seen:
        runner._on_event(event)
    view = runner._run.view()
    assert view["components"]["server"] == "failed"
    expected = "fedora_openssl3_ostree" if ostree else "fedora_openssl3"
    assert view["component_kinds"]["server"] == expected
    assert "openssl3-libs" in view["error"]
    assert "libcrypto.so.3 missing" in view["error"]


def test_the_summary_names_what_setup_found_across_the_stack(monkeypatch, tmp_path):
    from gaia.daemon.sidecars import gaiacpp_fetch

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))

    info = {
        "OS Version": "Windows 11 Pro 6.3 (Build 26300)",
        "Processor": "AMD RYZEN AI MAX+ 395 w/ Radeon 8060S",
        "Physical Memory": "128.00 GB",
        "devices": {
            "cpu": {
                "available": True,
                "name": "AMD RYZEN AI MAX+ 395",
                "cores": 16,
                "threads": 32,
            },
            "amd_gpu": [
                {
                    "available": True,
                    "name": "AMD Radeon(TM) 8060S Graphics",
                    "family": "gfx1151",
                    "integrated": True,
                }
            ],
            "amd_npu": {
                "available": True,
                "name": "AMD RYZEN AI MAX+ 395",
                "family": "XDNA2",
            },
            "nvidia_gpu": [{"available": False, "name": ""}],
        },
    }
    client = MagicMock()
    client.health_check.return_value = {"version": "2026.44.1"}
    monkeypatch.setattr(gaiacpp_fetch, "ready_version", lambda: "0.28.2")

    found = setup_plan._system_summary(info, client)

    assert found["lemonade_version"] == "2026.44.1"
    assert found["agent_version"] == "0.28.2"
    assert found["os"].startswith("Windows 11")
    assert [d["kind"] for d in found["devices"]] == ["cpu", "amd_gpu", "amd_npu"]
    assert found["devices"][1]["family"] == "gfx1151"
    assert found["gaia_version"]
    assert found["gaia_home"] == str(tmp_path / "gaia-home")


def test_the_summary_says_nothing_it_could_not_find(monkeypatch):
    from gaia.daemon.sidecars import gaiacpp_fetch

    monkeypatch.setattr(gaiacpp_fetch, "ready_version", lambda: None)
    found = setup_plan._system_summary(None, None)
    assert found["lemonade_version"] is None
    assert found["agent_version"] is None
    assert found["devices"] == []


@pytest.mark.parametrize(
    "problem, kept, state",
    [
        (None, False, "done"),
        ("Could not reach the hub", True, "done"),
        ("Install failed", False, "failed"),
    ],
)
def test_the_agent_row_is_failed_only_when_no_agent_answers(problem, kept, state):
    from gaia.installer.init_command import InitCommand

    cmd = InitCommand(profile="gaia", yes=True)
    cmd._agent_problem, cmd._agent_kept = problem, kept
    assert cmd._agent_component_state() == state


# ── the load check names why a model failed; only "broken" is a bad file ──


def _load_client():
    client = MagicMock()
    client.base_url = "http://127.0.0.1:13305/api/v1"
    client.get_model_info.side_effect = lambda m: {"id": m, "size_gb": 1.0}
    return client


@pytest.mark.parametrize(
    "raised, kind",
    [
        (LemonadeInsufficientMemory("Not enough free memory for m"), "memory"),
        (LemonadeUnresponsiveError("no answer in 60 s"), "stuck"),
        (requests.ConnectionError("connection reset"), "stuck"),
        (LemonadeClientError("model_load_error: bad gguf"), "broken"),
        (RuntimeError("boom"), "broken"),
    ],
)
def test_the_load_check_says_why_a_chat_model_did_not_load(raised, kind):
    client = _load_client()
    client._ensure_model_loaded.side_effect = raised
    load = init_command._load_model_once(client, "Gemma-4-E4B-it-GGUF")
    assert load.loaded is False and load.kind == kind
    reason = init_command._load_failure_reason(load)
    assert ("would not load" in reason) == (kind == "broken")


def test_an_empty_embedding_is_an_answer_not_a_broken_file():
    client = _load_client()
    client.embeddings.return_value = {"data": [{"embedding": []}]}
    load = init_command._load_model_once(client, "user.embeddinggemma-300m-GGUF")
    assert (load.loaded, load.kind) == (False, "answer")


def test_a_silent_speech_model_is_an_answer_not_a_broken_file():
    import numpy as np

    with patch(
        "gaia.audio.lemonade_tts.LemonadeTTSClient.synthesize",
        return_value=(np.zeros(0, dtype=np.float32), 24000),
    ):
        load = init_command._load_model_once(_load_client(), "kokoro-v1")
    assert (load.loaded, load.kind) == (False, "answer")
    assert "no audio" in load.error


def test_a_retest_of_a_load_check_failure_repeats_the_load():
    client = _load_client()
    client._ensure_model_loaded.side_effect = LemonadeInsufficientMemory("short")
    assert init_command.retest_model(client, "Gemma-4-E4B-it-GGUF", "load") == (
        False,
        "short",
        "memory",
    )
    client._ensure_model_loaded.side_effect = None
    assert init_command.retest_model(client, "Gemma-4-E4B-it-GGUF", "load") == (
        True,
        None,
        None,
    )
    client.chat_completions.assert_not_called()


def _vision_setup(monkeypatch, chat, skipped, vision_model=None):
    import types

    from gaia.config import GaiaConfig

    cmd = _command()
    monkeypatch.setattr(cmd, "_chat_model", lambda client: chat)
    monkeypatch.setattr(
        GaiaConfig, "load", lambda: types.SimpleNamespace(vision_model=vision_model)
    )
    monkeypatch.setattr(model_choice, "skipped_models", lambda: list(skipped))
    return cmd


def test_reading_images_skipped_at_setup_is_not_tested(monkeypatch):
    cmd = _vision_setup(
        monkeypatch, "user.ggml-gpt-oss-20b-MXFP4-GGUF", ["Gemma-4-E4B-it-GGUF"]
    )
    assert cmd._vision_test_model(MagicMock()) is None


def test_skipping_gemma_does_not_hide_a_chat_model_that_reads_images(monkeypatch):
    cmd = _vision_setup(monkeypatch, "Qwen3.5-4B-GGUF", ["Gemma-4-E4B-it-GGUF"])
    assert cmd._vision_test_model(MagicMock()) == "Qwen3.5-4B-GGUF"


def test_a_chosen_vision_model_is_tested_even_with_gemma_skipped(monkeypatch):
    cmd = _vision_setup(
        monkeypatch,
        "user.ggml-gpt-oss-20b-MXFP4-GGUF",
        ["Gemma-4-E4B-it-GGUF"],
        vision_model="Qwen3-VL-4B-Instruct-GGUF",
    )
    assert cmd._vision_test_model(MagicMock()) == "Qwen3-VL-4B-Instruct-GGUF"


def test_gemma_reads_images_when_nothing_was_skipped(monkeypatch):
    cmd = _vision_setup(monkeypatch, "user.ggml-gpt-oss-20b-MXFP4-GGUF", [])
    assert cmd._vision_test_model(MagicMock()) == "Gemma-4-E4B-it-GGUF"
