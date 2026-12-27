# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The fake Lemonade's --catalog mode, read by GAIA's real clients.

The setup journey only proves anything if this fake takes the calls Lemonade
takes and refuses the ones it refuses, so these go through the same code that
talks to the real server, not through hand-written requests.
"""

import base64
import contextlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gaia.audio.lemonade_asr import LemonadeASRClient
from gaia.audio.lemonade_tts import LemonadeTTSClient
from gaia.installer import init_command, model_choice
from gaia.installer.init_command import _JsonDownloadProgress, _solid_red_png
from gaia.llm.lemonade_client import LemonadeClient
from gaia.llm.model_fit import (
    capacity_from_system_info,
    free_memory,
    model_store_free_gb,
)
from gaia.sd.mixin import decode_image_response, image_problem

REPO = Path(__file__).resolve().parents[2]
FAKE = REPO / "installer" / "headless" / "fake_model_server.py"
GEMMA = "Gemma-4-E4B-it-GGUF"
EMBEDDER = "user.embeddinggemma-300m-GGUF"


def _start(tmp_path: Path, *args: str, **env: str):
    port_file = tmp_path / "port"
    proc = subprocess.Popen(
        [sys.executable, str(FAKE), "--port-file", str(port_file), *args],
        env={**os.environ, "FAKE_LEMONADE_PULL_SECONDS": "0.2", **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 15
    while not (port_file.exists() and port_file.read_text()):
        assert time.monotonic() < deadline, "the fake server did not start"
        time.sleep(0.05)
    return proc, f"http://127.0.0.1:{port_file.read_text()}/api/v1"


@pytest.fixture
def fake(tmp_path, request):
    """A --catalog server; an indirect parametrize passes its environment."""
    env = getattr(request, "param", {})
    proc, url = _start(tmp_path, "--catalog", **env)
    yield url
    proc.kill()
    proc.wait()


def _client(url: str) -> LemonadeClient:
    return LemonadeClient(base_url=url, verbose=False)


def _status(url: str, body: dict) -> int:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            reply.read()
            return reply.status
    except urllib.error.HTTPError as e:
        return e.code


class _Console:
    def __init__(self):
        self.errors = []

    def print_download_error(self, message, model_id):
        self.errors.append((message, model_id))


class _Events:
    enabled = True

    def __init__(self):
        self.seen = []

    def emit(self, event, **fields):
        self.seen.append({"event": event, **fields})


def _pull(client: LemonadeClient, model: str):
    events = _Events()
    console = _Console()
    progress = _JsonDownloadProgress(console, events, model, 1, 1)
    # Every event reaches the UI, not just the ones a slow bar would keep.
    progress.EMIT_S = 0
    ok = model_choice.pull_model(
        client, model, progress, **model_choice.pull_kwargs_for(model)
    )
    return ok, events.seen, console.errors


class TestNothingDownloaded:
    def test_lists_the_catalog_but_nothing_as_downloaded(self, fake):
        client = _client(fake)
        assert client.list_models().get("data") == []
        assert GEMMA in [m["id"] for m in client.list_models(show_all=True)["data"]]
        assert client.check_model_available(GEMMA) is False

    def test_a_model_it_does_not_have_cannot_run(self, fake):
        assert _status(f"{fake}/load", {"model_name": GEMMA, "ctx_size": 65536}) == 404
        assert _status(f"{fake}/chat/completions", {"model": GEMMA}) == 404


class TestPull:
    def test_the_real_consumer_sees_bytes_climb_to_the_total(self, fake):
        client = _client(fake)
        ok, seen, errors = _pull(client, GEMMA)
        assert ok and not errors
        done = [e["bytes_done"] for e in seen if e["event"] == "progress"]
        assert len(done) >= 5 and done == sorted(done) and done[0] < done[-1]
        assert seen[-1]["bytes_total"] == int(5.56e9) == done[-1]
        assert client.check_model_available(GEMMA) is True
        assert len(client.list_models()["data"]) == 1

    def test_a_user_model_registers_and_lists_without_its_prefix(self, fake):
        client = _client(fake)
        ok, _, errors = _pull(client, EMBEDDER)
        assert ok and not errors
        listed = client.list_models()["data"]
        # What the real server does, which `_model_ids_match` exists for.
        assert [m["id"] for m in listed] == ["embeddinggemma-300m-GGUF"]
        assert "embeddings" in listed[0]["labels"]
        assert client.check_model_available(EMBEDDER) is True

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(
                {"model_name": GEMMA, "stream": True, "recipe": "llamacpp"},
                id="built-in-with-a-recipe-1655",
            ),
            pytest.param(
                {"model_name": "user.Mine", "stream": True, "recipe": "llamacpp"},
                id="registration-without-a-checkpoint",
            ),
            pytest.param({"model_name": "Nope", "stream": True}, id="unknown-model"),
        ],
    )
    def test_refuses_what_lemonade_refuses(self, fake, body):
        assert _status(f"{fake}/pull", body) == 400

    def test_a_cancelled_pull_downloads_nothing(self, fake):
        request = urllib.request.Request(
            f"{fake}/pull",
            data=json.dumps({"model_name": GEMMA, "stream": True}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as reply:
            reply.readline()
        time.sleep(0.5)
        assert _client(fake).check_model_available(GEMMA) is False


class TestPullFailure:
    @pytest.mark.parametrize(
        ("fake", "kind"),
        [
            ({"FAKE_LEMONADE_PULL_FAIL": k}, k)
            for k in ("disk_full", "network", "lemonade")
        ],
        indirect=["fake"],
    )
    def test_stops_partway_with_the_words_gaia_classifies_then_works(self, fake, kind):
        client = _client(fake)
        ok, seen, errors = _pull(client, GEMMA)
        assert not ok
        assert model_choice.error_kind(errors[0][0]) == kind
        partway = [e["bytes_done"] for e in seen if e["event"] == "progress"]
        assert partway and 0 < partway[-1] < int(5.56e9)
        assert client.check_model_available(GEMMA) is False

        ok, _, errors = _pull(client, GEMMA)
        assert ok and not errors

    @pytest.mark.parametrize(
        "fake",
        [{"FAKE_LEMONADE_PULL_FAIL": "lemonade", "FAKE_LEMONADE_PULL_FAIL_TIMES": "2"}],
        indirect=True,
    )
    def test_fails_as_many_times_as_it_was_told(self, fake):
        client = _client(fake)
        assert [_pull(client, GEMMA)[0] for _ in range(3)] == [False, False, True]

    def test_an_unknown_failure_mode_refuses_to_start(self):
        done = subprocess.run(
            [sys.executable, str(FAKE), "--catalog"],
            env={**os.environ, "FAKE_LEMONADE_PULL_FAIL": "nope"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert done.returncode == 1
        assert "FAKE_LEMONADE_PULL_FAIL" in done.stderr


class TestSystemInfo:
    def test_reads_as_a_gpu_with_a_model_store_and_a_llamacpp_backend(self, fake):
        info = _client(fake).get_system_info()
        capacity = capacity_from_system_info(info)
        assert capacity.memory_gb == 16.0
        free, store = model_store_free_gb(info)
        assert free == 500.0 and store
        assert _client(fake)._default_llamacpp_backend() == "cpu"

    def test_a_discrete_gpu_means_no_free_memory_is_read_from_the_runner(self, fake):
        assert free_memory(_client(fake).get_system_info(), _Memory()) is None

    def test_a_backend_is_installable_until_installed(self, fake):
        client = _client(fake)

        def state():
            return client.get_recipe_status("llamacpp")["backends"]["cpu"]["state"]

        assert state() == "installable"
        client.install_backend("llamacpp:cpu")
        assert state() == "installed"

    @pytest.mark.parametrize("fake", [{"FAKE_LEMONADE_GPU": "igpu"}], indirect=True)
    def test_igpu_mode_reports_a_split_gpu_memory_can_change(self, fake):
        from gaia.llm.model_fit import integrated_gpu_memory

        assert integrated_gpu_memory(_client(fake).get_system_info()) is not None


class _Memory:
    ram_available_gb = 1.0
    swap_free_gb = 0.0
    gpus = ()


class TestTheTestStepsChecks:
    @pytest.fixture
    def ready(self, tmp_path):
        models = [GEMMA, EMBEDDER, "Whisper-Large-v3-Turbo", "kokoro-v1", "SDXL-Turbo"]
        args = [a for m in models for a in ("--model", m)]
        proc, url = _start(tmp_path, "--catalog", *args)
        yield url
        proc.kill()
        proc.wait()

    def _image_message(self):
        image = base64.b64encode(_solid_red_png()).decode("ascii")
        return [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What colour is this image?"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{image}"},
                    },
                ],
            }
        ]

    def test_a_vision_model_names_the_colour(self, ready):
        reply = _client(ready).chat_completions(
            model=GEMMA, messages=self._image_message(), auto_download=False
        )
        assert "red" in reply["choices"][0]["message"]["content"].lower()

    def test_a_model_without_vision_refuses_an_image(self, ready):
        assert (
            _status(
                f"{ready}/chat/completions",
                {"model": EMBEDDER, "messages": self._image_message()},
            )
            == 400
        )

    def test_speech_transcribes(self, ready, tmp_path):
        wav = tmp_path / "tone.wav"
        init_command._tone_wav(str(wav))
        result = LemonadeASRClient(
            base_url=ready, model="Whisper-Large-v3-Turbo"
        ).transcribe(str(wav), require_timestamps=False)
        assert result

    def test_voice_speaks_real_samples(self, ready):
        samples, rate = LemonadeTTSClient(base_url=ready, model="kokoro-v1").synthesize(
            "GAIA is ready."
        )
        assert rate == 24000 and len(samples) and abs(samples).max() > 0.1

    def test_an_image_passes_gaias_own_flat_colour_check(self, ready):
        reply = _client(ready).generate_image(
            prompt="test", model="SDXL-Turbo", steps=1, size="512x512"
        )
        image, problem = decode_image_response(reply)
        assert problem is None and image_problem(image) is None

    def test_ctx_size_reads_back_after_a_load(self, ready):
        client = _client(ready)
        _status(f"{ready}/load", {"model_name": EMBEDDER, "ctx_size": 2048})
        loaded = {
            m["model_name"]: m["recipe_options"]["ctx_size"]
            for m in client.health_check()["all_models_loaded"]
        }
        assert loaded == {"embeddinggemma-300m-GGUF": 2048}
        listed = {m["id"]: m for m in client.list_models()["data"]}
        assert listed["embeddinggemma-300m-GGUF"]["recipe_options"] == {
            "ctx_size": 2048
        }


class TestWithoutCatalog:
    def test_every_model_still_counts_as_downloaded(self, tmp_path):
        proc, url = _start(tmp_path, "--model", GEMMA)
        try:
            client = _client(url)
            assert client.list_models()["data"][0]["downloaded"] is True
            assert _status(f"{url}/load", {"model_name": "Anything"}) == 200
            assert (
                _status(f"{url}/pull", {"model_name": "Anything", "recipe": "x"}) == 200
            )
            backends = client.get_recipe_status("llamacpp")["backends"]
            assert backends["cpu"]["state"] == "installed"
        finally:
            proc.kill()
            proc.wait()


def _chat(
    url: str,
    messages: list,
    key: str = "",
    stream: bool = False,
    headers: dict | None = None,
):
    """One chat request; the reply's message, or its HTTP status when refused."""
    headers = {"Content-Type": "application/json", **(headers or {})}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": GEMMA, "messages": messages, "stream": stream}
    request = urllib.request.Request(
        f"{url}/chat/completions", data=json.dumps(body).encode(), headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            raw = reply.read().decode()
    except urllib.error.HTTPError as e:
        return e.code
    if not stream:
        return json.loads(raw)["choices"][0]["message"]
    deltas = [
        json.loads(line[6:])["choices"][0]["delta"]
        for line in raw.splitlines()
        if line.startswith("data: {")
    ]
    called = next((d for d in deltas if d.get("tool_calls")), None)
    if called:
        return called
    return {"content": "".join(d.get("content") or "" for d in deltas)}


class TestAsGaiasOwnServer:
    """--api-key and --script: what the harness contract suite builds on."""

    def test_a_request_without_the_key_is_refused_and_logged_as_such(self, tmp_path):
        log = tmp_path / "requests.jsonl"
        proc, url = _start(tmp_path, "--api-key", "the-key", "--log", str(log))
        try:
            ask = [{"role": "user", "content": "hi"}]
            assert _chat(url, ask) == 401
            assert _chat(url, ask, key="another-key") == 401
            assert _chat(url, ask, key="the-key")["content"]
        finally:
            proc.kill()
            proc.wait()
        seen = [json.loads(line) for line in log.read_text().splitlines()]
        assert [(r["status"], r["auth"]) for r in seen] == [
            (401, "missing"),
            (401, "wrong"),
            (200, "ok"),
        ]
        assert "the-key" not in log.read_text()

    def test_only_the_admin_key_may_send_llamacpp_flags(self, tmp_path):
        """Lemonade's admin key: the API key may load, but not with GAIA's flags (#10220)."""
        proc, url = _start(
            tmp_path,
            "--catalog",
            "--model",
            GEMMA,
            "--api-key",
            "the-key",
            "--admin-key",
            "admin",
        )

        def load(key: str, **extra) -> tuple:
            request = urllib.request.Request(
                f"{url}/load",
                data=json.dumps({"model_name": GEMMA, **extra}).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as reply:
                    return reply.status, json.loads(reply.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        try:
            flags = {"llamacpp_args": "--no-mmap"}
            assert load("the-key")[0] == 200
            status, body = load("the-key", **flags)
            assert (status, body["code"]) == (403, "admin_required")
            assert load("admin", **flags)[0] == 200
            assert load("wrong", **flags)[0] == 401
        finally:
            proc.kill()
            proc.wait()

    def test_a_chat_is_logged_with_how_it_opens(self, tmp_path):
        """The harness suite tells the Agent UI's background titles apart by this."""
        log = tmp_path / "requests.jsonl"
        proc, url = _start(tmp_path, "--log", str(log))
        try:
            _chat(url, [{"role": "system", "content": "x" * 200}])
            _chat(url, [{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        finally:
            proc.kill()
            proc.wait()
        seen = [json.loads(line) for line in log.read_text().splitlines()]
        assert [r.get("opening") for r in seen] == ["x" * 80, "hi"]

    def test_a_named_key_header_is_checked_in_place_of_bearer(self, tmp_path):
        log = tmp_path / "requests.jsonl"
        proc, url = _start(
            tmp_path,
            "--api-key",
            "the-key",
            "--api-key-header",
            "api-key",
            "--log",
            str(log),
        )
        try:
            ask = [{"role": "user", "content": "hi"}]
            assert _chat(url, ask, key="the-key") == 401
            assert _chat(url, ask, headers={"api-key": "another-key"}) == 401
            assert _chat(url, ask, key="the-key", headers={"api-key": "the-key"}) == 401
            assert _chat(url, ask, headers={"api-key": "the-key"})["content"]
        finally:
            proc.kill()
            proc.wait()
        seen = [json.loads(line) for line in log.read_text().splitlines()]
        assert [(r["status"], r["auth"]) for r in seen] == [
            (401, "missing"),
            (401, "wrong"),
            (401, "wrong"),
            (200, "ok"),
        ]
        assert "the-key" not in log.read_text()

    @pytest.mark.parametrize("stream", [False, True])
    def test_a_scripted_turn_calls_the_tool_then_reports_its_result(
        self, tmp_path, stream
    ):
        script = tmp_path / "script.json"
        call = {"name": "write_file", "arguments": {"file_path": "a.txt"}}
        script.write_text(
            json.dumps(
                [
                    {
                        "when": "write-it",
                        "tool_calls": [call],
                        "then": "The tool said:",
                        "echo_results": True,
                    }
                ]
            )
        )
        proc, url = _start(tmp_path, "--script", str(script))
        try:
            asked = [{"role": "user", "content": "please write-it now"}]
            first = _chat(url, asked, stream=stream)
            function = first["tool_calls"][0]["function"]
            assert function["name"] == "write_file"
            assert json.loads(function["arguments"]) == {"file_path": "a.txt"}

            # Agents add a user-role note after a failed tool that quotes the request.
            after = asked + [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": first["tool_calls"],
                },
                {"role": "tool", "content": '{"status": "denied"}'},
                {
                    "role": "user",
                    "content": "TOOL FAILED while doing: please write-it now",
                },
            ]
            answer = _chat(url, after, stream=stream)["content"]
            assert answer.startswith("The tool said:") and "denied" in answer
            assert (
                "{" not in answer
            ), "braces in an answer read as a tool call to an agent"

            unscripted = _chat(
                url, [{"role": "user", "content": "hello"}], stream=stream
            )
            assert "tool_calls" not in unscripted
        finally:
            proc.kill()
            proc.wait()

    def test_a_scripted_delay_holds_the_reply(self, tmp_path):
        script = tmp_path / "script.json"
        script.write_text(json.dumps([{"when": "slow", "then": "Late.", "delay": 0.6}]))
        proc, url = _start(tmp_path, "--script", str(script))
        try:
            # monotonic() ticks every 15.6 ms on Windows before 3.13.
            started = time.perf_counter()
            assert (
                _chat(url, [{"role": "user", "content": "slow one"}])["content"]
                == "Late."
            )
            assert time.perf_counter() - started >= 0.6
        finally:
            proc.kill()
            proc.wait()


@contextlib.contextmanager
def _server(tmp_path: Path, *args: str, **env: str):
    """A fake started with extra arguments, stopped afterwards."""
    proc, url = _start(tmp_path, *args, **env)
    try:
        yield url
    finally:
        proc.kill()
        proc.wait()


def _post(url: str, path: str, body: dict):
    """(status, decoded body) of a POST, error statuses included."""
    request = urllib.request.Request(
        url + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


FLM = "gemma4-it-e4b-FLM"


class TestFlmBackendState:
    def test_an_installed_backend_lists_flm_models_and_takes_their_pull(self, tmp_path):
        with _server(
            tmp_path, "--catalog", "--model", FLM, FAKE_LEMONADE_NPU="1"
        ) as url:
            client = _client(url)
            info = client.get_system_info()
            assert info["recipes"]["flm"]["backends"]["npu"]["state"] == "installed"
            listed = [m["id"] for m in client.list_models(show_all=True)["data"]]
            assert FLM in listed
            status, _ = _post(url, "/pull", {"model_name": FLM})
            assert status == 200

    def test_a_backend_that_is_not_installed_hides_flm_models(self, tmp_path):
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            FLM,
            FAKE_LEMONADE_NPU="1",
            FAKE_LEMONADE_FLM_STATE="installable",
        ) as url:
            client = _client(url)
            info = client.get_system_info()
            assert info["recipes"]["flm"]["backends"]["npu"]["state"] == "installable"
            assert FLM not in [
                m["id"] for m in client.list_models(show_all=True)["data"]
            ]
            request = urllib.request.Request(url + "/models/" + FLM)
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(request, timeout=10)
            assert e.value.code == 404

    def test_a_backend_that_is_not_installed_refuses_the_pull_with_the_real_shape(
        self, tmp_path
    ):
        with _server(
            tmp_path,
            "--catalog",
            FAKE_LEMONADE_NPU="1",
            FAKE_LEMONADE_FLM_STATE="update_required",
        ) as url:
            status, text = _post(url, "/pull", {"model_name": FLM})
            assert status == 400
            assert "FLM backend" in json.loads(text)["error"]["message"]


class TestLoadFailure:
    def test_a_load_can_report_its_failure_inside_200(self, tmp_path):
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            GEMMA,
            "--model",
            "Qwen3.5-4B-GGUF",
            FAKE_LEMONADE_LOAD_ERROR=GEMMA,
        ) as url:
            status, text = _post(url, "/load", {"model_name": GEMMA})
            assert status == 200
            body = json.loads(text)
            assert body["status"] == "error" and "Failed to load" in body["message"]
            # Isolation: another model still loads.
            status, text = _post(url, "/load", {"model_name": "Qwen3.5-4B-GGUF"})
            assert status == 200 and json.loads(text)["status"] == "success"


class TestTokenize:
    def test_an_npu_model_answers_the_real_unsupported_operation(self, tmp_path):
        with _server(
            tmp_path,
            "--catalog",
            FAKE_LEMONADE_TOKENIZE_UNSUPPORTED=FLM,
        ) as url:
            status, text = _post(
                url, "/tokenize", {"model": FLM, "content": "hi there"}
            )
            assert status == 400
            error = json.loads(text)["error"]
            assert error["type"] == "unsupported_operation"
            # Isolation: a supported model still tokenizes.
            status, text = _post(
                url, "/tokenize", {"model": GEMMA, "content": "hi there"}
            )
            assert status == 200 and isinstance(json.loads(text)["tokens"], list)


class TestVersionAndCatalog:
    def test_a_lemonade_below_the_minimum_still_starts_and_reports_its_version(
        self, tmp_path
    ):
        with _server(tmp_path, "--lemonade-version", "0.0.1") as url:
            assert _client(url).health_check()["version"] == "0.0.1"

    def test_an_empty_catalog_lists_nothing_and_404s_a_model(self, tmp_path):
        with _server(tmp_path, "--catalog", FAKE_LEMONADE_EMPTY_CATALOG="1") as url:
            client = _client(url)
            assert client.list_models()["data"] == []
            assert client.list_models(show_all=True)["data"] == []
            request = urllib.request.Request(url + "/models/" + GEMMA)
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(request, timeout=10)
            assert e.value.code == 404


class TestGaiaReadsTheFailures:
    """GAIA's own decisions over the fake's failures, not only its endpoints."""

    def test_an_unsupported_flm_backend_is_unusable_to_gaia(self, tmp_path):
        from gaia.llm.model_device import recipe_unavailable_reason

        with _server(
            tmp_path,
            "--catalog",
            FAKE_LEMONADE_NPU="1",
            FAKE_LEMONADE_FLM_STATE="unsupported",
        ) as url:
            info = _client(url).get_system_info()
            reason = recipe_unavailable_reason("flm", info)
            assert reason and "NPU" in reason

    def test_gaia_refuses_the_large_model_on_an_old_lemonade(self, tmp_path):
        from gaia.llm.lemonade_client import (
            LARGE_DEFAULT_MODEL_NAME,
            lemonade_too_old_for,
        )

        with _server(tmp_path, "--lemonade-version", "2026.44.1") as url:
            why = lemonade_too_old_for(_client(url), LARGE_DEFAULT_MODEL_NAME)
            assert why and "2026.50.3" in why

    def test_the_installer_pull_path_sees_the_flm_refusal(self, tmp_path):
        # The same pull_model() that gaia init uses, not a raw endpoint call.
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            FLM,
            FAKE_LEMONADE_NPU="1",
            FAKE_LEMONADE_FLM_STATE="installable",
        ) as url:
            ok, _events, errors = _pull(_client(url), FLM)
            assert ok is False
            assert errors and "isn't ready (installable)" in errors[0][0]


class TestPromptCache:
    """FAKE_LEMONADE_PROMPT_CACHE: what each chat request had to read again."""

    LONG = "Rules. " * 400
    LOOM = "Qwen4-35B-A3B-Loom"

    @pytest.mark.parametrize("stream", [True, False])
    @pytest.mark.parametrize("tools", [True, False])
    def test_one_timed_reply_per_request(self, tmp_path, tools, stream):
        """Timing the reply must preserve the request options and /health contract."""
        log = tmp_path / "log.jsonl"
        script = tmp_path / "script.json"
        call = {"name": "list_files", "arguments": {"path": "."}}
        rule = {
            "when": "hello",
            "then": "Hello.",
            "tool_calls": [call] if tools else [],
        }
        script.write_text(json.dumps([rule]), encoding="utf-8")
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            GEMMA,
            "--log",
            str(log),
            "--script",
            str(script),
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_LOG_OPTIONS="1",
            FAKE_LEMONADE_PARALLEL="2",
        ) as url:
            status, _ = _post(
                url, "/load", {"model_name": GEMMA, "llamacpp_args": "--parallel 3"}
            )
            assert status == 200
            info = _client(url).health_check()["all_models_loaded"][0]
            assert info["parallel"] == {"requests": 2, "kv": "per_request"}
            assert info["recipe_options"]["llamacpp_args"] == "--parallel 3"
            status, answer = _post(
                url,
                "/chat/completions",
                {
                    "model": GEMMA,
                    "messages": self._chat("Rules.", "hello"),
                    "enable_thinking": False,
                    "stream": stream,
                },
            )
            assert status == 200
            assert ("list_files" if tools else "Hello.") in answer
            rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        request, reply = [r for r in rows if r["path"].endswith("/chat/completions")]
        assert request["options"]["enable_thinking"] is False
        assert request["method"] == "POST" and reply["method"] == "SENT"
        assert request["received"] == reply["received"]
        assert request["received"] <= reply["first_token"] <= reply["last_token"]

    def _reread(self, tmp_path, model, conversations, load=""):
        """Send each conversation in turn; how much of its prompt each one re-read."""
        log = tmp_path / "log.jsonl"
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            model,
            "--log",
            str(log),
            FAKE_LEMONADE_PROMPT_CACHE="1",
        ) as url:
            _post(url, "/load", {"model_name": model, "llamacpp_args": load})
            for messages in conversations:
                _post(url, "/chat/completions", {"model": model, "messages": messages})
        lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        return [x["reread_tokens"] for x in lines if "reread_tokens" in x]

    def _chat(self, *said):
        roles = ["system", *["user", "assistant"] * 5]
        return [{"role": r, "content": c} for r, c in zip(roles, said)]

    @pytest.mark.parametrize("evict", [True, False])
    def test_reloading_a_model_cannot_reuse_evicted_prompts(self, tmp_path, evict):
        second = "Qwen4-35B-A3B-GGUF"
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            GEMMA,
            "--model",
            second,
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_MAX_LLM="1",
        ) as url:

            def load(model):
                status, _ = _post(
                    url, "/load", {"model_name": model, "llamacpp_args": "--parallel 3"}
                )
                assert status == 200

            def ask():
                body = {"model": GEMMA, "messages": self._chat(self.LONG, "one")}
                status, response = _post(url, "/chat/completions", body)
                assert status == 200
                usage = json.loads(response)["usage"]["prompt_tokens_details"]
                return usage["cached_tokens"]

            load(GEMMA)
            assert ask() == 0
            assert ask() > 400
            if evict:
                load(second)
            else:
                assert _post(url, "/unload", {"model_name": GEMMA})[0] == 200
            load(GEMMA)
            assert ask() == 0

    @pytest.mark.parametrize("slots, kept", [(3, True), (1, False)])
    def test_slots_come_from_the_load(self, tmp_path, slots, kept):
        first = self._chat(self.LONG, "one")
        side = self._chat("Name this chat.", "one")
        second = self._chat(self.LONG, "one", "Not the reply it gave.", "two")
        load = f"--parallel {slots} --cache-ram 0"
        read = self._reread(tmp_path, GEMMA, [first, side, second], load)
        assert read[0] > 600
        assert (read[2] < 40) == kept

    @pytest.mark.parametrize("sent_back", [True, False])
    def test_loom_needs_its_reasoning_back(self, tmp_path, sent_back):
        reasoning = {"reasoning_content": "The user counts."}
        first = self._chat(self.LONG, "one")
        reply = {"role": "assistant", "content": "Fine."}
        said = {**reply, **reasoning} if sent_back else reply
        script = tmp_path / "script.json"
        rule = {"when": "o", "then": "Fine.", "reasoning": "The user counts."}
        script.write_text(json.dumps([rule]), encoding="utf-8")
        with _server(
            tmp_path,
            "--catalog",
            "--model",
            self.LOOM,
            "--script",
            str(script),
            FAKE_LEMONADE_PROMPT_CACHE="1",
        ) as url:
            for messages in (first, [*first, said, {"role": "user", "content": "two"}]):
                ask = {"model": self.LOOM, "messages": messages}
                _, got = _post(url, "/chat/completions", ask)
        cached = json.loads(got)["usage"]["prompt_tokens_details"]["cached_tokens"]
        assert cached > 400 if sent_back else cached == 0
