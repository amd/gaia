# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/check_npu_agent_chat.py: the NPU agent-chat job fails for the right reasons.

The job's hardware path runs only on an NPU runner, so these pin the verdicts
it reaches from what the backend and Lemonade say: the #6632 "Couldn't reach
the local LLM" turn fails, an answer from a GPU-loaded model fails, a Linux box
without the amdxdna driver fails naming what to provision, and a turn that
answers while its logs record a Lemonade 4xx/5xx or a traceback fails (#10121).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_npu_agent_chat as npu  # noqa: E402

MODEL = "gemma4-it-e4b-FLM"


def sse(*events):
    return [f"data: {json.dumps(e)}" for e in events] + ["data: [DONE]"]


# ── The turn ────────────────────────────────────────────────────────────


def test_a_streamed_answer_passes():
    result = npu.read_turn(
        sse(
            {"type": "status", "message": "Loading model"},
            {"type": "chunk", "content": "Hel"},
            {"type": "chunk", "content": "lo"},
            {"type": "answer", "content": "Hello there."},
            {"type": "done", "content": ""},
        )
    )
    assert result.answer == "Hello there."
    assert npu.turn_problems(result) == []


def test_chunks_alone_are_the_answer():
    result = npu.read_turn(
        sse({"type": "chunk", "content": " Hi. "}, {"type": "done", "content": ""})
    )
    assert result.answer == "Hi."
    assert npu.turn_problems(result) == []


def test_the_6632_turn_fails():
    # What the user saw: the agent's first model call never reached Lemonade.
    result = npu.read_turn(
        sse(
            {
                "type": "agent_error",
                "content": "Couldn't reach the local LLM. It may be loading or "
                "briefly busy (LemonadeNetworkError).",
            },
            {"type": "done", "content": ""},
        )
    )
    problems = npu.turn_problems(result)
    assert any("#6632" in p for p in problems)
    assert any("empty answer" in p for p in problems)


def test_an_unreachable_message_written_as_the_answer_still_fails():
    result = npu.read_turn(
        sse(
            {"type": "answer", "content": "Couldn't reach the local LLM."},
            {"type": "done", "content": ""},
        )
    )
    assert any("#6632" in p for p in npu.turn_problems(result))


@pytest.mark.parametrize("flag", ["failed", "cancelled"])
def test_a_turn_the_done_event_marks_failed_or_cancelled_fails(flag):
    # The reason reads like an answer and names no unreachable marker.
    result = npu.read_turn(
        sse({"type": "done", "content": "The model stopped responding.", flag: True})
    )
    problems = npu.turn_problems(result)
    assert any(f"ended {flag}" in p for p in problems), problems


def test_a_done_event_with_the_flags_false_still_passes():
    result = npu.read_turn(
        sse({"type": "done", "content": "Hi.", "failed": False, "cancelled": False})
    )
    assert npu.turn_problems(result) == []


def test_a_stream_cut_short_fails():
    result = npu.read_turn([f"data: {json.dumps({'type': 'chunk', 'content': 'Hi'})}"])
    assert any("without a done event" in p for p in npu.turn_problems(result))


def test_noise_lines_are_ignored():
    lines = [
        ": keepalive",
        "",
        "data: not json",
        *sse({"type": "done", "content": "Ok."}),
    ]
    result = npu.read_turn(lines)
    assert result.answer == "Ok." and result.done


# ── Where the model ran ─────────────────────────────────────────────────


def health(*entries):
    return {"status": "ok", "all_models_loaded": list(entries)}


def test_model_loaded_with_flm_passes():
    entry = {"model_name": MODEL, "recipe": "flm", "device": "npu"}
    assert npu.npu_load_problems(health(entry), MODEL) == []


def test_model_loaded_on_the_gpu_fails():
    entry = {"model_name": MODEL, "recipe": "llamacpp", "device": "gpu"}
    assert "not 'flm'" in npu.npu_load_problems(health(entry), MODEL)[0]


def test_model_not_loaded_names_what_is():
    entry = {"model_name": "Gemma-4-E4B-it-GGUF", "recipe": "llamacpp"}
    problem = npu.npu_load_problems(health(entry), MODEL)[0]
    assert "not loaded" in problem and "Gemma-4-E4B-it-GGUF" in problem


# ── Lemonade's NPU backend ──────────────────────────────────────────────


def system_info(state, message=""):
    return {
        "recipes": {
            "flm": {
                "display_name": "FastFlowLM NPU",
                "backends": {"npu": {"state": state, "message": message}},
            }
        }
    }


def test_installed_backend_passes():
    assert npu.flm_backend_problem(system_info("installed")) is None


@pytest.mark.parametrize("state", ["installable", "update_required"])
def test_backend_not_yet_installed_after_init_fails(state):
    assert state in npu.flm_backend_problem(system_info(state))


def test_unsupported_backend_names_lemonades_reason():
    problem = npu.flm_backend_problem(system_info("unsupported", "No NPU detected"))
    assert "Ryzen AI NPU" in problem and "No NPU detected" in problem


# ── The untested NPU models GAIA offers ─────────────────────────────────

QWEN4_NPU = "qwen4-35b-a3b-FLM"


def catalog(**changes):
    entry = {
        "id": QWEN4_NPU,
        "recipe": "flm",
        "labels": ["vision", "reasoning", "tool-calling", "chat"],
        **changes,
    }
    return {"data": [{"id": "gemma4-it-e4b-FLM", "recipe": "flm"}, entry]}


def test_the_check_covers_qwen4_on_the_npu():
    from gaia.llm.lemonade_client import NPU_OPTIONAL_CHAT_MODELS

    assert QWEN4_NPU in NPU_OPTIONAL_CHAT_MODELS


def test_a_lemonade_that_lists_the_optional_npu_model_passes():
    assert npu.optional_npu_catalog_problems(catalog()) == []


def test_a_lemonade_that_dropped_the_optional_npu_model_fails():
    problem = npu.optional_npu_catalog_problems(catalog(id="qwen4-renamed-FLM"))[0]
    assert QWEN4_NPU in problem and "NPU_OPTIONAL_CHAT_MODELS" in problem


def test_the_optional_npu_model_on_another_engine_fails():
    problems = npu.optional_npu_catalog_problems(catalog(recipe="llamacpp"))
    assert "not 'flm'" in problems[0]


def test_the_optional_npu_model_without_tool_calling_fails():
    problems = npu.optional_npu_catalog_problems(catalog(labels=["chat", "vision"]))
    assert "tool-calling" in problems[0]


@pytest.mark.parametrize("support,bad", [("untested", False), ("verified", True)])
def test_the_agent_ui_must_show_the_optional_npu_model_as_untested(support, bad):
    rows = {"models": [{"id": QWEN4_NPU, "support": support}]}
    assert bool(npu.optional_npu_offer_problems(rows)) is bad


def test_a_pc_the_agent_ui_offers_no_optional_npu_model_passes():
    rows = {"models": [{"id": "gemma4-it-e4b-FLM", "support": "verified"}]}
    assert npu.optional_npu_offer_problems(rows) == []


# ── The Linux driver ────────────────────────────────────────────────────


def test_linux_without_amdxdna_names_both_gaps(tmp_path):
    problems = npu.linux_npu_problems(tmp_path)
    assert any("amdxdna" in p for p in problems)
    assert any("/dev/accel" in p for p in problems)


def test_linux_with_the_driver_passes(tmp_path):
    (tmp_path / "sys" / "module" / "amdxdna").mkdir(parents=True)
    (tmp_path / "dev" / "accel").mkdir(parents=True)
    (tmp_path / "dev" / "accel" / "accel0").touch()
    (tmp_path / "lib" / "firmware" / "amdnpu" / "17f0_10").mkdir(parents=True)
    (tmp_path / "lib" / "firmware" / "amdnpu" / "17f0_10" / "npu.sbin").touch()
    assert npu.linux_npu_problems(tmp_path) == []
    facts = npu.linux_npu_facts(tmp_path)
    assert facts["amdxdna_loaded"] is True
    assert facts["accel_nodes"] == [str(Path("dev/accel/accel0"))]
    assert facts["firmware"] == [str(Path("17f0_10/npu.sbin"))]


def test_the_driver_help_says_what_to_provision():
    for need in ("amdxdna", "/lib/firmware/amdnpu", "/dev/accel", "flm:npu"):
        assert need in npu.LINUX_DRIVER_HELP


# ── The run's guards ────────────────────────────────────────────────────


def test_refuses_without_gaia_home(monkeypatch):
    monkeypatch.delenv("GAIA_HOME", raising=False)
    with pytest.raises(npu.CheckFailed, match="GAIA_HOME is not set"):
        npu._check_gaia_home()  # pylint: disable=protected-access


def test_refuses_a_used_gaia_home(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    with pytest.raises(npu.CheckFailed, match="not empty"):
        npu._check_gaia_home()  # pylint: disable=protected-access


def test_sidecar_logs_are_found_under_the_agents_dir(tmp_path):
    log = tmp_path / "agents" / "gaia" / "logs" / "sidecar-51234.log"
    log.parent.mkdir(parents=True)
    log.touch()
    assert npu.sidecar_logs(tmp_path) == [log]
    assert npu.sidecar_logs(tmp_path / "elsewhere") == []


def test_the_real_cause_behind_couldnt_reach_is_read_from_the_sidecar_log(tmp_path):
    # #6632: a 500 model_load_error surfaced to the user as "Couldn't reach".
    log = tmp_path / "agents" / "gaia" / "logs" / "sidecar-51234.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "INFO turn started\n"
        'ERROR Request failed with status 500: {"error": {"type": '
        '"model_load_error", "message": "FLM NPU validation failed"}}\n',
        encoding="utf-8",
    )
    (line,) = npu.sidecar_request_failures(tmp_path)
    assert "model_load_error" in line and line.startswith("sidecar-51234.log")


# ── The run's logs ──────────────────────────────────────────────────────


def write_log(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_lemonade_400_in_the_gaia_log_fails(tmp_path):
    # #10089: every NPU turn measured context with /tokenize, which FLM 400s.
    write_log(
        tmp_path,
        "gaia.log",
        "INFO turn started\n"
        "HTTP Request: POST http://localhost:13305/api/v1/tokenize "
        '"HTTP/1.1 400 Bad Request"\n',
    )
    (problem,) = npu.check_logs(tmp_path)
    assert problem.startswith("gaia.log:2:")
    assert "HTTP 400" in problem and "tokenize" in problem


def test_httpx_client_error_wording_also_fails(tmp_path):
    write_log(
        tmp_path,
        "gaia.log",
        "Client error '400 Bad Request' for url "
        "'http://localhost:13305/api/v1/tokenize'\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 400" in problem and "tokenize" in problem


def test_a_server_error_wording_also_fails(tmp_path):
    write_log(
        tmp_path,
        "gaia.log",
        "Server error '503 Service Unavailable' for url "
        "'http://127.0.0.1:13305/api/v1/chat/completions'\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 503" in problem and "chat/completions" in problem


def test_a_traceback_in_the_backend_log_fails(tmp_path):
    write_log(
        tmp_path,
        "backend.log",
        'INFO: 127.0.0.1:1234 - "POST /api/chat/send HTTP/1.1" 500 Internal Server Error\n'
        "Traceback (most recent call last):\n"
        '  File "gaia/ui/routers/chat.py", line 1, in send\n'
        "RuntimeError: boom\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert problem.startswith("backend.log:2:")
    assert "Python traceback" in problem


def test_lemonades_own_400_line_fails(tmp_path):
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        "[Error] (Server) Error 400: POST /api/v1/tokenize\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 400" in problem and "POST /api/v1/tokenize" in problem


def test_a_traceback_in_a_sidecar_log_fails(tmp_path):
    write_log(
        tmp_path,
        "agents/gaia/logs/sidecar-1.log",
        "INFO turn started\n"
        "Traceback (most recent call last):\n"
        '  File "gaia/ui/turn_insights.py", line 256, in context_state\n'
        "TypeError: GaiaAgent.context_state() returned None, not a dict\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert problem.startswith("agents/gaia/logs/sidecar-1.log:2:")
    assert "Python traceback" in problem


def test_the_known_harmless_unload_404_is_allowed(tmp_path):
    # unload_model(ignore_if_not_loaded=True) asks for a model that may already
    # be gone; Lemonade 404s, and the caller treats it as "nothing to unload".
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        "[Error] (Server) Error 404: POST /api/v1/unload\n"
        "[Error] (Server) 404 Not Found details - Body length: 42\n",
    )
    assert npu.check_logs(tmp_path) == []


CANCELLED = (
    "[Warn] (WrappedServer) Non-streaming request aborted due to client "
    "disconnect\n"
    '[Error] (Server) Backend returned error response: {"message":"Request '
    'cancelled by client","type":"invalid_request"}\n'
)


def test_a_chat_the_client_cancelled_is_allowed(tmp_path):
    # Lemonade logs a hung-up client as a 400; the server did nothing wrong.
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        CANCELLED + "[Error] (Server) Error 400: POST /api/v1/chat/completions\n"
        "[Error] (Server) 400 Bad Request details - Body length: 1203\n",
    )
    assert npu.check_logs(tmp_path) == []


def test_a_chat_400_without_a_cancellation_is_reported(tmp_path):
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        CANCELLED + "[Info] (Server) something in between\n"
        "[Error] (Server) Error 400: POST /api/v1/chat/completions\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 400 to POST /api/v1/chat/completions" in problem


def test_a_cancellation_does_not_excuse_another_error(tmp_path):
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        CANCELLED + "[Error] (Server) Error 500: POST /api/v1/chat/completions\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 500" in problem


def test_an_httpx_unload_404_is_reported_not_allowed(tmp_path):
    # The httpx line carries no HTTP method, so a GET 404 would look the same;
    # only the requests-based Lemonade line is known harmless.
    write_log(
        tmp_path,
        "gaia.log",
        "HTTP Request: POST http://127.0.0.1:13305/api/v1/unload "
        '"HTTP/1.1 404 Not Found"\n',
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 404" in problem and "unload" in problem


def test_an_unload_with_another_status_is_not_allowed(tmp_path):
    write_log(
        tmp_path,
        "gaia.log",
        "HTTP Request: POST http://127.0.0.1:13305/api/v1/unload "
        '"HTTP/1.1 500 Internal Server Error"\n',
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 500" in problem and "unload" in problem


def test_the_allowlist_does_not_hide_another_lemonade_404(tmp_path):
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        "[Error] (Server) Error 404: POST /api/v1/load\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "POST /api/v1/load" in problem


def test_a_model_lookup_404_is_not_allowed(tmp_path):
    # get_model_details() asks GET /models/<id>. Nothing in `gaia init
    # --force-models` calls it, so a 404 there is a real missing model, not the
    # harmless unload; the allowlist must not grow a GET entry to hide it.
    write_log(
        tmp_path,
        "lemonade/lemond.log",
        "[Error] (Server) Error 404: GET /api/v1/models/Gemma-4-E4B-it-GGUF\n",
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "GET /api/v1/models/Gemma-4-E4B-it-GGUF" in problem


def test_a_404_from_another_service_is_ignored(tmp_path):
    write_log(
        tmp_path,
        "gaia.log",
        "HTTP Request: GET https://api.github.com/repos/amd/gaia/releases "
        '"HTTP/1.1 404 Not Found"\n',
    )
    assert npu.check_logs(tmp_path) == []


def test_another_services_api_v1_error_is_ignored(tmp_path):
    # Only a local Lemonade owns /api/v1 here; a remote host's is its own API.
    write_log(
        tmp_path,
        "gaia.log",
        "HTTP Request: GET https://api.example.com/api/v1/widgets "
        '"HTTP/1.1 503 Service Unavailable"\n'
        "Client error '500 Internal Server Error' for url "
        "'https://api.example.com/api/v1/widgets'\n",
    )
    assert npu.check_logs(tmp_path) == []


def test_lemonade_on_ipv6_loopback_fails(tmp_path):
    write_log(
        tmp_path,
        "gaia.log",
        "HTTP Request: POST http://[::1]:13305/api/v1/tokenize "
        '"HTTP/1.1 400 Bad Request"\n',
    )
    (problem,) = npu.check_logs(tmp_path)
    assert "HTTP 400" in problem and "tokenize" in problem


def test_a_clean_run_with_a_200_passes(tmp_path):
    write_log(tmp_path, "gaia.log", "INFO all good\n")
    write_log(
        tmp_path,
        "backend.log",
        'INFO: 127.0.0.1:1234 - "POST /api/chat/send HTTP/1.1" 200 OK\n',
    )
    assert npu.check_logs(tmp_path) == []


def test_logs_are_read_recursively_and_sorted(tmp_path):
    write_log(tmp_path, "b/gaia.log", "Traceback (most recent call last):\n")
    write_log(tmp_path, "a/sidecar.log", "Traceback (most recent call last):\n")
    problems = npu.check_logs(tmp_path)
    assert [p.split(":", 1)[0] for p in problems] == [
        "a/sidecar.log",
        "b/gaia.log",
    ]


def test_collecting_logs_replaces_an_earlier_runs_copies(tmp_path):
    # A rerun into the same --logs must not rescan the old run's failures.
    home = tmp_path / "home"
    write_log(home, "gaia.log", "INFO new run\n")
    logs = tmp_path / "logs"
    write_log(logs, "gaia_home/gaia.log", "Traceback (most recent call last):\n")
    write_log(logs, "gaia_home/stale.log", "Traceback (most recent call last):\n")
    npu._collect_logs(home, logs)  # pylint: disable=protected-access
    assert (logs / "gaia_home" / "gaia.log").read_text(encoding="utf-8") == (
        "INFO new run\n"
    )
    assert not (logs / "gaia_home" / "stale.log").exists()


def test_a_missing_log_directory_fails(tmp_path):
    problems = npu.check_logs(tmp_path / "absent")
    assert problems and "not a directory" in problems[0]


def test_a_log_directory_with_no_logs_fails(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "notes.txt").write_text("not a log\n", encoding="utf-8")
    problems = npu.check_logs(tmp_path)
    assert problems and "nothing to check" in problems[0]


def test_the_check_logs_cli_mode_fails_on_a_traceback(tmp_path, capsys):
    write_log(tmp_path, "gaia.log", "Traceback (most recent call last):\n")
    assert npu.main(["--check-logs", str(tmp_path)]) == 1
    assert "::error::log: gaia.log:1: a Python traceback" in capsys.readouterr().out


def test_the_check_logs_cli_mode_passes_a_clean_run(tmp_path, capsys):
    write_log(tmp_path, "gaia.log", "INFO all good\n")
    assert npu.main(["--check-logs", str(tmp_path)]) == 0
    assert "no Lemonade HTTP errors" in capsys.readouterr().out


def test_the_check_logs_cli_mode_refuses_an_empty_directory(capsys):
    # An unset shell variable expands to "", which Path() would read as the
    # current directory, so an empty value must be an error, not a root scan.
    with pytest.raises(SystemExit) as excinfo:
        npu.main(["--check-logs", ""])
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "--check-logs" in err and "directory" in err


def _a_good_turn_over_fake_services(monkeypatch, home, logs):
    """Patch every hardware call so run() reaches its final verdict."""

    monkeypatch.setattr(npu, "_check_gaia_home", lambda: home)
    monkeypatch.setattr(npu, "linux_npu_facts", lambda: {})
    monkeypatch.setattr(npu, "linux_npu_problems", lambda: [])
    monkeypatch.setattr(npu.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(npu, "_run", lambda *args, **kwargs: "")
    monkeypatch.setattr(npu, "_lemonade", lambda: ("http://lemonade", {}))
    monkeypatch.setattr(npu, "flm_backend_problem", lambda info: None)
    monkeypatch.setattr(npu, "_wait_for_backend", lambda base, proc: None)
    monkeypatch.setattr(
        npu,
        "_send_turn",
        lambda base, model: npu.TurnResult(answer="Hello.", done=True),
    )
    monkeypatch.setattr(npu, "_get_json", lambda url, headers=None: {"owner": "gaia"})
    monkeypatch.setattr(npu, "npu_load_problems", lambda health, model: [])
    monkeypatch.setattr(npu, "optional_npu_catalog_problems", lambda models: [])
    monkeypatch.setattr(npu, "sidecar_logs", lambda gaia_home: [gaia_home / "gaia.log"])
    monkeypatch.setattr(npu.subprocess, "Popen", lambda *args, **kwargs: object())
    monkeypatch.setattr(npu, "_stop", lambda proc: [])
    return argparse.Namespace(
        model=MODEL,
        also_llm_model="",
        port=4317,
        logs=str(logs),
        force_models=False,
    )


def test_a_run_that_answers_but_logs_a_traceback_fails(monkeypatch, tmp_path):
    # #10089: the turn answered while the log held a traceback, and the NPU
    # check stayed green. The answer is no longer enough on its own.
    home = tmp_path / "home"
    home.mkdir()
    write_log(
        home, "gaia.log", "INFO turn started\nTraceback (most recent call last):\n"
    )
    args = _a_good_turn_over_fake_services(monkeypatch, home, tmp_path / "logs")
    with pytest.raises(npu.CheckFailed, match="logs record failures"):
        npu.run(args)


def test_a_run_that_answers_with_clean_logs_passes(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    write_log(home, "gaia.log", "INFO all good\n")
    args = _a_good_turn_over_fake_services(monkeypatch, home, tmp_path / "logs")
    npu.run(args)


# ── Console output ──────────────────────────────────────────────────────


def test_echoing_non_ascii_output_survives_a_cp1252_console(monkeypatch, capfd):
    import io

    raw = io.BytesIO()
    monkeypatch.setattr(
        sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    )
    npu._utf8_stdout()
    print("✅ Ready → 128K ─────", flush=True)
    assert "Ready" in raw.getvalue().decode("utf-8")
