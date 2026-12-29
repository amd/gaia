# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The gaiacpp client against a stand-in gaiacpp that misbehaves on request.

The real binary: tests/integration/test_gaiacpp_client.py.
"""

import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

from gaia.gaiacpp_client import (
    GaiacppError,
    GaiacppExitedError,
    GaiacppNotFoundError,
    GaiacppProtocolError,
    GaiacppTimeoutError,
    Session,
    find_gaiacpp,
    run,
    session,
)

_FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_gaiacpp.py"


def _fake_module():
    spec = importlib.util.spec_from_file_location("fake_gaiacpp", _FAKE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _full_harness(monkeypatch):
    # The protocol stub does not implement a native --help capability probe.
    # Keep the auto hardware profile deterministic on low-RAM CI machines.
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "64")


@pytest.fixture
def fake(tmp_path):
    return _fake_module().launcher(tmp_path)


def _session(fake, mode="", **kwargs):
    return Session(binary=fake, env={"FAKE_GAIACPP_MODE": mode}, **kwargs)


# -- finding the binary -------------------------------------------------------


def test_a_named_binary_that_is_missing_is_an_error(tmp_path):
    with pytest.raises(GaiacppNotFoundError, match="is not a file"):
        find_gaiacpp(tmp_path / "nope")


def test_no_installed_gaiacpp_says_where_it_looked_and_how_to_get_one(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("GAIA_GAIACPP_PATH", raising=False)
    with pytest.raises(GaiacppNotFoundError) as e:
        find_gaiacpp()
    message = str(e.value)
    assert str(tmp_path) in message
    assert "GAIA_GAIACPP_PATH" in message
    assert "https://amd-gaia.ai" in message


def test_the_env_path_is_used(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(fake))
    assert find_gaiacpp() == fake


# -- one-shot -----------------------------------------------------------------


def test_a_routed_step_arrives_before_the_child_exits(tmp_path):
    from gaia.gaiacpp_client.oneshot import run_record

    marker = tmp_path / "seen"
    prompt = "x" * 200_000
    script = """
import json, sys, time
from pathlib import Path
sys.stderr.write("!" * 200000)
step = {"schema": "gaiacpp.step/1", "step": 1, "args": sys.stdin.read()[:3]}
print(json.dumps(step), flush=True)
while not Path(sys.argv[1]).exists():
    time.sleep(0.01)
