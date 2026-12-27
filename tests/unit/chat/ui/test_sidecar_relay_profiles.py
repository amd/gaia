# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The per-agent relay profiles, and the flagship's dispatch path (#4161).

Two jobs:

- pin the behaviour that differs per agent (contract floor, copy, session_id,
  the ``/v1/<agent>`` prefix the proxy builds),
- keep the GAIA tool-label and mutating-tool sets honest, with two guards that
  check different things:

  * a repo-wide ``@tool`` scan, which runs everywhere and catches a name that
    exists nowhere at all (a typo, or a renamed tool);
  * a comparison against the flagship's REAL registry, which is the one that
    catches composition drift — a tool the agent registers but the maps never
    heard of, and an entry naming a tool the agent does not compose. The repo
    scan cannot see either, because both names exist somewhere in the tree.
    It needs the agent package, so it skips without it and runs in the
    wheel-installed CI lane (``test_gaia_agent.yml``).
"""

import ast
import importlib.util
import json
import threading
from pathlib import Path

import pytest

import gaia.ui._chat_helpers as chat_helpers_module
import gaia.ui.sidecar.daemon_client as daemon_client_module
import gaia.ui.sidecar.relay as relay_module
from gaia.daemon.sidecars.errors import SidecarError, SidecarSpawnError
from gaia.ui._chat_helpers import _dispatch_sidecar_query
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar.profiles import (
    GAIA_PROFILE,
    api_version_supported,
    profile_for,
)
from gaia.ui.sidecar.proxy import SidecarProxy
from gaia.ui.turn_summary import TurnLedger

REPO_ROOT = Path(__file__).resolve().parents[4]


# ── The proxy builds each agent's own path prefix ────────────────────────────


class TestProxyPrefix:
    def test_gaia_proxy_targets_v1_gaia(self):
        assert SidecarProxy("http://x", agent_id="gaia").prefix == "/v1/gaia"

    def test_query_and_cancel_paths_are_agent_scoped(self):
        p = SidecarProxy("http://x", agent_id="gaia")
        assert f"{p.prefix}/query" == "/v1/gaia/query"
        assert f"{p.prefix}/query/abc/cancel" == "/v1/gaia/query/abc/cancel"


# ── Contract floors ──────────────────────────────────────────────────────────


class TestVersionFloors:
    @pytest.mark.parametrize(
        "version,ok", [("2.13", True), ("2.12", True), ("2.11", False), ("3.0", True)]
    )
    def test_gaia_floor_is_2_12(self, version, ok):
        assert api_version_supported(GAIA_PROFILE, version) is ok

    @pytest.mark.parametrize("version", [None, "", "not-a-version"])
    def test_absent_or_junk_version_is_refused(self, version):
        # No evidence the routes exist is not the same as "probably fine".
        assert api_version_supported(GAIA_PROFILE, version) is False


# ── Tool maps name real tools ────────────────────────────────────────────────


def _registered_tool_names() -> set:
    """Native catalog plus the Python tools used by legacy events and skills.

    Walked with ``ast`` rather than matched with a regex: a ``@tool(...)``
    decorator's arguments span several lines, and the regex that tried to pair
    one with the next ``def`` both missed real tools (``run_shell_command``)
    and matched names that were never tools at all.
    """
    names = set()
    roots = [
        "src/gaia/agents/base",
        "src/gaia/agents/tools",
        "src/gaia/sd",
        "src/gaia/vlm",
        "hub/agents/gaia/python",
    ]

    def _is_tool_decorator(node) -> bool:
        target = node.func if isinstance(node, ast.Call) else node
        name = (
            target.attr
            if isinstance(target, ast.Attribute)
            else getattr(target, "id", None)
        )
        # The file mixins use a host-aware wrapper around @tool.
        return name in {"tool", "file_tool"}

    for root in roots:
        for path in (REPO_ROOT / root).rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(errors="replace"))
            except SyntaxError:  # pragma: no cover - a broken file fails elsewhere
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    _is_tool_decorator(d) for d in node.decorator_list
                ):
                    names.add(node.name)
    # A bundled skill's tools register as ``<skill>/<tool>`` once it loads.
    for path in (REPO_ROOT / "hub" / "skills").glob("*/tools.py"):
        tree = ast.parse(path.read_text(errors="replace"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                _is_tool_decorator(d) for d in node.decorator_list
            ):
                names.add(f"{path.parent.name}/{node.name}")
    # C++ registry tests verify the catalog against the runtime. Native-only
    # actions such as run_skill_tool have no decorated Python counterpart.
    catalog = REPO_ROOT / "tests" / "fixtures" / "gaiacpp_tools.json"
    return (
        names
        | _PROGRAMMATIC_TOOLS
        | set(json.loads(catalog.read_text(encoding="utf8"))["tools"])
    )


#: Registered by a plain closure rather than the ``@tool`` decorator, so no
#: decorator scan can see them. Kept explicit and tiny: a growing list here
#: means the scan is covering less and less of the real surface.
#: ``read_tool_output`` — gaia.agents.base.agent._register_output_reader.
_PROGRAMMATIC_TOOLS = frozenset({"read_tool_output"})


#: Tools whose effects the user must be able to see scroll past — arbitrary
#: code execution and the durable writes. Asserted to be MARKED MUTATING, which
#: the listed->real guard below cannot do: it only catches names that do not
#: exist, never a real tool the map forgot. ``run_shell_command`` was missing.
_MUST_BE_MUTATING = frozenset(
    {
        "run_shell_command",
        "run_python",
        "execute_python_file",
        "write_file",
        "edit_file",
        "download_file",
        "install_skill",
        "run_skill_tool",
    }
)


class TestGaiaToolMapsAreReal:
    """A label keyed on a tool that does not exist never renders; a mutating
    entry that does not exist silently stops warning about a real write.

    Repo-wide scan: catches a name that is not a tool ANYWHERE. See
    ``TestGaiaToolMapsMatchTheFlagship`` for the stronger check."""

    def test_repo_scan_finds_tools_at_all(self):
        # Guards the guard: a broken scan would make both tests below vacuous.
        found = _registered_tool_names()
        # Spot-check one tool per registration style: a plain decorator, a
        # multi-line one inside a register_*_tools closure, and a mixin's.
        for tool in (
            "read_file",
            "write_file",
            "edit_file",
            "search_web",
            "query_documents",
            "generate_image",
            "run_shell_command",
        ):
            assert tool in found, f"scan missed {tool}"
        assert len(found) > 70

    def test_every_label_names_a_registered_tool(self):
        unknown = sorted(set(GAIA_PROFILE.tool_labels) - _registered_tool_names())
        assert not unknown, f"labels for tools that do not exist: {unknown}"

    def test_every_mutating_entry_names_a_registered_tool(self):
        unknown = sorted(GAIA_PROFILE.mutating_tools - _registered_tool_names())
        assert not unknown, f"mutating entries for tools that do not exist: {unknown}"

    def test_the_consequential_tools_are_marked_mutating(self):
        """The reverse direction: a real tool the map forgot is invisible to
        the listed->real check, and silently loses its visible status line."""
        missing = sorted(_MUST_BE_MUTATING - GAIA_PROFILE.mutating_tools)
        assert not missing, f"durable/executing tools not marked mutating: {missing}"

    def test_the_must_be_mutating_list_is_not_stale(self):
        """Guards the guard: a renamed tool would make the check vacuous."""
        unknown = sorted(_MUST_BE_MUTATING - _registered_tool_names())
        assert not unknown, f"_MUST_BE_MUTATING names non-existent tools: {unknown}"

    def test_read_only_tools_are_not_marked_mutating(self):
        for tool in ("read_file", "search_web", "query_data", "list_skills"):
            assert tool not in GAIA_PROFILE.mutating_tools


# ── Dispatch: the flagship reaches the relay, not registry.create_agent ──────


class _FakeSSEHandler:
    def __init__(self):
        self.events = []
        self.cancelled = threading.Event()
        self.turn_ledger = TurnLedger()
        self.relay_question = None

    def _emit(self, event):
        self.events.append(event)

    def set_relay_question(self, request_id):
        self.relay_question = request_id

    def record_tool_started(self, tool_name):
        pass

    def record_tool_args(self, args):
        pass

    def record_tool_result(self, data, success):
        pass


class _FakeProxy:
    def capabilities(self):
        return {}

    def __init__(self, init_result=(200, {})):
        self._init_result = init_result

    def init(self):
        return self._init_result


_NO_FOLLOWUPS = {"type": "followup_unavailable"}


class _FakeHandle:
    def __init__(self, api_version="2.13", init_result=(200, {})):
        self.api_version = api_version
        self._proxy = _FakeProxy(init_result)

    def proxy(self):
        return self._proxy


class TestGaiaDispatch:
    def _patch(self, monkeypatch, handle):
        acquired = []

        def _acquire(agent_id):
            acquired.append(agent_id)
            return handle

        monkeypatch.setattr(daemon_client_module, "acquire_handle", _acquire)
        calls = []
        monkeypatch.setattr(
            relay_module, "relay_query", lambda *a, **k: calls.append((a, k))
        )
        return acquired, calls

    def _patch_cloud(self, monkeypatch, handle):
        """``_patch`` for a cloud model id, whose key replay is not under test."""
        monkeypatch.setattr(
            chat_helpers_module, "_replay_cloud_key_for_relay", lambda *a: True
        )
        return self._patch(monkeypatch, handle)

    def test_relays_to_the_gaia_sidecar_with_its_profile(self, monkeypatch):
        handle = _FakeHandle()
        acquired, calls = self._patch(monkeypatch, handle)
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [("a", "b")], "m", "gaia", "sess-1")

        assert acquired == ["gaia"], "must ensure the gaia sidecar, not email's"
        assert len(calls) == 1
        _, kwargs = calls[0]
        assert kwargs["profile"] is GAIA_PROFILE
        assert kwargs["session_id"] == "sess-1"
        assert kwargs["context"] == [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
        ]
        # 2.13 takes no mid-turn messages, so the chat is told not to offer one.
        assert handler.events == [_NO_FOLLOWUPS]

    def test_old_binary_is_refused_with_gaia_copy(self, monkeypatch):
        _, calls = self._patch(monkeypatch, _FakeHandle(api_version="2.11"))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        assert calls == []
        assert handler.events == [
            {"type": "agent_error", "content": GAIA_PROFILE.version_upgrade_message}
        ]
        assert "email" not in handler.events[0]["content"].lower()

    def _init_body(self, *, reachable, present=True, compatible=True, hint="why"):
        return {
            "ready": False,
            "lemonade": {"reachable": reachable, "compatible": compatible},
            "model": {"present": present},
            "hint": hint,
        }

    def test_unreachable_lemonade_warns_but_still_runs_the_turn(self, monkeypatch):
        """The one cause worth continuing past: the probe reports unreachable
        against an auth-protected Lemonade that answers /query fine."""
        body = self._init_body(reachable=False, hint="Lemonade is not reachable")
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        assert len(calls) == 1, "a not-ready probe must not cancel the turn"
        assert handler.events[1:] == [_NO_FOLLOWUPS]
        assert handler.events[0]["type"] == "status"
        message = handler.events[0]["message"]
        # Framed as a probe result, not asserted as fact — it is wrong often
        # enough that this path exists at all.
        assert "Readiness check reported" in message
        assert "Lemonade is not reachable" in message

    def test_gaiacpps_start_gaia_remedy_is_reworded_inside_the_open_app(
        self, monkeypatch
    ):
        """A readiness status has no Start button while the chat still runs."""
        from gaia.llm.surface_hints import (
            AGENT_UI_OWN_SERVER_START_HINT,
            NATIVE_SERVER_START_HINT,
        )

        hint = (
            "GAIA's model server isn't running (it last ran at "
            f"http://localhost:1/api/v1). {NATIVE_SERVER_START_HINT}"
        )
        body = self._init_body(reachable=False, hint=hint)
        self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        message = handler.events[0]["message"]
        assert "GAIA's model server isn't running" in message
        assert AGENT_UI_OWN_SERVER_START_HINT in message
        assert "Start the model server below" not in message
        assert "gaia daemon start" not in message and "Open GAIA" not in message

    def test_python_readiness_does_not_pass_through_the_host_command(self, monkeypatch):
        from types import SimpleNamespace

        from gaia.agents.base.readiness import start_advice
        from gaia.llm.surface_hints import AGENT_UI_OWN_SERVER_START_HINT

        monkeypatch.setattr(
            "gaia.llm.lemonade_launcher.describe_start_hint",
            lambda: SimpleNamespace(instruction="Run host-specific launcher"),
        )
        hint = f"The local Lemonade Server is not reachable. {start_advice()}"
        assert "gaia daemon start" in hint
        body = self._init_body(reachable=False, hint=hint)
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        assert len(calls) == 1
        message = handler.events[0]["message"]
        assert "not reachable" in message and AGENT_UI_OWN_SERVER_START_HINT in message
        assert "Start the model server below" not in message
        assert "host-specific launcher" not in message and "gaia daemon" not in message

    def test_a_missing_model_still_blocks(self, monkeypatch):
        """Not a false negative: the server answered and said the model is not
        there. Proceeding fails deeper with a worse message than the hint."""
        body = self._init_body(
            reachable=True, present=False, hint="The model is not downloaded"
        )
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        assert calls == []
        assert handler.events[0]["type"] == "agent_error"
        assert "The model is not downloaded" in handler.events[0]["content"]

    @pytest.mark.parametrize("local_only", [True, False])
    def test_a_missing_local_model_is_said_once_with_the_in_app_fix(
        self, monkeypatch, tmp_path, local_only
    ):
        """It was the sidecar's CLI hint, said twice, inside "isn't ready yet"."""
        from gaia.llm import local_only as policy

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        policy.set_policy("local_ai_only" if local_only else "cloud_allowed")
        model = "Gemma-4-E4B-it-GGUF"
        body = self._init_body(
            reachable=True,
            present=False,
            hint=(
                f"The model {model} is not downloaded. {model} is not downloaded, "
                "and no Lemonade client CLI was found to do it — see "
                "https://lemonade-server.ai, then re-check."
            ),
        )
        body["model"]["id"] = model
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], model, "gaia")

        assert calls == []
        [event] = handler.events
        content = event["content"]
        assert event["type"] == "agent_error"
        assert content.count("downloaded") == 1
        assert "Settings > Models > Model provider" in content
        assert ("Local only is on" in content) is local_only
        assert ("Settings > Safety and privacy" in content) is local_only
        for developer_word in ("CLI", "agent card", "re-check", "lemonade-server.ai"):
            assert developer_word not in content

    def test_a_missing_default_model_does_not_block_a_cloud_turn(self, monkeypatch):
        """The probe checks the sidecar's default local model. A turn on a
        gateway model never touches it, so a user who skipped the local
        download must still get an answer — silently, with no status line."""
        body = self._init_body(reachable=True, present=False, hint="not downloaded")
        body["model"]["id"] = "Gemma-4-E4B-it-GGUF"
        _, calls = self._patch_cloud(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(
            handler, request, [], "amd.DeepSeek-V4.1-Flash", "gaia", "sess-1"
        )

        assert len(calls) == 1
        assert handler.events == [_NO_FOLLOWUPS]

    def test_a_missing_model_the_turn_uses_still_blocks(self, monkeypatch):
        body = self._init_body(reachable=True, present=False, hint="not downloaded")
        body["model"]["id"] = "Gemma-4-E4B-it-GGUF"
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "Gemma-4-E4B-it-GGUF", "gaia")

        assert calls == []
        assert handler.events[0]["type"] == "agent_error"

    def test_an_old_lemonade_blocks_even_a_cloud_turn(self, monkeypatch):
        body = self._init_body(reachable=True, present=False, compatible=False)
        body["model"]["id"] = "Gemma-4-E4B-it-GGUF"
        _, calls = self._patch_cloud(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "amd.DeepSeek-V4.1-Flash", "gaia")

        assert calls == []
        assert handler.events[0]["type"] == "agent_error"

    def test_an_incompatible_lemonade_still_blocks(self, monkeypatch):
        body = self._init_body(
            reachable=True,
            compatible=False,
            hint=(
                "Lemonade 10.1 is older than the required 10.2. Upgrade Lemonade "
                "Server (see https://lemonade-server.ai or run `gaia init`), then re-check."
            ),
        )
        _, calls = self._patch(monkeypatch, _FakeHandle(init_result=(503, body)))
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        assert calls == []
        assert handler.events[0]["type"] == "agent_error"
        detail = handler.events[0]["content"]
        assert "10.1 is older than the required 10.2" in detail
        assert detail.count("Settings > Models > Setup") == 1
        assert "gaia init" not in detail

    def test_unknown_agent_fails_loudly(self, monkeypatch):
        self._patch(monkeypatch, _FakeHandle())
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")
        with pytest.raises(ValueError, match="no sidecar relay profile"):
            _dispatch_sidecar_query(
                _FakeSSEHandler(), request, [], "m", "not-a-sidecar"
            )

    def _record_replays(self, monkeypatch, order, raises=None):
        import gaia.llm.cloud_keys as cloud_keys

        def _ensure(provider, client=None):
            order.append(("replay", provider))
            if raises:
                raise raises
            return True

        monkeypatch.setattr(cloud_keys, "reconnect_provider", _ensure)

    def test_a_cloud_model_gets_its_key_back_before_init(self, monkeypatch):
        """After Lemonade restarts it has forgotten the key, and /init would
        report the cloud model as missing."""
        order = []
        self._record_replays(monkeypatch, order)
        handle = _FakeHandle()
        real_init = handle._proxy.init
        handle._proxy.init = lambda: (order.append(("init",)), real_init())[1]
        _, calls = self._patch(monkeypatch, handle)
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(
            _FakeSSEHandler(), request, [], "amd.DeepSeek-V4.1-Flash", "gaia"
        )

        assert order == [("replay", "amd"), ("init",)]
        assert len(calls) == 1

    @pytest.mark.parametrize("model_id", ["Gemma-4-E4B-it-GGUF", None, "foo.bar"])
    def test_a_local_model_is_left_alone(self, monkeypatch, model_id):
        order = []
        self._record_replays(monkeypatch, order)
        _, calls = self._patch(monkeypatch, _FakeHandle())
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(_FakeSSEHandler(), request, [], model_id, "gaia")

        assert order == []
        assert len(calls) == 1

    def test_a_failed_replay_is_shown_and_the_turn_still_runs(self, monkeypatch):
        from gaia.llm.gateway import GatewayError

        order = []
        self._record_replays(monkeypatch, order, raises=GatewayError("token rejected"))
        _, calls = self._patch(monkeypatch, _FakeHandle())
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(handler, request, [], "amd.GLM-5.3-Flash", "gaia")

        assert len(calls) == 1
        assert handler.events[0]["type"] == "status"
        assert "token rejected" in handler.events[0]["message"]

    @pytest.mark.parametrize(
        "failure",
        ["ConnectionError", "ReadTimeout"],
        ids=["refused", "hung"],
    )
    def test_an_agent_that_stopped_answering_is_not_blamed_on_the_model(
        self, tmp_path, monkeypatch, failure
    ):
        """rc11: a refused connection to the agent read "Couldn't reach the
        local LLM" to a user on Fireworks."""
        import requests

        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        self._record_replays(monkeypatch, [])
        handle = _FakeHandle()
        handle._proxy.base_url = "http://127.0.0.1:57532"

        def _refused():
            raise getattr(requests.exceptions, failure)("no answer")

        handle._proxy.init = _refused
        _, calls = self._patch(monkeypatch, handle)
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        _dispatch_sidecar_query(
            handler, request, [], "fireworks.deepseek-v4p1-flash", "gaia"
        )

        [error] = [e["content"] for e in handler.events if e["type"] == "agent_error"]
        assert error == GAIA_PROFILE.start_failed_text()
        assert "LLM" not in error
        assert calls == []


# ── A relayed tool step reports what the tool actually did ───────────────────


def _relayed_tool_result(tool, result):
    """Run *result* through the sidecar's handler and translator, then the relay.

    Returns the UI-side ``tool_result`` event the Agent UI renders as a step.
    """
    from gaia.ui.sse_handler import SSEOutputHandler
    from gaia.ui.sse_translation import CanonicalTranslator

    sidecar_events = []
    sidecar = SSEOutputHandler()
    sidecar._emit = sidecar_events.append
    sidecar.print_tool_usage(tool)
    sidecar.pretty_print_json({"file_path": "C:/x.txt"}, title="Arguments")
    sidecar.pretty_print_json(result, title="Result")

    translator = CanonicalTranslator("run-1", agent_id="gaia")
    wire = [c for e in sidecar_events for c in translator.translate(e)]
    ui = _FakeSSEHandler()
    for event in wire:
        relay_module._dispatch_one(ui, event, GAIA_PROFILE)
    [step] = [e for e in ui.events if e["type"] == "tool_result"]
    return step


class TestRelayedToolResult:
    def test_a_failed_tool_is_shown_as_failed_with_its_reason(self):
        step = _relayed_tool_result(
            "read_file", {"status": "error", "error": "File not found: C:/x.txt"}
        )
        assert step["success"] is False
        assert "File not found: C:/x.txt" in step["summary"]

    def test_a_denied_write_is_not_shown_as_written(self):
        step = _relayed_tool_result(
            "write_file",
            # The shape Agent._execute_tool returns when the user says Deny.
            {"status": "denied", "error": "Tool 'write_file' was denied by the user."},
        )
        assert step["success"] is False
        assert step["summary"] == "denied: Tool 'write_file' was denied by the user."

    def test_a_successful_tool_shows_the_sidecars_summary(self):
        step = _relayed_tool_result(
            "read_file",
            {"status": "success", "message": "Read 3 lines from x.txt"},
        )
        assert step["success"] is True
        assert step["summary"] == "success: Read 3 lines from x.txt"
        assert "Result with keys" not in step["summary"]

    def test_full_tool_data_is_still_summarized_from_its_fields(self):
        ui = _FakeSSEHandler()
        relay_module._dispatch_one(
            ui,
            {
                "type": "tool_result",
                "tool": "search_files",
                "data": {"files": ["a.txt", "b.txt"], "count": 2},
            },
            GAIA_PROFILE,
        )
        [step] = ui.events
        assert step["success"] is True
        assert step["summary"].startswith("Found 2 files")

    def test_full_tool_data_with_an_error_status_is_a_failure(self):
        ui = _FakeSSEHandler()
        relay_module._dispatch_one(
            ui,
            {
                "type": "tool_result",
                "tool": "list_messages",
                "data": {"status": "error", "error": "mailbox offline"},
            },
            GAIA_PROFILE,
        )
        [step] = ui.events
        assert step["success"] is False
        assert step["summary"] == "error: mailbox offline"