print(json.dumps({"type": "result", "status": "success", "result": "done"}))
"""
    steps = []

    def receive(event):
        steps.append(event)
        marker.touch()

    result = run_record(
        [sys.executable, "-c", script, str(marker)],
        prompt=prompt,
        timeout=15,
        on_step=receive,
    )
    assert steps == [{"schema": "gaiacpp.step/1", "step": 1, "args": "xxx"}]
    assert result.ok and result.answer == "done"


@pytest.mark.parametrize(
    "lines",
    [
        ["not json"],
        ['{"type":"unknown"}'],
        ['{"type":"result","status":"success"}', '{"schema":"gaiacpp.step/1"}'],
        ['{"schema":"gaiacpp.step/1"}'],
    ],
)
def test_a_routed_stream_needs_steps_then_one_final_record(lines):
    from gaia.gaiacpp_client.oneshot import run_record

    script = "import sys; print(*sys.argv[1:], sep='\\n')"
    with pytest.raises(GaiacppProtocolError):
        run_record([sys.executable, "-c", script, *lines], on_step=lambda _: None)


def test_a_stalled_routed_stream_obeys_the_turn_timeout():
    from gaia.gaiacpp_client.oneshot import run_record

    with pytest.raises(GaiacppTimeoutError):
        run_record(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            prompt="x" * 200_000,
            timeout=0.5,
            on_step=lambda _: None,
        )


def test_a_routed_stream_reports_argument_errors_before_stdin_is_read():
    from gaia.gaiacpp_client.oneshot import run_record

    script = "import sys; print('unknown flag', file=sys.stderr); sys.exit(2)"
    with pytest.raises(GaiacppExitedError, match="unknown flag"):
        run_record(
            [sys.executable, "-c", script],
            prompt="x" * 200_000,
            on_step=lambda _: None,
        )


def test_run_sends_the_prompt_last_after_a_double_dash(fake, tmp_path):
    result = run(
        "-not a flag",
        model="some-model",
        base_url="http://127.0.0.1:9/api/v1",
        cwd=tmp_path,
        args=["--no-web"],
        binary=fake,
    )
    assert result.ok and result.status == "success" and result.exit_code == 0
    argv = json.loads(result.answer[len("argv=") :])
    assert argv[:4] == ["-p", "--output-format", "json", "--deny-gated"]
    assert argv[-2:] == ["--", "-not a flag"]
    assert argv[4:-2] == [
        "--model",
        "some-model",
        "--base-url",
        "http://127.0.0.1:9/api/v1",
        "--cwd",
        str(tmp_path),
        "--no-web",
    ]


def test_run_reports_a_failed_run_without_raising(fake):
    result = run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": "failed"})
    assert not result.ok
    assert result.status == "error" and result.exit_code == 1
    assert result.error_kind == "model_unreachable"
    assert result.answer == "The model server did not answer."


@pytest.mark.parametrize("supported", [False, True])
def test_run_keeps_the_native_error_and_only_suggests_a_needed_update(
    fake, monkeypatch, supported
):
    from gaia.daemon.sidecars import fetch

    monkeypatch.setattr(
        fetch,
        "native_flagship_flags",
        lambda binary: {"--deny-gated"} if supported else {"--model"},
    )
    with pytest.raises(GaiacppExitedError, match="unknown option --nope") as exc:
        run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": "usage"})
    assert exc.value.returncode == 2
    assert "unknown option --nope" in exc.value.stderr
    assert ("gaia agent-program download" in str(exc.value)) is not supported
    assert ("binary=" in str(exc.value)) is not supported
    assert "gaia agent-program download" not in exc.value.stderr


def test_run_preserves_the_native_error_if_the_help_probe_fails(fake, monkeypatch):
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import PlatformError

    def unreadable(binary):
        raise PlatformError("could not read flags")

    monkeypatch.setattr(fetch, "native_flagship_flags", unreadable)
    with pytest.raises(GaiacppExitedError, match="unknown option --nope") as exc:
        run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": "usage"})
    assert exc.value.returncode == 2
    assert "could not read flags" in str(exc.value)
    assert "gaia agent-program download" not in str(exc.value)


@pytest.mark.parametrize("mode", ["garbage", "two_lines"])
def test_run_refuses_output_that_is_not_one_record(fake, mode):
    with pytest.raises(GaiacppProtocolError):
        run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": mode})


def test_run_stops_a_run_that_outlives_its_timeout(fake):
    started = time.monotonic()
    with pytest.raises(GaiacppTimeoutError):
        run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": "sleep"}, timeout=2)
    assert time.monotonic() - started < 30


def test_run_reports_a_crash_as_an_exit_not_a_protocol_error(fake):
    with pytest.raises(GaiacppExitedError, match="exit code 139") as e:
        run("hi", binary=fake, env={"FAKE_GAIACPP_MODE": "crash"})
    assert e.value.returncode == 139
    assert "Segmentation fault" in e.value.stderr


@pytest.mark.parametrize("prompt", ["", "   ", None])
def test_run_refuses_an_empty_prompt(fake, prompt):
    with pytest.raises(ValueError):
        run(prompt, binary=fake)


# -- session ------------------------------------------------------------------


def test_a_session_keeps_one_child_across_turns(fake):
    with _session(fake) as agent:
        assert agent.info["model_id"] == "fake-model"
        first = agent.ask("one")
        second = agent.ask("two")
    assert (first.answer, second.answer) == ("echo: one", "echo: two")
    assert first.ok and first.error is None and first.usage == {"steps": 1}
    assert [e["type"] for e in first.events] == ["token", "final"]


def test_stream_yields_events_and_ends_on_the_terminal_one(fake):
    with _session(fake) as agent:
        types = [e["type"] for e in agent.stream("hi")]
    assert types == ["token", "final"]


def test_an_error_event_ends_the_turn_as_not_ok(fake):
    with _session(fake, "error_turn") as agent:
        turn = agent.ask("hi")
        assert not turn.ok and turn.answer == ""
        assert turn.error == "The model server did not answer."
        # The session is still usable after a failed turn.
        assert not agent.ask("again").ok


def test_login_code_is_live_only_and_needs_a_display(fake):
    shown = []
    with _session(fake, "device_login", on_confirmation=lambda _: "allow") as agent:
        assert agent.ask("login").answer == "deny:c-1"
    with _session(
        fake,
        "device_login",
        on_confirmation=lambda _: "allow",
        on_device_login=shown.append,
    ) as agent:
        turn = agent.ask("login")
        assert turn.answer == "allow:c-1"
        assert [event["message"] for event in shown] == ["Enter TEST-1234"]
        assert "TEST-1234" not in str(turn.events)


def test_an_approval_nobody_handles_is_denied(fake):
    with _session(fake, "confirm") as agent:
        assert agent.ask("write it").answer == "deny:c-1"


@pytest.mark.parametrize("decision", ["allow", "always", "deny"])
def test_the_handlers_decision_is_sent_with_the_confirm_id(fake, decision):
    seen = []

    def handler(event):
        seen.append(event)
        return decision

    with _session(fake, "confirm", on_confirmation=handler) as agent:
        assert agent.ask("write it").answer == f"{decision}:c-1"
    assert seen[0]["summary"] == "Write hello.txt"


def test_a_handler_that_returns_nonsense_denies_and_raises(fake):
    with _session(fake, "confirm", on_confirmation=lambda e: "sure") as agent:
        with pytest.raises(ValueError, match="approval was denied"):
            agent.ask("write it")


def test_a_turn_past_its_timeout_is_cancelled_and_the_session_survives(fake):
    with _session(fake, "hang") as agent:
        with pytest.raises(GaiacppTimeoutError, match="was cancelled"):
            agent.ask("hi", timeout=1)
        with pytest.raises(GaiacppTimeoutError):
            agent.ask("still here", timeout=1)


def test_a_turn_that_ignores_cancel_gets_its_child_stopped(fake, monkeypatch):
    monkeypatch.setattr(session, "CANCEL_GRACE_S", 1.0)
    with _session(fake, "deaf") as agent:
        with pytest.raises(GaiacppTimeoutError):
            agent.ask("hi", timeout=1)
        with pytest.raises(GaiacppExitedError, match="has ended"):
            agent.ask("anyone?")


def test_a_reader_that_stops_early_does_not_leak_events_into_the_next_turn(fake):
    with _session(fake, "hang") as agent:
        for event in agent.stream("first"):
            assert event["type"] == "status"
            break
        events = []
        for event in agent.stream("second"):
            events.append(event)
            agent.cancel()
        assert [e["type"] for e in events] == ["status", "final"]


def test_a_stream_nobody_reads_starts_no_turn(fake):
    with _session(fake) as agent:
        agent.stream("never read")
        assert agent.ask("read").answer == "echo: read"


def test_a_child_that_dies_mid_turn_raises_with_its_last_words(fake):
    with _session(fake, "die") as agent:
        with pytest.raises(GaiacppExitedError) as e:
            agent.ask("hi")
        assert e.value.returncode == 7
        assert "the model fell over" in e.value.stderr
        with pytest.raises(GaiacppExitedError):
            agent.ask("again")


def test_an_exit_waits_for_the_stderr_reader(fake, monkeypatch):
    from gaia.gaiacpp_client._binary import StderrTail

    drain = StderrTail.drain

    def slow_reader(self, stream):
        # Reproduce the order that occurs under load. The child has exited
        # and stdout has reached EOF before stderr publishes its final line.
        data = stream.read()
        time.sleep(0.1)
        drain(self, io.BytesIO(data))

    monkeypatch.setattr(StderrTail, "drain", slow_reader)
    with _session(fake, "die") as agent:
        with pytest.raises(GaiacppExitedError) as error:
            agent.ask("hi")
        assert error.value.returncode == 7
        assert "the model fell over" in error.value.stderr
        assert "the model fell over" in str(error.value)


def test_a_line_that_is_not_json_is_a_protocol_error(fake):
    with _session(fake, "garbage") as agent:
        with pytest.raises(GaiacppProtocolError, match="not JSON"):
            agent.ask("hi")


def test_a_start_up_error_event_is_raised(fake):
    with pytest.raises(GaiacppExitedError, match="could not start: no model"):
        _session(fake, "error_start").start()


def test_a_child_that_dies_at_start_is_reported(fake):
    with pytest.raises(GaiacppExitedError) as e:
        _session(fake, "die_at_start").start()
    assert "boom" in e.value.stderr


def test_a_child_that_never_speaks_times_out_at_start(fake):
    agent = _session(fake, "silent_start", start_timeout=1)
    with pytest.raises(GaiacppTimeoutError):
        agent.start()


def test_using_a_session_before_start_or_starting_twice_is_an_error(fake):
    agent = _session(fake)
    with pytest.raises(GaiacppError, match="not started"):
        agent.ask("hi")
    agent.start()
    try:
        with pytest.raises(GaiacppError, match="already started"):
            agent.start()
    finally:
        agent.close()
    agent.close()


def test_a_closed_session_cannot_be_started_or_used_again(fake):
    agent = _session(fake)
    agent.start()
    agent.close()
    with pytest.raises(GaiacppError, match="closed"):
        agent.start()
    # What another thread's Stop button would hit after shutdown.
    with pytest.raises(GaiacppExitedError, match="closed"):
        agent.cancel()
    with pytest.raises(GaiacppExitedError, match="closed"):
        agent.ask("hi")


def test_a_handler_that_raises_leaves_the_session_usable(fake):
    calls = []

    def handler(event):
        calls.append(event)
        if len(calls) == 1:
            raise RuntimeError("the UI went away")
        return "allow"

    with _session(fake, "confirm", on_confirmation=handler) as agent:
        with pytest.raises(RuntimeError, match="the UI went away"):
            agent.ask("write it")
        # The unanswered approval was refused, not left to answer this turn.
        assert agent.ask("write it again").answer == "allow:c-1"


def test_close_from_another_thread_ends_a_turn_being_read(fake):
    import threading

    with _session(fake, "deaf") as agent:
        reading = agent.stream("hi")
        assert next(reading)["type"] == "status"
        threading.Timer(0.5, agent.close).start()
        with pytest.raises(GaiacppError):
            for _ in reading:
                pass


def test_a_second_turn_while_one_is_being_read_is_refused(fake):
    with _session(fake, "hang") as agent:
        reading = agent.stream("first")
        next(reading)
        with pytest.raises(GaiacppError, match="already running"):
            next(agent.stream("second"))
        reading.close()


def test_a_bad_decision_is_refused_before_it_is_sent(fake):
    with _session(fake) as agent:
        with pytest.raises(ValueError):
            agent.decide("c-1", "bypass")


def test_public_client_is_the_native_wrapper():
    gaiapy = pytest.importorskip("gaiapy")

    assert gaiapy.run is run
    assert gaiapy.Session is Session


def test_start_requires_status(fake):
    with pytest.raises(GaiacppProtocolError, match="status"):
        _session(fake, "bad_start").start()


def test_a_busy_queue_cannot_extend_the_deadline(fake):
    agent = _session(fake)
    agent._events.put(b'{"type":"status"}')
    with pytest.raises(GaiacppTimeoutError):
        agent._next_event(time.monotonic() - 1)


def test_registry_does_not_drop_unknown_options_or_path_limits(tmp_path):
    gaiapy = pytest.importorskip("gaiapy")

    factory = gaiapy.build_gaia().factory
    with pytest.raises(ValueError, match="identity"):
        factory(namespaced_agent_id="installed:someone-else")
    with pytest.raises(TypeError, match="unknown_option"):
        factory(unknown_option=True)
    with pytest.raises(ValueError, match="allowed_paths"):
        factory(allowed_paths=[])
    with pytest.raises(ValueError, match="GAIA_ALLOWED_PATHS"):
        factory(allowed_paths=[tmp_path], env={"GAIA_ALLOWED_PATHS": str(tmp_path)})


def test_allowed_paths_reach_the_engine(tmp_path, monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **kwargs: kwargs)
    folders = [tmp_path / "one", tmp_path / "two"]
    for folder in folders:
        folder.mkdir()

    launch = GaiaAgentConfig(allowed_paths=folders).session()

    roots = [str(folder.resolve()) for folder in folders]
    args = launch["args"]
    assert launch["env"]["GAIA_ALLOWED_PATHS"] == os.pathsep.join(roots)
    assert [args[i + 1] for i, a in enumerate(args) if a == "--allow-dir"] == roots


@pytest.mark.parametrize("path", ["", "a\0b", b"bytes.txt"])
def test_sdk_refuses_invalid_refresh_paths_before_sending_a_control(fake, path):
    with _session(fake) as agent:
        with pytest.raises(ValueError, match="file_path"):
            agent.reindex_file(path)
        assert agent.ask("hello").ok


def test_sdk_document_control_does_not_consume_a_turn_or_an_unrelated_status(
    fake, monkeypatch
):
    with _session(fake) as agent:
        agent.info["document_controls"] = True
        agent._in_turn = True
        with pytest.raises(GaiacppError, match="between turns"):
            agent.stop_watching()
        agent._in_turn = False
        sent = []
        monkeypatch.setattr(agent, "_write", sent.append)
        monkeypatch.setattr(
            agent,
            "_next_event",
            lambda _: {
                "type": "status",
                "document_control": "reindex_file",
                "path": "other.txt",
                "ok": True,
            },
        )
        with pytest.raises(GaiacppProtocolError, match="reindex_file"):
            agent.reindex_file(Path("notes.txt"))
        assert sent == [{"gaia_control": "reindex_file", "path": "notes.txt"}]


def test_sdk_keeps_a_single_native_session_and_checks_its_capabilities(fake):
    gaiapy = pytest.importorskip("gaiapy")

    with gaiapy.GaiaAgent(binary=fake) as agent:
        with pytest.raises(GaiacppError, match="update gaiacpp"):
            agent.load_skill("unavailable")
        with pytest.raises(GaiacppError, match="update gaiacpp"):
            agent.reindex_file("report.md")
        with pytest.raises(GaiacppError, match="update gaiacpp"):
            agent.stop_watching()
        with pytest.raises(GaiacppError, match="update gaiacpp"):
            agent.get_tools_info()
        assert agent.process_query("hello")["status"] == "success"
        assert agent.process_query("again")["status"] == "success"
    with pytest.raises(GaiacppError, match="closed"):
        agent.process_query("closed")


@pytest.mark.parametrize("events", [[], [{"type": "progress"}]])
def test_sdk_rejects_a_stream_without_a_terminal_event(monkeypatch, events):
    gaiapy = pytest.importorskip("gaiapy")

    from gaia.gaiacpp_client.errors import GaiacppProtocolError

    agent = gaiapy.GaiaAgent()
    monkeypatch.setattr(agent, "_start", lambda: agent._session)
    monkeypatch.setattr(
        agent._session, "stream", lambda *args, **kwargs: (event for event in events)
    )
    with pytest.raises(GaiacppProtocolError, match="without a final or error event"):
        agent.process_query("hello")


def test_project_auto_index_is_native_and_respects_the_launch_environment(monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    key = "GAIA_PROJECT_MAP_AUTO_INDEX"
    monkeypatch.delenv(key, raising=False)
    assert key not in GaiaAgentConfig().session()._env
    assert GaiaAgentConfig(auto_index=True).session()._env == {key: "1"}
    assert GaiaAgentConfig(auto_index=False).session()._env == {key: "0"}
    assert GaiaAgentConfig(auto_index=True, env={key: "0"}).session()._env[key] == "0"
    monkeypatch.setenv(key, "0")
    assert key not in GaiaAgentConfig(auto_index=True).session()._env
    with pytest.raises(TypeError, match="auto_index"):
        GaiaAgentConfig(auto_index="false")


def test_role_filters_leave_existing_positional_config_arguments_in_place():
    from inspect import signature

    from gaia.gaiacpp_client import GaiaAgentConfig

    names = list(signature(GaiaAgentConfig).parameters)
    assert names[names.index("dynamic_tools") + 1] == "skill_discovery"
    assert names.index("developer_mode") < names.index("dynamic_skills")


def test_loaded_skill_filter_is_configured_on_the_sidecar_only(monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.delenv("GAIA_DYNAMIC_SKILLS", raising=False)
    monkeypatch.delenv("GAIA_DYNAMIC_SKILLS_TAU", raising=False)
    cfg = GaiaAgentConfig(dynamic_skills=True, dynamic_skills_threshold=0.25)
    assert cfg.session()._env == {
        "GAIA_DYNAMIC_SKILLS": "1",
        "GAIA_DYNAMIC_SKILLS_TAU": "0.25",
    }
    assert GaiaAgentConfig(dynamic_skills=False).session()._env == {
        "GAIA_DYNAMIC_SKILLS": "0"
    }
    assert not GaiaAgentConfig().session()._env
    monkeypatch.setenv("GAIA_DYNAMIC_SKILLS", "0")
    assert cfg.session()._env == {"GAIA_DYNAMIC_SKILLS_TAU": "0.25"}
    with pytest.raises(TypeError, match="dynamic_skills"):
        GaiaAgentConfig(dynamic_skills="false").session()


def test_native_skill_matching_switches_are_session_local(monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    for key in ("DISCOVERY", "SUGGEST", "AUTOLOAD", "SUGGEST_TAU", "AUTOLOAD_TAU"):
        monkeypatch.delenv(f"GAIA_SKILL_{key}", raising=False)
    monkeypatch.setenv("GAIA_SKILL_AUTOLOAD_MARGIN", "0.2")
    config = GaiaAgentConfig(
        skill_discovery=True,
        skill_suggestions=True,
        skill_autoload=False,
        skill_suggestion_threshold=0.33,
        skill_autoload_threshold=0.45,
        skill_autoload_margin=0.05,
        env={"GAIA_SKILL_AUTOLOAD_TAU": "0.61"},
    )
    assert config.session()._env == {
        "GAIA_SKILL_DISCOVERY": "1",
        "GAIA_SKILL_SUGGEST": "1",
        "GAIA_SKILL_AUTOLOAD": "0",
        "GAIA_SKILL_SUGGEST_TAU": "0.33",
        "GAIA_SKILL_AUTOLOAD_TAU": "0.61",
    }
    assert config.env == {"GAIA_SKILL_AUTOLOAD_TAU": "0.61"}
    assert not GaiaAgentConfig().session()._env


@pytest.mark.parametrize("value", [True, "0.4", -0.1, 1.1, float("nan"), float("inf")])
def test_config_rejects_invalid_skill_scores(monkeypatch, value):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.delenv("GAIA_SKILL_AUTOLOAD_TAU", raising=False)
    with pytest.raises(ValueError, match="GAIA_SKILL_AUTOLOAD_TAU"):
        GaiaAgentConfig(skill_autoload_threshold=value).session()
    monkeypatch.delenv("GAIA_DYNAMIC_SKILLS_TAU", raising=False)
    with pytest.raises(ValueError, match="GAIA_DYNAMIC_SKILLS_TAU"):
        GaiaAgentConfig(dynamic_skills_threshold=value).session()


def test_context_eviction_settings_are_local_to_each_session(monkeypatch):
    gaiapy = pytest.importorskip("gaiapy")

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **kwargs: kwargs)
    monkeypatch.setenv("GAIA_CONTEXT_EVICTION", "on")
    monkeypatch.setenv("GAIA_EVICT_THRESHOLD", "2048")
    monkeypatch.delenv("GAIA_EVICT_KEEP", raising=False)
    monkeypatch.delenv("GAIA_EVICT_MIN_BATCH", raising=False)
    config = gaiapy.GaiaAgentConfig(
        context_eviction="off",
        context_eviction_threshold_tokens=16,
        context_eviction_keep_steps=2,
        context_eviction_min_batch_tokens=64,
        env={"GAIA_EVICT_THRESHOLD": "256"},
    )
    # Inherited variables remain in the process environment. Explicit
    # session variables win, and config fills in only the unset fields.
    assert config.session()["env"] == {
        "GAIA_EVICT_THRESHOLD": "256",
        "GAIA_EVICT_KEEP": "2",
        "GAIA_EVICT_MIN_BATCH": "64",
    }
    assert config.env == {"GAIA_EVICT_THRESHOLD": "256"}
    assert not gaiapy.GaiaAgentConfig().session()["env"]


@pytest.mark.parametrize(
    "field, value, key",
    [
        ("context_eviction", "maybe", "GAIA_CONTEXT_EVICTION"),
        ("context_eviction_threshold_tokens", 0, "GAIA_EVICT_THRESHOLD"),
        ("context_eviction_keep_steps", True, "GAIA_EVICT_KEEP"),
        ("context_eviction_min_batch_tokens", -1, "GAIA_EVICT_MIN_BATCH"),
    ],
)
def test_invalid_eviction_values_fail_before_launch(monkeypatch, field, value, key):
    gaiapy = pytest.importorskip("gaiapy")

    monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="context_eviction|GAIA_EVICT"):
        gaiapy.GaiaAgentConfig(**{field: value}).session()


@pytest.mark.parametrize("name", ["allowed_tools", "disallowed_tools"])
@pytest.mark.parametrize(
    "bad,error",
    [
        ([], ValueError),
        ([""], ValueError),
        (["file_read,file_write"], ValueError),
        (["file_read *"], ValueError),
        (["--yolo"], ValueError),
        (["file\0read"], ValueError),
        ("file_read", TypeError),
        ([None], TypeError),
    ],
)
def test_sdk_invalid_tool_filters_never_become_unrestricted(name, bad, error):
    from gaia.gaiacpp_client import GaiaAgentConfig

    with pytest.raises(error, match=name):
        GaiaAgentConfig(**{name: bad})
    config = GaiaAgentConfig()
    setattr(config, name, bad)
    with pytest.raises(error, match=name):
        config.session()


@pytest.mark.parametrize(
    "option", ["rag_documents", "watch_directories", "library_documents"]
)
def test_sdk_disabled_documents_cannot_request_indexing(option, tmp_path):
    from gaia.gaiacpp_client import GaiaAgentConfig

    with pytest.raises(ValueError, match="enable_documents"):
        GaiaAgentConfig(enable_documents=False, **{option: [tmp_path]})


def test_sdk_uses_the_filesystem_protocol_for_native_paths(tmp_path):
    from gaia.gaiacpp_client import GaiaAgentConfig

    class CustomPath:
        def __fspath__(self):
            return str(tmp_path / "project folder")

        def __str__(self):
            raise AssertionError("an object description is not a filename")

    path = CustomPath()
    args = (
        GaiaAgentConfig(
            settings_file=path,
            working_directory=path,
            history_file=path,
            skill_manifest=path,
            mcp_config=path,
            rag_documents=[path],
            library_documents=[path],
            watch_directories=[path],
        )
        .session()
        ._argv_tail
    )
    for flag in (
        "--config",
        "--cwd",
        "--history-file",
        "--skill-manifest",
        "--mcp-config",
        "--index",
        "--library-document",
        "--watch",
    ):
        assert args[args.index(flag) + 1] == path.__fspath__()


def test_sdk_passes_tighter_web_limits_to_one_chat_in_native_units():
    from gaia.gaiacpp_client import GaiaAgentConfig

    config = GaiaAgentConfig(
        browser_timeout=8, browser_max_download_size=12345, browser_rate_limit=0.1755
    )
    args = config.session()._argv_tail
    for flag, value in (
        ("--browser-timeout", "8"),
        ("--browser-max-download-size", "12345"),
        ("--browser-rate-limit-ms", "176"),
    ):
        assert args[args.index(flag) + 1] == value
        assert flag not in GaiaAgentConfig().session()._argv_tail
    config.browser_timeout = 31
    with pytest.raises(ValueError, match="browser_timeout"):
        config.session()


@pytest.mark.parametrize(
    "option, invalid",
    [
        ("browser_timeout", (True, 0, 30.1, "5", 31)),
        ("browser_max_download_size", (False, -1, 0, 1.5, 100 * 1024**2 + 1)),
        (
            "browser_rate_limit",
            (True, -1, 0, 0.0001, "3", 31, float("nan"), float("inf")),
        ),
    ],
)
def test_sdk_rejects_web_limits_outside_the_native_range(option, invalid):
    from gaia.gaiacpp_client import GaiaAgentConfig

    for value in invalid:
        with pytest.raises((TypeError, ValueError), match=option):
            GaiaAgentConfig(**{option: value})


@pytest.mark.parametrize("option", ["filesystem_index_path", "scratchpad_db_path"])
def test_saved_database_paths_are_explicit_and_checked_again_at_launch(
    option, tmp_path
):
    from gaia.gaiacpp_client import GaiaAgentConfig

    flag = "--" + option.replace("_", "-")
    assert flag not in GaiaAgentConfig().session()._argv_tail
    target = tmp_path / "personal store.sqlite3"
    config = GaiaAgentConfig(**{option: target})
    args = config.session()._argv_tail
    assert args[args.index(flag) + 1] == str(target)
    assert not target.exists()
    for invalid in (
        "",
        "relative.db",
        r"\/host.invalid\share\private.db",
        r"/\host.invalid\share\private.db",
        tmp_path / "data.csv",
        tmp_path / ".." / "shared.db",
    ):
        with pytest.raises(ValueError, match=option):
            GaiaAgentConfig(**{option: invalid})
        setattr(config, option, invalid)
        with pytest.raises(ValueError, match=option):
            config.session()


def test_saved_databases_cannot_share_a_file(tmp_path):
    from gaia.gaiacpp_client import GaiaAgentConfig

    same = tmp_path / "store.db"
    with pytest.raises(ValueError, match="different"):
        GaiaAgentConfig(filesystem_index_path=same, scratchpad_db_path=str(same))


def test_sdk_empty_settings_path_is_not_a_request_for_defaults():
    from gaia.gaiacpp_client import GaiaAgentConfig

    with pytest.raises(ValueError, match="settings_file"):
        GaiaAgentConfig(settings_file=" ")


@pytest.mark.parametrize(
    "name,flag",
    [
        ("enable_browser", "--no-browser"),
        ("enable_filesystem", "--no-file-tools"),
        ("enable_scratchpad", "--no-scratchpad"),
        ("enable_sd_tools", "--no-image-generation"),
        ("enable_audio_generation_tools", "--no-audio-generation"),
        ("step_list", "--no-step-list"),
    ],
)
def test_sdk_tool_family_switches_are_independent_and_strict(name, flag, monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **options: options)
    cfg = GaiaAgentConfig()
    assert flag not in cfg.session()["args"]
    setattr(cfg, name, False)
    assert cfg.session()["args"] == [flag]
    for value in (None, 0, "false"):
        with pytest.raises(TypeError, match=name):
            GaiaAgentConfig(**{name: value})


@pytest.mark.parametrize(
    "field,flag",
    [
        ("enable_3d_tools", "--enable-3d-tools"),
        ("enable_sd_edit_tools", "--enable-sd-edit-tools"),
    ],
)
def test_sdk_optional_image_tools_require_explicit_booleans(monkeypatch, field, flag):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **options: options)
    assert flag not in GaiaAgentConfig().session()["args"]
    assert GaiaAgentConfig(**{field: True}).session()["args"] == [flag]
    for value in (None, 1, "yes"):
        with pytest.raises(TypeError, match=field):
            GaiaAgentConfig(**{field: value})


def test_sdk_developer_mode_is_local_and_explicit(monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **options: options)
    monkeypatch.setenv("GAIA_ENGINEERING_PYTHON", "unrelated")
    assert "GAIA_DEVELOPER_MODE" not in GaiaAgentConfig().session()["env"]
    config = GaiaAgentConfig(developer_mode=True)
    child = config.session()["env"]
    assert child["GAIA_DEVELOPER_MODE"] == "1"
    assert child["GAIA_ENGINEERING_PYTHON"] == sys.executable
    config.developer_mode = False
    assert config.session()["env"]["GAIA_DEVELOPER_MODE"] == "0"
    assert "GAIA_DEVELOPER_MODE" not in config.env
    with pytest.raises(TypeError, match="developer_mode"):
        GaiaAgentConfig(developer_mode="false")


def test_sdk_optional_reasoning_switch_selects_the_native_setting():
    from gaia.gaiacpp_client import GaiaAgentConfig

    key = "GAIA_RESEND_REASONING"
    flag = "--resend-reasoning-across-requests"
    assert flag not in GaiaAgentConfig().session()._argv_tail
    opted_in = GaiaAgentConfig(resend_reasoning_across_requests=True)
    assert flag in opted_in.session()._argv_tail
    for conflict in (
        {"fast": True},
        {"enable_memory": False},
        {"memory_incognito": True},
        {"resend_reasoning_within_turn": False},
    ):
        with pytest.raises(ValueError, match="resend_reasoning_across_requests"):
            GaiaAgentConfig(resend_reasoning_across_requests=True, **conflict)
    assert key not in GaiaAgentConfig().session()._env
    for enabled in (True, False):
        config = GaiaAgentConfig(resend_reasoning_within_turn=enabled)
        assert config.session()._env[key] == str(int(enabled))
        config.env[key] = str(int(not enabled))
        with pytest.raises(ValueError, match=key):
            config.session()


def test_sdk_project_context_and_feature_tier_are_per_session(tmp_path, monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **kwargs: kwargs)
    child = tmp_path / "child"
    child.mkdir()
    config = GaiaAgentConfig(
        working_directory=child,
        project_root=tmp_path,
        project_context=" OFF ",
        feature_tier="compact",
        env={"GAIA_PROJECT_CONTEXT": "full"},
    )
    session = config.session()
    assert session["cwd"] == child
    assert session["env"]["GAIA_PROJECT_ROOT"] == str(tmp_path.resolve())
    assert session["env"]["GAIA_PROJECT_CONTEXT"] == "off"
    assert config.env == {"GAIA_PROJECT_CONTEXT": "full"}
    assert session["args"] == ["--feature-tier", "compact"]
    assert GaiaAgentConfig(project_root=tmp_path).session()["cwd"] == tmp_path.resolve()
    with pytest.raises(ValueError, match="project_context"):
        GaiaAgentConfig(project_context="almost")
    with pytest.raises(ValueError, match="feature_tier"):
        GaiaAgentConfig(feature_tier="half")
    with pytest.raises(ValueError, match="project_root"):
        GaiaAgentConfig(project_root="")
    file = tmp_path / "not-a-folder"
    file.touch()
    with pytest.raises(ValueError, match="project_root"):
        GaiaAgentConfig(project_root=file).session()


def test_sdk_forwards_native_tool_options(tmp_path, monkeypatch):
    gaiapy = pytest.importorskip("gaiapy")

    monkeypatch.setattr("gaia.gaiacpp_client.agent.Session", lambda **kwargs: kwargs)
    config = gaiapy.GaiaAgentConfig(
        vision_model="vision",
        transcribe_model="whisper",
        image_model="sd",
        embedding_model="embedding",
        mcp_config=tmp_path / "mcp servers.json",
        max_helpers=0,
    )
    assert config.session()["args"] == [
        "--vision-model",
        "vision",
        "--transcribe-model",
        "whisper",
        "--image-model",
        "sd",
        "--embedding-model",
        "embedding",
        "--mcp-config",
        str(config.mcp_config),
        "--max-helpers",
        "0",
    ]


@pytest.mark.parametrize("name", ["full_access", "accept_edits", "workspace"])
def test_permission_switches_require_real_booleans(monkeypatch, name):
    client = Session()
    client.info["permission_modes"] = ["workspace"]
    sent = []
    monkeypatch.setattr(client, "_write", sent.append)
    switch = getattr(client, f"set_{name}")
    for value in ("false", "true", 0, 1, None):
        with pytest.raises(TypeError, match="boolean"):
            switch(value)
    assert not sent
    for enabled in (True, False):
        switch(enabled)
        assert sent[-1] == {"gaia_control": name, "enabled": enabled}


@pytest.mark.parametrize(
    "name",
    [
        "workspace_access",
        "use_claude",
        "enable_memory",
        "enable_web",
        "enable_media",
        "enable_documents",
        "enable_vision",
        "resend_reasoning_within_turn",
        "resend_reasoning_across_requests",
        "enable_skills",
        "debug",
        "memory_incognito",
        "fast",
        "dynamic_tools",
        "skill_discovery",
        "skill_suggestions",
        "skill_autoload",
    ],
)
def test_sdk_rejects_truthy_strings_in_config_switches(name):
    from gaia.gaiacpp_client import GaiaAgentConfig

    with pytest.raises(TypeError, match=name):
        GaiaAgentConfig(**{name: "false"})
    config = GaiaAgentConfig()
    setattr(config, name, "false")
    with pytest.raises(TypeError, match=name):
        config.session()


def test_fast_mode_is_opt_in_and_respects_both_environment_overrides(monkeypatch):
    from gaia.gaiacpp_client import GaiaAgentConfig

    monkeypatch.delenv("GAIA_FAST", raising=False)
    assert not GaiaAgentConfig().fast
    assert GaiaAgentConfig(fast=True).session()._env["GAIA_FAST"] == "1"
    direct = GaiaAgentConfig(env={"GAIA_FAST": "on"})
    assert direct.session()._env["GAIA_FAST"] == "on"
    for value in ("0", "1"):
        monkeypatch.setenv("GAIA_FAST", value)
        assert "GAIA_FAST" not in GaiaAgentConfig(fast=value == "0").session()._env


@pytest.mark.parametrize("enabled, value", [(None, None), (False, "0"), (True, "1")])
def test_dynamic_tools_only_overrides_native_settings_when_requested(enabled, value):
    from gaia.gaiacpp_client import GaiaAgentConfig

    config = GaiaAgentConfig(dynamic_tools=enabled)
    assert config.session()._env.get("GAIA_DYNAMIC_TOOLS") == value
    assert not config.env
    config.env["GAIA_DYNAMIC_TOOLS"] = "1"
    assert config.session()._env["GAIA_DYNAMIC_TOOLS"] == "1"


@pytest.mark.parametrize("verbose", [False, True])
def test_tool_listing_formats_native_metadata(monkeypatch, capsys, verbose):
    gaiapy = pytest.importorskip("gaiapy")

    catalog = {
        "save": {
            "description": "Save\x1b[2J\nfile",
            "requires_confirmation": True,
            "listed": False,
            "parameters": {"path": {"type": "string", "required": True}},
        }
    }
    monkeypatch.setattr(Session, "get_tools_info", lambda self: catalog)
    monkeypatch.setattr(gaiapy.GaiaAgent, "_start", lambda self: Session())
    gaiapy.GaiaAgent().list_tools(verbose=verbose)
    out = capsys.readouterr().out
    assert "save [may ask for approval, hidden from model]" in out
    assert "\x1b" not in out
    assert ("path (string, required)" in out) == verbose
    assert ("Save [2J file" in out) == verbose


def test_extending_the_native_agent_names_the_base_to_use():
    from gaia.gaiacpp_client import GaiaAgent

    with pytest.raises(TypeError, match=r"gaia\.agents\.base\.agent\.Agent") as e:

        class MyAgent(GaiaAgent):
            def _get_system_prompt(self):
                return "mine"

    assert "MyAgent" in str(e.value)