# ── session_id is gated per agent (both request models forbid extras) ────────


class TestSessionIdGating:
    def _body_for(self, profile, session_id):
        sent = {}

        class _P:
            agent_id = profile.agent_id

            def query_stream(self, body, **kw):
                sent.update(body)
                return iter([{"type": "final", "answer": "ok"}])

        relay_module.relay_query(
            _FakeSSEHandler(),
            _P(),
            query="q",
            context=[],
            profile=profile,
            session_id=session_id,
        )
        return sent

    def test_gaia_sends_session_id(self):
        assert self._body_for(GAIA_PROFILE, "sess-9")["session_id"] == "sess-9"

    @pytest.mark.parametrize("empty", [None, ""])
    def test_omitted_when_absent(self, empty):
        for profile in (GAIA_PROFILE,):
            assert "session_id" not in self._body_for(profile, empty)

    def test_a_profile_without_the_field_never_sends_it(self):
        from dataclasses import replace

        bare = replace(GAIA_PROFILE, min_session_id_api_version=None)
        assert "session_id" not in self._body_for(bare, "sess-9")

    def test_gaia_takes_it_at_its_own_floor(self):
        from gaia.ui.sidecar.profiles import session_id_supported

        floor = ".".join(str(n) for n in GAIA_PROFILE.min_api_version)
        assert session_id_supported(GAIA_PROFILE, floor)


class TestAllowedPathsForwarding:
    def _body_for(self, allowed_paths):
        sent = {}

        class _P:
            agent_id = GAIA_PROFILE.agent_id

            def query_stream(self, body, **kw):
                sent.update(body)
                return iter([{"type": "final", "answer": "ok"}])

        relay_module.relay_query(
            _FakeSSEHandler(),
            _P(),
            query="q",
            context=[],
            profile=GAIA_PROFILE,
            allowed_paths=allowed_paths,
        )
        return sent

    def test_allowed_paths_reach_the_query_body(self, tmp_path):
        first = str((tmp_path / "one").resolve())
        second = str((tmp_path / "two").resolve())

        body = self._body_for([first, second])

        assert body["allowed_paths"] == [first, second]

    def test_absent_allowed_paths_are_not_sent(self):
        assert "allowed_paths" not in self._body_for(None)


# ── Per-agent copy never says "email" for the flagship ───────────────────────


class TestCopyIsAgentSpecific:
    def test_stream_ended_message_names_gaia(self):
        assert GAIA_PROFILE.stream_ended_message.startswith(
            "GAIA stopped unexpectedly while answering."
        )

    def test_the_lemonade_hint_names_the_right_agent(self):
        """It is appended to terminal errors; the flagship's must not send the
        reader to the email agent."""
        assert "GAIA agent" in GAIA_PROFILE.lemonade_hint
        assert "email" not in GAIA_PROFILE.lemonade_hint

    def test_the_lemonade_hint_leaves_the_remedy_to_the_start_hint(self):
        for profile in (GAIA_PROFILE,):
            assert "Start Lemonade" not in profile.lemonade_hint

    def test_mutating_status_line_names_the_right_kind_of_change(self):
        handler = _FakeSSEHandler()
        relay_module._dispatch_one(
            handler, {"type": "tool_call", "tool": "write_file"}, GAIA_PROFILE
        )
        statuses = [e for e in handler.events if e["type"] == "status"]
        assert statuses and "local change: write_file" in statuses[0]["message"]

    def test_gaia_tool_labels_are_used(self):
        handler = _FakeSSEHandler()
        relay_module._dispatch_one(
            handler, {"type": "tool_call", "tool": "search_web"}, GAIA_PROFILE
        )
        assert handler.events[0]["detail"] == "Searching the web"

    @pytest.mark.parametrize(
        "tool, label",
        [
            ("guides/show_recipe", "Showing recipe"),
            ("guides/show_workout", "Showing workout"),
            ("guides/show_how_to", "Showing how-to"),
            ("guides/show_checklist", "Showing checklist"),
            ("guides/show_itinerary", "Showing itinerary"),
            ("calculators/show_tip_calculator", "Showing tip calculator"),
            ("calculators/show_loan_calculator", "Showing loan calculator"),
        ],
    )
    def test_a_card_skill_tool_shows_its_plain_label(self, tool, label):
        """A skill tool's name carries a slash; humanizing it would show
        ``guides/show recipe`` in the step list."""
        handler = _FakeSSEHandler()
        relay_module._dispatch_one(
            handler, {"type": "tool_call", "tool": tool}, GAIA_PROFILE
        )
        assert handler.events[0]["detail"] == label

    def test_every_card_skill_tool_has_a_relay_label(self):
        from gaia.ui.sse_handler import SSEOutputHandler

        card_tools = {
            tool
            for tool in SSEOutputHandler._RENDER_TOOL_TO_LANG
            if tool.startswith(("guides/", "calculators/"))
        }
        assert card_tools
        assert card_tools <= set(GAIA_PROFILE.tool_labels)

    def test_unlisted_tool_humanizes_rather_than_showing_a_raw_name(self):
        handler = _FakeSSEHandler()
        relay_module._dispatch_one(
            handler, {"type": "tool_call", "tool": "some_new_tool"}, GAIA_PROFILE
        )
        assert handler.events[0]["detail"] == "some new tool"


# ── Crash and out-of-date copy is plain, with a real log path ────────────────

_USER_COPY_FIELDS = (
    "stream_ended_message",
    "version_upgrade_message",
    "documents_upgrade_message",
    "skills_upgrade_message",
    "memory_upgrade_message",
    "start_failed_message",
)


class TestPlainUserCopy:
    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    @pytest.mark.parametrize("field_name", _USER_COPY_FIELDS)
    def test_no_internal_jargon_or_hub(self, profile, field_name):
        text = getattr(profile, field_name).lower()
        for word in ("sidecar", "stream", "hub", "contract", "~/"):
            assert word not in text, f"{profile.agent_id}.{field_name}: {text!r}"

    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    def test_crash_copy_keeps_the_partial_answer_and_asks_to_resend(self, profile):
        text = profile.stream_ended_message
        assert "stopped unexpectedly" in text
        assert "kept above" in text
        assert "Send your message again." in text

    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    def test_start_failure_copy_says_what_to_try(self, profile):
        text = profile.start_failed_message
        assert "couldn't start" in text
        assert "Send your message again." in text
        assert "restart GAIA" in text
        assert "update GAIA to the latest version or reinstall it" in text

    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    def test_upgrade_copy_says_update_gaia(self, profile):
        assert "Update GAIA" in profile.version_upgrade_message

    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    def test_crash_text_names_the_real_log_folder(self, profile, tmp_path, monkeypatch):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        log_dir = tmp_path / "agents" / profile.agent_id / "logs"
        log_dir.mkdir(parents=True)

        text = profile.stream_ended_text()

        assert text.startswith(profile.stream_ended_message)
        assert text.endswith(str(log_dir))
        assert log_dir.is_absolute()
        assert "~" not in text

    def test_crash_text_omits_a_log_folder_that_does_not_exist(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        assert GAIA_PROFILE.stream_ended_text() == GAIA_PROFILE.stream_ended_message

    @pytest.mark.parametrize("background", [False, True])
    def test_only_foreground_turns_offer_to_answer_questions(self, background):
        sent = []

        class Proxy:
            agent_id = "gaia"

            def query_stream(self, body, **kwargs):
                sent.append(body)
                return iter([{"type": "final", "answer": "Done"}])

        handler = _FakeSSEHandler()
        handler.background_mode = background
        relay_module.relay_query(
            handler, Proxy(), query="q", context=[], profile=GAIA_PROFILE
        )
        assert sent[0]["can_answer_questions"] is (not background)

    def test_relay_shows_the_crash_text_when_the_stream_just_stops(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        log_dir = tmp_path / "agents" / "gaia" / "logs"
        log_dir.mkdir(parents=True)

        class _P:
            agent_id = "gaia"

            def query_stream(self, body, **kw):
                return iter([{"type": "status", "message": "thinking"}])

            def cancel_query(self, run_id):
                return None

        handler = _FakeSSEHandler()
        relay_module.relay_query(
            handler, _P(), query="q", context=[], profile=GAIA_PROFILE
        )

        errors = [e for e in handler.events if e["type"] == "agent_error"]
        assert [e["content"] for e in errors] == [
            f"{GAIA_PROFILE.stream_ended_message} "
            f"The details are in this log folder: {log_dir}"
        ]

    def test_a_server_that_could_not_start_reads_like_the_outage_bar(
        self, tmp_path, monkeypatch, caplog
    ):
        """No raw server log lines and no "won't help": the daemon starts it again."""
        from gaia.llm.providers.lemonade import LemonadeEngineStartError

        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        raw = (
            "Embedded Lemonade exited immediately (exit code 4294967295) on port "
            "51539. Lemonade said: [error] architecture_defaults.json missing"
        )
        detail = LemonadeEngineStartError(
            reason=raw, log_file=tmp_path / "daemon.log"
        ).user_message

        class _P:
            agent_id = "gaia"

            def query_stream(self, body, **kw):
                return iter([{"type": "error", "detail": detail}])

        handler = _FakeSSEHandler()
        with caplog.at_level("WARNING"):
            relay_module.relay_query(
                handler, _P(), query="q", context=[], profile=GAIA_PROFILE
            )

        errors = [e for e in handler.events if e["type"] == "agent_error"]
        assert [e["content"] for e in errors] == [
            relay_module.ENGINE_START_FAILED_MESSAGE
        ]
        assert errors[0]["content"].startswith("The model server isn't answering")
        assert "architecture_defaults.json" in caplog.text

    def test_relay_replaces_the_daemons_api_wording(self, tmp_path, monkeypatch):
        """The daemon's synthetic crash frame names an HTTP endpoint for API
        callers; a chat user gets the profile's plain copy instead."""
        from gaia.daemon.relay import stream_ended_unexpectedly_detail

        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        daemon_frame = {
            "type": "error",
            "detail": stream_ended_unexpectedly_detail("gaia"),
            "source": "daemon_relay",
        }

        class _P:
            agent_id = "gaia"

            def query_stream(self, body, **kw):
                return iter([{"type": "status", "message": "x"}, daemon_frame])

        handler = _FakeSSEHandler()
        relay_module.relay_query(
            handler, _P(), query="q", context=[], profile=GAIA_PROFILE
        )

        errors = [e for e in handler.events if e["type"] == "agent_error"]
        assert [e["content"] for e in errors] == [GAIA_PROFILE.stream_ended_message]
        assert errors[0]["fatal"] is True
        assert errors[0]["failure"] == "agent_failed"

    def test_a_failed_start_shows_plain_words_and_logs_the_detail(
        self, tmp_path, monkeypatch, caplog
    ):
        """The daemon's start failure names its internals and carries the
        agent's raw log tail; the chat gets plain words, the log gets it all."""
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        log_dir = tmp_path / "agents" / "gaia" / "logs"
        log_dir.mkdir(parents=True)
        detail = (
            "the daemon refused to ensure the 'gaia' sidecar: gaia sidecar failed "
            "to start after 3 attempts. Last failure: gaia sidecar exited early "
            "(code 1) before becoming healthy. Last log output: "
            "\u001b[37mINFO\u001b[0m | faiss.loader\n"
            "Traceback (most recent call last):\n"
            '  File "server.py", line 55, in <module>\n'
        )

        def _acquire(agent_id):
            raise SidecarSpawnError(detail)

        monkeypatch.setattr(daemon_client_module, "acquire_handle", _acquire)
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")

        with caplog.at_level("ERROR", logger=chat_helpers_module.logger.name):
            _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        errors = [e for e in handler.events if e["type"] == "agent_error"]
        assert [e["content"] for e in errors] == [
            f"{GAIA_PROFILE._start_failed_message()} "
            'The agent said: "File "server.py", line 55, in <module>". '
            f"The details are in this log folder: {log_dir}"
        ]
        assert errors[0]["fatal"] is True
        visible = errors[0]["content"].lower()
        for word in ("sidecar", "daemon", "ensure", "traceback", "\u001b"):
            assert word not in visible, word
        assert any(detail in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize(
        ("kind", "next_step"),
        [
            ("capacity", "Restart your PC to stop them"),
            ("mode_conflict", "Close that copy, or restart your PC"),
            ("not_installed", "update GAIA to the latest version or reinstall it"),
            ("service_unreachable", "Restart GAIA, then send your message again."),
            ("service_outdated", "Update GAIA to the latest version, then restart"),
        ],
    )
    def test_a_start_failure_outside_the_agent_names_its_own_fix(
        self, tmp_path, monkeypatch, kind, next_step
    ):
        """Resending can't fix these, and the agent's log never saw them, so
        each gets its own next step and points at GAIA's service log."""
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path / "host"))
        (tmp_path / "agents" / "gaia" / "logs").mkdir(parents=True)
        service_log = tmp_path / "host" / "daemon.log"
        service_log.parent.mkdir()
        service_log.write_text("", encoding="utf-8")

        def _acquire(agent_id):
            raise SidecarError("the daemon refused to ensure the sidecar", kind=kind)

        monkeypatch.setattr(daemon_client_module, "acquire_handle", _acquire)
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")
        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        [error] = [e["content"] for e in handler.events if e["type"] == "agent_error"]
        assert next_step.lower() in error.lower()
        assert error.endswith(f"The details are in this log: {service_log}")
        assert GAIA_PROFILE.start_failed_message not in error
        message = error.split(" The details are in")[0].lower()
        for word in ("sidecar", "daemon", "ensure"):
            assert word not in message, word

    @pytest.mark.parametrize("profile", [GAIA_PROFILE])
    def test_an_out_of_date_agent_says_update_gaia(self, profile):
        assert profile.start_failed_text("out_of_date") == (
            profile.version_upgrade_message
        )

    @pytest.mark.parametrize("kind", ["start_failed", ""])
    def test_a_crash_or_an_unnamed_failure_keeps_the_generic_wording(
        self, tmp_path, monkeypatch, kind
    ):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        assert GAIA_PROFILE.start_failed_text(kind) == (
            GAIA_PROFILE._start_failed_message()
        )

    def test_a_failed_start_shows_the_agents_last_line_and_its_saved_report(
        self, tmp_path, monkeypatch
    ):
        """gaiacpp that exits at launch: the user sees what it printed, the
        agent log button's folder, and the problem report the daemon saved."""
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        detail = (
            "the daemon refused to ensure the 'gaia' sidecar: Cannot start the "
            "GAIA agent: /bin/gaiacpp --version did not print a version (exit 1): "
            "'gaiacpp: fatal: cannot load model runtime\\n'. Switch back to the "
            "Python agent in Settings \u203a Models. Sidecar logs: /x/logs.\n"
            "A problem report for this was saved on this PC as "
            "GF-20261130-001904-b74e; nothing was sent anywhere."
        )
        text = GAIA_PROFILE.start_failed_text("start_failed", detail)

        assert 'The agent said: "gaiacpp: fatal: cannot load model runtime".' in text
        assert f"{tmp_path / 'agents' / 'gaia' / 'logs'}" in text
        assert text.endswith(
            "A problem report for this was saved on this PC as "
            "GF-20261130-001904-b74e; nothing was sent anywhere."
        )
        assert "--version" not in text and "Sidecar" not in text

    def test_a_start_failure_with_no_output_names_only_the_report(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        detail = "dev mode needs a source dir\nA problem report for this was saved on this PC as GF-20261130-001904-b74e; nothing was sent anywhere."
        text = GAIA_PROFILE.start_failed_text("", detail)

        assert "The agent said" not in text
        assert "GF-20261130-001904-b74e" in text

    def test_a_sidecar_error_detail_still_passes_through(self):
        class _P:
            agent_id = "gaia"

            def query_stream(self, body, **kw):
                return iter([{"type": "error", "detail": "Model not found"}])

        handler = _FakeSSEHandler()
        relay_module.relay_query(
            handler, _P(), query="q", context=[], profile=GAIA_PROFILE
        )

        errors = [e for e in handler.events if e["type"] == "agent_error"]
        assert [e["content"] for e in errors] == ["Model not found"]
        assert "failure" not in errors[0]


#: A damaged gaiacpp.exe: the daemon could not run it, so it printed nothing.
_GAIACPP_NEVER_RAN = (
    "the daemon refused to ensure the 'gaia' sidecar: Cannot start the GAIA "
    "agent: could not run C:\\Users\\me\\.gaia\\bin\\gaiacpp.exe --version to "
    "read its version: [WinError 193] %1 is not a valid Win32 application. "
    "Switch back to the Python agent in Settings \u203a Models. Sidecar "
    "logs: C:\\Users\\me\\.gaia\\agents\\gaia\\logs.\n"
    "A problem report for this was saved on this PC as "
    "GF-20261130-001904-b74e; nothing was sent anywhere."
)

#: gaiacpp launched, then died: its output is in the flagship's sidecar log.
_GAIACPP_CRASHED = (
    "the daemon refused to ensure the 'gaia' sidecar: gaia sidecar failed to "
    "start after 3 attempts. Last failure: gaia sidecar exited early (code 1) "
    "before becoming healthy. Last log output:\ngaiacpp: fatal: bad model\n"
)


class TestStartFailureFollowsTheChosenAgent:
    """#9581: Fast and light's start failure says it was Fast and light, and
    names a log folder only when the agent ran and wrote to it."""

    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        log_dir = tmp_path / "agents" / "gaia" / "logs"
        log_dir.mkdir(parents=True)
        return log_dir

    @pytest.fixture
    def fast_and_light(self, monkeypatch):
        from gaia.daemon.sidecars import fetch

        monkeypatch.setattr(fetch, "saved_flagship", lambda: "gaiacpp")

    def test_names_native_engine_and_offers_repair(self, home, fast_and_light):
        text = GAIA_PROFILE.start_failed_text("start_failed", _GAIACPP_CRASHED)

        assert text.startswith("GAIA couldn't start its Fast and light agent.")
        assert "update or reinstall GAIA" in text and "Full-featured" not in text
        assert GAIA_PROFILE.start_failed_message not in text

    def test_an_agent_that_never_ran_names_no_log_folder(self, home, fast_and_light):
        text = GAIA_PROFILE.start_failed_text("start_failed", _GAIACPP_NEVER_RAN)

        assert "log folder" not in text
        assert str(home) not in text
        assert "WinError" not in text and "Sidecar" not in text
        assert text.endswith(
            "A problem report for this was saved on this PC as "
            "GF-20261130-001904-b74e; nothing was sent anywhere."
        )

    def test_an_agent_that_ran_and_crashed_keeps_its_log_folder(
        self, home, fast_and_light
    ):
        text = GAIA_PROFILE.start_failed_text("start_failed", _GAIACPP_CRASHED)

        assert 'The agent said: "gaiacpp: fatal: bad model".' in text
        assert text.endswith(f"The details are in this log folder: {home}")

    def test_full_featured_keeps_its_own_wording(self, home, monkeypatch):
        from gaia.daemon.sidecars import fetch

        monkeypatch.setattr(fetch, "saved_flagship", lambda: "gaiapy")
        text = GAIA_PROFILE.start_failed_text("start_failed", _GAIACPP_CRASHED)

        assert text.startswith(GAIA_PROFILE.start_failed_message)
        assert "Fast and light" not in text

    def test_a_terminal_pin_onto_python_is_not_blamed_on_fast_and_light(
        self, home, fast_and_light, monkeypatch
    ):
        from gaia.daemon.sidecars import fetch

        monkeypatch.setattr(fetch, "pinned_flagship", lambda: "gaiapy")
        text = GAIA_PROFILE.start_failed_text("start_failed", _GAIACPP_CRASHED)

        assert text.startswith(GAIA_PROFILE.start_failed_message)
        assert "Fast and light" not in text

    def test_the_chat_card_names_fast_and_light(
        self, home, fast_and_light, monkeypatch
    ):
        def _acquire(agent_id):
            raise SidecarSpawnError(_GAIACPP_NEVER_RAN)

        monkeypatch.setattr(daemon_client_module, "acquire_handle", _acquire)
        handler = _FakeSSEHandler()
        request = ChatRequest(session_id="s1", message="hi", agent_type="gaia")
        _dispatch_sidecar_query(handler, request, [], "m", "gaia")

        [error] = [e["content"] for e in handler.events if e["type"] == "agent_error"]
        assert error.startswith("GAIA couldn't start its Fast and light agent.")
        assert "log folder" not in error


@pytest.mark.skipif(
    importlib.util.find_spec("gaiapy") is None,
    reason="flagship package required to read its real tool registry",
)
class TestGaiaToolMapsMatchTheFlagship:
    """The maps against the agent's ACTUAL registry, both directions.

    The repo-wide scan above passes an entry for any ``@tool`` in the tree,
    including ones the flagship never composes — six FileIO/code entries sat
    in the mutating set that way, while the agent's real memory writes
    (``remember`` / ``forget`` / ``update_memory``) were in neither map and so
    scrolled past with no visible marker.
    """

    @pytest.fixture(scope="class")
    def flagship_tools(self):
        # Mirrors hub/agents/gaia/python/tests/test_full_tool_bundles.py's
        # fixture: memory off for construction (no embedder in CI), store
        # faked so register_memory_tools still runs.
        from gaia_reference.agent import GaiaAgent, GaiaAgentConfig

        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("GAIA_MEMORY_DISABLED", "1")
            # An inherited local model path would require a live catalog probe.
            config = GaiaAgentConfig(model_id="Gemma-4-E4B-it-GGUF", silent_mode=True)
            agent = GaiaAgent(config=config)
            agent._memory_store = object()
            agent._register_tools()
            # A skill test that imports a tools.py leaves its bare-named tools in
            # the shared registry; those carry no label by design.
            return {
                name
                for name, entry in agent._tools_registry.items()
                if not self._defined_in_a_skill(entry)
            }

    @staticmethod
    def _defined_in_a_skill(entry):
        import inspect
        from pathlib import Path

        fn = inspect.unwrap(entry.get("function"))
        code = getattr(fn, "__code__", None)
        if code is None:
            return False
        parts = Path(code.co_filename).parts
        return any(a == "hub" and b == "skills" for a, b in zip(parts, parts[1:]))

    def test_the_registry_was_actually_read(self, flagship_tools):
        assert len(flagship_tools) > 50, "registry looks empty — fixture broke"

    # No "every entry is registered" assertion here on purpose: what the
    # flagship registers varies with optional dependencies (run_python comes
    # and goes), so a superset entry is inert and an exact match would flake.
    # The repo-wide scan above owns the deadness direction.

    def test_every_registered_tool_has_a_label(self, flagship_tools):
        """Humanizing is a fallback, not a plan — an unlabeled tool means
        nobody decided how it should read."""
        unlabeled = sorted(flagship_tools - set(GAIA_PROFILE.tool_labels))
        assert not unlabeled, f"registered tools with no label: {unlabeled}"

    def test_the_memory_writes_are_marked_mutating(self, flagship_tools):
        """They change what the agent remembers about the user, permanently."""
        for tool in ("remember", "forget", "update_memory"):
            assert tool in flagship_tools, f"{tool} is no longer registered"
            assert tool in GAIA_PROFILE.mutating_tools


def test_profile_for_unknown_agent_is_none():
    assert profile_for("nope") is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
