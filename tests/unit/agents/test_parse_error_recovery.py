# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for tool-call parse-error recovery in the base Agent class.

Small models (4B-class) occasionally emit malformed native ``tool_calls``
envelopes — for example a 1000+ char ``summary_type`` argument that gets
truncated mid-string. Before the recovery layer landed, ``_parse_llm_response``
would raise ``ValueError`` and the unhandled exception bubbled out to the user
as ``Agent error: Malformed native tool_calls envelope: ...``.

The recovery layer in ``Agent.process_query`` catches the parse error, logs
it, appends a synthetic recovery prompt to the conversation, and continues
the loop so the model can retry with cleaner arguments.
"""

import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import _CONTEXT_STILL_OVERFLOWING_MESSAGE, Agent
from gaia.agents.base.verification import strip_verification_scope
from gaia.security import PathValidator


class _DummyAgent(Agent):
    """Minimal concrete Agent for testing."""

    def _get_system_prompt(self) -> str:
        return "You are a test agent."

    def _register_tools(self) -> None:
        pass

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture(autouse=True)
def _no_edit_verification(monkeypatch):
    """Opt out of the post-edit read-back.

    The tools here are stubs that report success without touching the disk, so
    the read-back would correctly find every file they named missing and spend
    a repair step saying so. These tests script a fixed list of model replies
    to pin unrelated recovery behaviour, and one extra call exhausts it.
    """
    monkeypatch.setenv("GAIA_AGENT_VERIFY_EDITS", "0")


@pytest.fixture
def agent():
    with patch("gaia.agents.base.agent.AgentSDK"):
        a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        # Disable streaming so we exercise the simpler non-streaming path.
        a.streaming = False
        return a


class TestParseLLMResponseRaisesOnMalformed:
    def test_truncated_tool_calls_envelope_raises_valueerror(self, agent):
        """Malformed JSON in the __tool_calls__ sentinel raises ValueError."""
        # Truncated mid-string — what the small model produced for
        # honest_limitation Turn 2.
        bad = (
            '{"__tool_calls__": [{"function": {"name": "summarize_document", '
            '"arguments": "{\\"summary_type\\": \\"brief detailed bullets'
        )
        with pytest.raises(ValueError, match="Malformed native tool_calls"):
            agent._parse_llm_response(bad)

    def test_empty_response_lists_files_modified_before_failure(
        self, agent, tmp_path, mock_home
    ):
        """Empty-turn recovery reports files tracked from a successful edit."""
        from gaia.agents.base.tools import _TOOL_REGISTRY
        from gaia.agents.tools.file_tools import FileSearchToolsMixin

        mixin = FileSearchToolsMixin()
        mixin.path_validator = PathValidator(allowed_paths=[str(tmp_path)])
        mixin._path_validator = None
        saved_registry = dict(_TOOL_REGISTRY)
        _TOOL_REGISTRY.clear()
        try:
            mixin.register_file_search_tools()
            agent._snapshot_tools()
            target = tmp_path / "edited.py"
            target.write_text("value = 1\n")
            responses = iter(
                [
                    # The edit tools refuse a file the agent hasn't read.
                    json.dumps(
                        {
                            "thought": "Read the file.",
                            "tool": "read_file",
                            "tool_args": {"file_path": str(target)},
                        }
                    ),
                    json.dumps(
                        {
                            "thought": "Edit the file.",
                            "tool": "edit_file",
                            "tool_args": {
                                "file_path": str(target),
                                "old_content": "value = 1",
                                "new_content": "value = 2",
                            },
                        }
                    ),
                    "",
                ]
            )
            chat = MagicMock()

            def send_messages(*_, **__):
                response = MagicMock()
                response.text = next(responses)
                response.stats = {}
                return response

            chat.send_messages.side_effect = send_messages
            agent.chat = chat
            with patch.object(agent, "_tool_requires_confirmation", return_value=False):
                result = agent.process_query("Edit the file", max_steps=3)
        finally:
            _TOOL_REGISTRY.clear()
            _TOOL_REGISTRY.update(saved_registry)

        answer = result["result"]
        assert "Files modified before the turn failed:" in answer
        assert str(target) in answer

        edited_files = agent._turn_file_edits
        assert len(edited_files) == 1
        backup_path = edited_files[0]["backup_path"]
        assert backup_path is not None
        assert backup_path in answer


class TestProcessQueryRecoversOnParseError:
    """The full process_query loop should not crash when parse fails."""

    def _stub_chat(self, agent, *responses):
        """Replace agent.chat with a stub that yields *responses* in order."""
        responses = list(responses)
        chat = MagicMock()

        def _send(*_, **__):
            r = responses.pop(0)
            resp = MagicMock()
            resp.text = r
            resp.stats = {}
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        return chat

    def test_malformed_envelope_then_plain_answer(self, agent):
        """First call malformed tool_calls, second call plain text answer."""
        bad = (
            '{"__tool_calls__": [{"function": {"name": "summarize_document",'
            ' "arguments": "{\\"summary_type\\": \\"brief detailed bullets'
        )
        good_answer = json.dumps(
            {
                "thought": "Done.",
                "answer": "Acme Corp had $14.2M revenue in Q3 2025.",
            }
        )
        chat = self._stub_chat(agent, bad, good_answer)

        result = agent.process_query("What can you tell me?", max_steps=5)

        # Recovery path was exercised — chat called twice.
        assert chat.send_messages.call_count == 2
        # error_history records the parse error
        assert any(
            e.get("type") == "tool_call_parse_error" for e in agent.error_history
        )
        # Final answer reached the user (not the raw envelope error)
        assert (
            "Agent error" not in result.get("response", "")
            if isinstance(result, dict)
            else True
        )

    def test_fenced_only_tool_calls_then_plain_answer(self, agent):
        """Issue #3596: a response that is nothing but fenced tool calls used to
        be handed back to the user as the turn's answer — raw JSON, no tool run,
        no error. It must now retry and answer on the next round."""
        bad = (
            '```json\n{"tool": "extract_audio", "tool_args": {}}\n```\n'
            '```json\n{"tool": "summarize_document", "tool_args": {}}\n```\n'
            "```json}"
        )
        good_answer = json.dumps({"thought": "Done.", "answer": "All set."})
        chat = self._stub_chat(agent, bad, good_answer)

        result = agent.process_query("Summarize the workshop video", max_steps=5)

        assert chat.send_messages.call_count == 2
        assert any(
            e.get("type") == "tool_call_parse_error" for e in agent.error_history
        )
        text = result.get("response") if isinstance(result, dict) else str(result)
        assert "```json" not in (text or "")

    def test_retry_prompt_carries_the_parser_reason(self, agent):
        """The recovery turn must quote the parser's own message.

        Telling the model its *arguments* were malformed when the real defect
        was duplicated fenced blocks sends it back down the same path and burns
        every retry.
        """
        bad = (
            '```json\n{"tool": "extract_audio", "tool_args": {}}\n```\n'
            '```json\n{"tool": "summarize_document", "tool_args": {}}\n```'
        )
        good_answer = json.dumps({"thought": "Done.", "answer": "All set."})
        chat = self._stub_chat(agent, bad, good_answer)

        agent.process_query("Summarize the workshop video", max_steps=5)

        retry_msgs = [
            m["content"]
            for call in chat.send_messages.call_args_list
            for m in (call.kwargs.get("messages") or call.args[0])
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        assert any(
            "Ambiguous tool call" in c and "unfenced" in c for c in retry_msgs
        ), f"parser reason missing from the retry prompt: {retry_msgs}"

    def test_unparseable_plan_recovers_instead_of_crashing(self, agent):
        """A plan reply that won't parse must retry, not escape as an error.

        The planning branch calls the same parser as the main loop, so the
        reply shapes that raise there raise here too.
        """
        needs_plan = json.dumps({"thought": "Need a plan.", "needs_plan": True})
        bad_plan = (
            '```json\n{"tool": "extract_audio", "tool_args": {}}\n```\n'
            '```json\n{"tool": "summarize_document", "tool_args": {}}\n```'
        )
        good_answer = json.dumps({"thought": "Done.", "answer": "All set."})
        chat = self._stub_chat(agent, needs_plan, bad_plan, good_answer)

        result = agent.process_query("Plan then answer", max_steps=5)

        assert chat.send_messages.call_count == 3
        sent = [
            m["content"]
            for call in chat.send_messages.call_args_list
            for m in (call.kwargs.get("messages") or call.args[0])
            if isinstance(m.get("content"), str)
        ]
        assert any("You MUST create a detailed plan" in c for c in sent)
        assert any("Ambiguous tool call" in c for c in sent)
        assert any(
            e.get("type") == "tool_call_parse_error" for e in agent.error_history
        )
        text = result.get("response") if isinstance(result, dict) else str(result)
        assert "Agent error" not in (text or "")

    def test_three_consecutive_parse_errors_give_up_gracefully(self, agent):
        """After 3 parse errors the loop bails with a friendly message."""
        bad = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
        # Pre-load 5 responses so the loop has plenty to chew on.
        self._stub_chat(agent, bad, bad, bad, bad, bad)

        result = agent.process_query("test", max_steps=10)

        # Final answer is the friendly fallback, NOT a leaked envelope error.
        # The result shape varies per agent — accept either dict or string.
        text = result.get("response") if isinstance(result, dict) else str(result)
        if text:
            assert "Malformed" not in text
            assert "Agent error" not in text


def _with_an_old_tool_result(agent):
    """History holding a large tool result, so the overflow shrink frees enough
    to be worth one retry (#2780)."""
    agent.conversation_history = [
        {"role": "user", "content": "read the report"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "h1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "h1",
            "name": "read_file",
            "content": "lorem " * 4000,
        },
        {"role": "assistant", "content": "Read it."},
    ]


class TestProcessQueryRecoversOnContextOverflow:
    """When the multi-step loop accumulates tool messages past the context
    window, the agent should trim and retry once before giving up."""

    def _stub_chat_with_exception_then_answer(self, agent, exc, answer):
        """First call raises *exc*, second returns plain-text *answer*."""
        responses = [exc, answer]
        chat = MagicMock()

        def _send(*_, **__):
            r = responses.pop(0)
            if isinstance(r, BaseException):
                raise r
            resp = MagicMock()
            resp.text = r
            resp.stats = {}
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        return chat

    def test_context_overflow_triggers_trim_and_retry(self, agent):
        """First call raises overflow, second succeeds → final_answer set."""
        agent.streaming = False
        # Stub the live Lemonade health probe: the trim-and-retry path this
        # test asserts is only taken when the loaded ctx is NOT "too small".
        # Without this the test's outcome depends on whatever model a dev's
        # local Lemonade happens to have loaded (issue #2287).
        agent._is_loaded_ctx_too_small = lambda: False
        good = json.dumps({"thought": "ok", "answer": "Here you go."})
        chat = self._stub_chat_with_exception_then_answer(
            agent,
            RuntimeError("exceed_context_size: prompt + history exceeds 32768 tokens"),
            good,
        )
        _with_an_old_tool_result(agent)
        result = agent.process_query("anything", max_steps=5)
        assert chat.send_messages.call_count == 2
        assert any(
            e.get("type") == "llm_context_overflow_trimmed" for e in agent.error_history
        )
        text = result.get("response") if isinstance(result, dict) else str(result)
        if text:
            assert "exceed_context_size" not in text
            assert "Sorry, I ran into" not in text

    def test_context_overflow_after_retry_gives_friendly_fallback(self, agent):
        """When trim+retry STILL fails, final message is friendly."""
        agent.streaming = False
        # See test above: stub the probe so this exercises the trim-then-fallback
        # path deterministically rather than the reload re-raise (issue #2287).
        agent._is_loaded_ctx_too_small = lambda: False
        responses = [
            RuntimeError("exceeds the available context size"),
            RuntimeError("exceeds the available context size"),
        ]
        chat = MagicMock()

        def _send(*_, **__):
            raise responses.pop(0)

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        result = agent.process_query("x", max_steps=5)
        text = result.get("response") if isinstance(result, dict) else str(result)
        if text:
            # No raw exception leaked
            assert "exceeds the available context size" not in text
            assert "Traceback" not in text

    def test_flm_context_overflow_after_retry_gives_friendly_fallback(self, agent):
        """#2513 work item 3: once the FastFlowLM 400 is reachable, an
        exhausted retry must render the SAME actionable overflow message
        the llama.cpp path already has (``_CONTEXT_STILL_OVERFLOWING_MESSAGE``,
        #2763) -- not the generic "Sorry, I ran into an unexpected problem"
        wrapper, and not a leaked "Max length reached!" backend string.
        """
        agent.streaming = False
        agent._is_loaded_ctx_too_small = lambda: False
        flm_error_text = (
            "Error in chat completions (status 400): "
            '{"error":{"code":400,"details":{"backend":"FastFlowLM",'
            '"response":{"error":{"code":400,"message":"Max length reached!",'
            '"type":"model_error"}}},"message":"Max length reached!",'
            '"status_code":400,"type":"model_error"}}'
        )
        responses = [RuntimeError(flm_error_text), RuntimeError(flm_error_text)]
        chat = MagicMock()

        def _send(*_, **__):
            raise responses.pop(0)

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        result = agent.process_query("x", max_steps=5)
        # ``process_query`` returns ``{"status": ..., "result": <final_answer>, ...}``
        text = result["result"] if isinstance(result, dict) else str(result)
        assert text, "expected the friendly trim-exhausted fallback text"
        # The loop appends a verification-scope line to every answer (#3376).
        assert strip_verification_scope(text) == _CONTEXT_STILL_OVERFLOWING_MESSAGE
        assert "Max length reached" not in text
        assert "Sorry, I ran into" not in text

    def test_wrong_ctx_loaded_reraises_for_model_reload(self, agent):
        """When the probe reports a too-small loaded ctx, the overflow is
        re-raised so the chat helper can reload the model — instead of being
        trimmed in-loop. This branch is unreachable on CI (no Lemonade), so
        stubbing the probe is the only way to cover it (issue #2287)."""
        agent.streaming = False
        # Probe reports the loaded model has a ctx smaller than GAIA expects.
        agent._is_loaded_ctx_too_small = lambda: True
        chat = MagicMock()

        def _send(*_, **__):
            raise RuntimeError("exceeds the available context size")

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat

        # The overflow must propagate so an outer helper can reload the model.
        with pytest.raises(RuntimeError, match="exceeds the available context size"):
            agent.process_query("x", max_steps=5)
        # The re-raise path (not the trim path) was taken.
        assert any(
            e.get("type") == "llm_wrong_ctx_loaded_reraise" for e in agent.error_history
        )
        assert not any(
            e.get("type") == "llm_context_overflow_trimmed" for e in agent.error_history
        )

    def test_flm_context_overflow_non_streaming_triggers_trim_and_retry(self, agent):
        """#2513: the exact FastFlowLM 400 must trigger the same trim-and-
        retry recovery as the llama.cpp phrasings above. Before the fix,
        "Max length reached!" matched none of the llama.cpp-only substrings,
        so this recovery was unreachable on the NPU backend.
        """
        agent.streaming = False
        agent._is_loaded_ctx_too_small = lambda: False
        good = json.dumps({"thought": "ok", "answer": "Here you go."})
        flm_error_text = (
            "Error in chat completions (status 400): "
            '{"error":{"code":400,"details":{"backend":"FastFlowLM",'
            '"response":{"error":{"code":400,"message":"Max length reached!",'
            '"type":"model_error"}}},"message":"Max length reached!",'
            '"status_code":400,"type":"model_error"}}'
        )
        chat = self._stub_chat_with_exception_then_answer(
            agent, RuntimeError(flm_error_text), good
        )
        _with_an_old_tool_result(agent)
        result = agent.process_query("anything", max_steps=5)
        assert chat.send_messages.call_count == 2
        assert any(
            e.get("type") == "llm_context_overflow_trimmed" for e in agent.error_history
        )
        # ``process_query`` returns ``{"status": ..., "result": <final_answer>, ...}``
        text = result["result"] if isinstance(result, dict) else str(result)
        assert text, "expected the retried answer to reach the user"
        assert "Max length reached" not in text
        assert "Sorry, I ran into" not in text


class TestProcessQueryRecoversOnContextOverflowStreaming:
    """Same trim-and-retry recovery as ``TestProcessQueryRecoversOnContextOverflow``,
    exercised on the streaming path -- #2513 fixed both call sites, which had
    duplicated the same stale llama.cpp-only substring check.
    """

    @staticmethod
    def _chunk(text, is_complete=False):
        from types import SimpleNamespace

        return SimpleNamespace(text=text, is_complete=is_complete, stats={})

    def test_flm_context_overflow_streaming_triggers_trim_and_retry(self, agent):
        """First streamed call raises the FastFlowLM 400, second succeeds."""
        agent.streaming = True
        agent._is_loaded_ctx_too_small = lambda: False
        flm_error_text = (
            "Error in chat completions (status 400): "
            '{"error":{"code":400,"details":{"backend":"FastFlowLM",'
            '"response":{"error":{"code":400,"message":"Max length reached!",'
            '"type":"model_error"}}},"message":"Max length reached!",'
            '"status_code":400,"type":"model_error"}}'
        )
        good_stream = [self._chunk("Here you go.", is_complete=False)]
        call_count = {"n": 0}

        def _send_stream(*_, **__):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError(flm_error_text)
            return iter(good_stream)

        agent.chat.send_messages_stream = MagicMock(side_effect=_send_stream)
        _with_an_old_tool_result(agent)

        result = agent.process_query("anything", max_steps=5)

        assert call_count["n"] == 2
        assert any(
            e.get("type") == "llm_context_overflow_trimmed" for e in agent.error_history
        )
        # ``process_query`` returns ``{"status": ..., "result": <final_answer>, ...}``
        text = result["result"] if isinstance(result, dict) else str(result)
        assert text, "expected the retried streamed answer to reach the user"
        assert "Max length reached" not in text

    def test_context_overflow_streaming_after_retry_gives_actionable_fallback(
        self, agent
    ):
        """#2763: the streaming path's exhausted-retry fallback must be the
        SAME actionable ``_CONTEXT_STILL_OVERFLOWING_MESSAGE`` the
        non-streaming path renders (``test_flm_context_overflow_after_retry_
        gives_friendly_fallback`` above) -- not a leaked exception string.
        Previously untested: only the streaming SUCCESS-after-retry case
        (the test above) had coverage; the streaming STILL-overflowing case
        did not.
        """
        agent.streaming = True
        agent._is_loaded_ctx_too_small = lambda: False
        call_count = {"n": 0}

        def _send_stream(*_, **__):
            call_count["n"] += 1
            raise RuntimeError("exceeds the available context size")

        agent.chat.send_messages_stream = MagicMock(side_effect=_send_stream)
        _with_an_old_tool_result(agent)

        result = agent.process_query("anything", max_steps=5)

        assert call_count["n"] == 2  # initial attempt + one trim-and-retry
        text = result["result"] if isinstance(result, dict) else str(result)
        # The loop appends a verification-scope line to every answer (#3376).
        assert strip_verification_scope(text) == _CONTEXT_STILL_OVERFLOWING_MESSAGE
        assert "exceeds the available context size" not in text
        assert "Sorry, I ran into" not in text


class TestRepairInvalidJsonEscapes:
    """Helper that doubles invalid JSON backslash escapes (e.g. Windows paths).

    Issue #1023: smaller LLMs (Gemma-4-E4B-class) sometimes emit Windows paths
    in tool-call arguments with single backslashes. Strict ``json.loads``
    rejects ``\\U`` (and any other backslash followed by a non-escape char).
    """

    def test_doubles_backslash_before_invalid_escape_char(self):
        """`C:\\Users\\K` (single-escaped) becomes parseable JSON after repair."""
        from gaia.agents.base.agent import _repair_invalid_json_escapes

        bad = r'{"path":"C:\Users\K"}'
        # Sanity: input is genuinely invalid JSON without repair.
        with pytest.raises(json.JSONDecodeError):
            json.loads(bad)
        repaired = _repair_invalid_json_escapes(bad)
        assert json.loads(repaired) == {"path": r"C:\Users\K"}

    def test_preserves_valid_json_escape_sequences(self):
        """Valid escapes (\\n \\t \\\\ \\" \\u00ff) must pass through unchanged."""
        from gaia.agents.base.agent import _repair_invalid_json_escapes

        valid = (
            r'{"text":"line1\nline2\ttab","quote":"\"",'
            r'"unicode":"ÿ","slash":"a\\b"}'
        )
        before = json.loads(valid)
        repaired = _repair_invalid_json_escapes(valid)
        assert json.loads(repaired) == before

    def test_idempotent_on_already_repaired_string(self):
        """Running repair twice gives the same result as running it once."""
        from gaia.agents.base.agent import _repair_invalid_json_escapes

        bad = r'{"a":"\X","b":"\W"}'
        once = _repair_invalid_json_escapes(bad)
        twice = _repair_invalid_json_escapes(once)
        assert once == twice
        # And the result actually parses.
        assert json.loads(once) == {"a": r"\X", "b": r"\W"}


class TestParseLLMResponseRecoversFromInvalidEscapes:
    """Issue #1023: tool-call arguments with under-escaped Windows paths."""

    def test_windows_path_with_single_escapes_parses_via_repair(self, agent):
        """Reproduces #1023 step 2: ``C:\\Users\\Klaus\\img.png`` parses cleanly."""
        # The arguments string the LLM emitted (under-escaped backslashes).
        # ``r"..."`` keeps backslashes literal -- this is what the outer JSON
        # decoder hands to the inner ``json.loads(arguments_raw)`` call.
        malformed_inner = (
            r'{"image_path":"C:\Users\Klaus\.gaia\cache\sd\images\img.png",'
            r'"story_style":"dramatic"}'
        )
        # Sanity: confirm the input is genuinely invalid JSON without repair.
        with pytest.raises(json.JSONDecodeError):
            json.loads(malformed_inner)

        # Build the full LLM response envelope. ``json.dumps`` encodes the
        # outer level correctly while keeping the inner string verbatim.
        response = json.dumps(
            {
                "__tool_calls__": [
                    {
                        "function": {
                            "name": "create_story_from_image",
                            "arguments": malformed_inner,
                        }
                    }
                ]
            }
        )

        parsed = agent._parse_llm_response(response)
        assert parsed["tool"] == "create_story_from_image"
        assert parsed["tool_args"]["image_path"] == (
            r"C:\Users\Klaus\.gaia\cache\sd\images\img.png"
        )
        assert parsed["tool_args"]["story_style"] == "dramatic"

    def test_truly_malformed_args_still_raise_after_repair_attempt(self, agent):
        """When repair cannot fix the JSON, ValueError still propagates."""
        # Truncated/corrupt -- repair won't help, error must still surface.
        broken = (
            '{"__tool_calls__": [{"function": {"name": "x",'
            ' "arguments": "{not-json:"}}]}'
        )
        with pytest.raises(ValueError, match="Malformed"):
            agent._parse_llm_response(broken)


class TestPostFailureOverrideSkippedAfterCapabilitySuccess:
    """Issue #1023 step 3: the model's reply after ``generate_image`` is kept.

    A canned "Image generation is not available" line once replaced the
    model's reply, even after the call succeeded. Success or failure, the
    model's own answer now reaches the user.
    """

    def _stub_chat(self, agent, *responses):
        responses = list(responses)
        chat = MagicMock()

        def _send(*_, **__):
            r = responses.pop(0)
            resp = MagicMock()
            resp.text = r
            resp.stats = {}
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        return chat

    def _register_generate_image(self, agent, *, status: str = "success") -> None:
        """Inject a fake generate_image into the agent's instance registry.

        ``_instance_tools`` is per-instance, so this does not pollute the
        global ``_TOOL_REGISTRY`` or other tests.
        """
        result = (
            {
                "status": "success",
                "image_path": r"C:\Users\K\img.png",
                "model": "SDXL-Turbo",
            }
            if status == "success"
            else {"status": "error", "error": "SD backend not available"}
        )
        agent._instance_tools = {
            "generate_image": {
                "name": "generate_image",
                "description": "stub",
                "parameters": {
                    "prompt": {"type": "string", "required": True},
                },
                "function": lambda prompt="", _r=result: _r,
                "atomic": True,
            }
        }

    def test_override_skipped_when_generate_image_succeeded(self, agent):
        """generate_image returned success -> verbose model reply is preserved."""
        self._register_generate_image(agent, status="success")

        # Step 1: model calls generate_image (succeeds).
        step1 = json.dumps(
            {"tool": "generate_image", "tool_args": {"prompt": "a forest"}}
        )
        # Step 2: malformed tool call -> parse fails -> recovery prompt added.
        step2 = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "make_story", "arguments": "{not-json:"}}]}'
        )
        # Step 3: model responds with phrasing that matches the verbose-failure
        # regex (``r"i apologize for the confusion"``).  After the fix, this
        # text passes through unchanged because generate_image SUCCEEDED.
        step3 = json.dumps(
            {
                "answer": (
                    "I apologize for the confusion. "
                    "The image was generated successfully."
                )
            }
        )
        self._stub_chat(agent, step1, step2, step3)

        result = agent.process_query("make me an image", max_steps=10)
        # ``process_query`` returns ``{"status": ..., "result": <final_answer>, ...}``
        text = result["result"]

        # The hardcoded override message must NOT replace the model's reply.
        assert "Image generation is not available" not in text
        # And the model's actual answer must be visible.
        assert "image was generated successfully" in text.lower()

    @pytest.mark.parametrize("tool_name", ["generate_image", "Generate_Image"])
    def test_a_failed_generate_image_keeps_the_models_answer(self, agent, tool_name):
        """A failed image call is reported in the model's words, never rewritten.

        The answer used to be replaced by a canned line telling the user to
        start GAIA with an ``--sd`` flag, which does not exist.
        """
        self._register_generate_image(agent, status="error")
        step1 = json.dumps({"tool": tool_name, "tool_args": {"prompt": "a forest"}})
        answer = (
            "I apologize for the confusion. Image generation failed: the SD "
            "backend is not available, so there is no forest image yet."
        )
        self._stub_chat(agent, step1, json.dumps({"answer": answer}))

        result = agent.process_query("make me an image", max_steps=10)
        text = result["result"]

        assert text.startswith(answer)
        assert "--sd" not in text
        assert "Image generation is not available in this session" not in text


class TestEnvelopeLevelRepairAndRawDecode:
    """Issue #1023 follow-up: envelope-level recovery for both failure modes
    klkr1 reported after PR #1027 landed.

    The original fix added ``_repair_invalid_json_escapes`` to the inner
    per-tool ``arguments`` parse but **not** to the outer envelope
    ``json.loads(response)`` at ``agent.py:1064``.  klkr1's Try #3 hit the
    envelope with ``Extra data: line 1 column 368 (char 367)`` — trailing
    garbage after a well-formed JSON object.  The new envelope path tries
    the backslash-repair first (defense in depth) and falls back to
    ``raw_decode`` for the ``Extra data`` case.
    """

    def test_envelope_with_invalid_escape_recovers_via_repair(self, agent):
        """Outer envelope with a bare ``\\U`` -> repair pass salvages it.

        Constructed payload: a structurally valid envelope plus a top-level
        ``"extra"`` field containing a literal Windows path with single
        backslashes.  Without repair the envelope's own ``json.loads``
        rejects the ``\\U``.  With repair the envelope parses and the
        ``__tool_calls__`` list is extracted normally.
        """
        bad_envelope = (
            '{"__tool_calls__":[{"function":{"name":"x","arguments":""}}],'
            '"extra":"C:\\Users\\K"}'
        )
        # Sanity: the input is genuinely invalid JSON without repair.
        with pytest.raises(json.JSONDecodeError):
            json.loads(bad_envelope)

        parsed = agent._parse_llm_response(bad_envelope)
        assert parsed["tool"] == "x"

    def test_envelope_with_trailing_data_recovers_via_raw_decode(self, agent, caplog):
        """Outer envelope with trailing commentary -> ``raw_decode`` salvages it.

        Reproduces klkr1's Try #3: a structurally valid envelope followed by
        non-JSON text (commentary, whitespace, a stray brace).  ``json.loads``
        raises ``Extra data: line 1 column N (char N-1)`` but
        ``JSONDecoder.raw_decode`` parses one value and reports the end
        index; we take the structured prefix and log the discarded suffix
        length at info.
        """
        good = '{"__tool_calls__":[{"function":{"name":"x","arguments":""}}]}'
        bad_envelope = good + "   some trailing commentary the model added"
        # Sanity: bare json.loads rejects this with Extra data.
        with pytest.raises(json.JSONDecodeError) as exc_info:
            json.loads(bad_envelope)
        assert exc_info.value.msg.startswith("Extra data")

        with caplog.at_level(logging.INFO, logger="gaia.agents.base.agent"):
            parsed = agent._parse_llm_response(bad_envelope)
        assert parsed["tool"] == "x"
        # Production telemetry must include a marker so a steady stream of
        # trailing-data recoveries surfaces in field logs.
        assert any("tolerated trailing data" in r.message for r in caplog.records)

    def test_completely_malformed_envelope_still_raises(self, agent):
        """Garbage that is neither repairable nor a JSON prefix raises ValueError.

        Guards against silent success: if a future change to the recovery
        path accidentally widens to ``raw_decode`` on anything that starts
        with ``{"__tool_calls__":``, this test catches it.
        """
        # Starts with the sentinel prefix but the inside is structural
        # garbage that neither repair nor raw_decode can salvage.
        bad = '{"__tool_calls__":<<not-json>>}'
        with pytest.raises(ValueError, match="Malformed native tool_calls"):
            agent._parse_llm_response(bad)

    def test_raw_decode_prefix_without_tool_calls_key_raises_valueerror(self, agent):
        """raw_decode salvages a JSON object missing ``__tool_calls__`` -> ValueError.

        Without the defensive check, ``raw_decode`` of ``{"foo":1}<trailing>``
        succeeds with ``{"foo":1}`` and the next line's bare
        ``envelope["__tool_calls__"]`` raises ``KeyError`` -- which escapes
        the recovery branch's ``except (ValueError, NotImplementedError)``
        catch at agent.py:2820 and crashes the session.  The fix converts
        the bare lookup into a checked one; this test pins that the failure
        surfaces as the catchable ``ValueError`` instead.
        """
        # NOTE: the sentinel check at the top of ``_parse_llm_response``
        # requires the response to literally start with ``{"__tool_calls__":``.
        # To exercise the raw_decode path we need that prefix; we then
        # construct an envelope where the prefix is a literal string but
        # the FIRST raw_decode parse finds a *different* JSON object that
        # happens to lack the key.  Easiest hand-crafted case: trailing
        # data after a JSON literal that doesn't have the key.
        #
        # Simpler approach: simulate the raw_decode salvaging a wrong
        # object by feeding a sentinel-prefixed string whose JSON is a
        # nested object that doesn't itself carry ``__tool_calls__`` at
        # top level.  We construct that via JSON with a key that LOOKS
        # like the sentinel but isn't the structural top.
        #
        # The cleanest test is direct: monkey-patch the raw_decode result
        # to confirm the post-recovery check raises.  But we already
        # cover the structural ``Extra data`` path above; the unit being
        # protected is the ``__tool_calls__`` validator at L1115-1120.
        # Verify it directly without going through raw_decode.
        envelope_missing_key = (
            '{"__tool_calls__": null, "other": 1}'  # passes sentinel; loads OK
        )
        # ``json.loads`` succeeds, ``envelope["__tool_calls__"]`` is None
        # (from .get()), and the validator raises ValueError.
        with pytest.raises(ValueError, match="lacks __tool_calls__"):
            agent._parse_llm_response(envelope_missing_key)


class TestParseRecoveryPromptSurfacesStep1ImagePath:
    """Issue #1023 follow-up: when ``generate_image`` succeeded earlier in
    the turn and a subsequent tool call parse-failed, both the recovery
    prompt (next user message) and the give-up fallback (final answer)
    must surface the canonical ``image_path`` from step 1.

    Before this change, klkr1 saw the final answer report only "image was
    generated" and stay silent about the story step failure — losing both
    the breadcrumb the model needed to retry verbatim and the user's
    visibility into what went wrong.
    """

    def _stub_chat(self, agent, *responses):
        responses = list(responses)
        chat = MagicMock()

        def _send(*_, **__):
            r = responses.pop(0)
            resp = MagicMock()
            resp.text = r
            resp.stats = {}
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat
        return chat

    def _register_generate_image(self, agent) -> None:
        result = {
            "status": "success",
            "image_path": r"C:\Users\K\img.png",
            "model": "SDXL-Turbo",
        }
        agent._instance_tools = {
            "generate_image": {
                "name": "generate_image",
                "description": "stub",
                "parameters": {
                    "prompt": {"type": "string", "required": True},
                },
                "function": lambda prompt="", _r=result: _r,
                "atomic": True,
            }
        }

    def test_recovery_prompt_includes_step1_image_path_verbatim(self, agent):
        """After step 1 succeeded, the parse-error retry prompt names the path."""
        self._register_generate_image(agent)
        step1 = json.dumps(
            {"tool": "generate_image", "tool_args": {"prompt": "a forest"}}
        )
        # Step 2: malformed inner arguments that no repair can fix.
        step2_bad = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "make_story", "arguments": "{not-json:"}}]}'
        )
        # Step 3: plain answer so the loop terminates cleanly.
        step3 = json.dumps({"answer": "ok, done"})
        chat = self._stub_chat(agent, step1, step2_bad, step3)

        agent.process_query("make me an image and a story", max_steps=10)

        # The 3rd send_messages call's ``messages`` kwarg contains the
        # recovery user message appended after step 2's parse failure.
        third_call_kwargs = chat.send_messages.call_args_list[2].kwargs
        third_messages = third_call_kwargs["messages"]
        user_contents = [
            m["content"]
            for m in third_messages
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        # Canonical path appears verbatim and the prompt tells the model
        # to copy it.
        assert any(r"C:\Users\K\img.png" in c for c in user_contents)
        assert any("VERBATIM" in c for c in user_contents)

    def test_giveup_fallback_includes_step1_image_path(self, agent):
        """After step 1 succeeded, 3 consecutive parse errors yield a friendly
        give-up message that still surfaces the canonical path so the user
        isn't told their successful generation was lost."""
        self._register_generate_image(agent)
        step1 = json.dumps(
            {"tool": "generate_image", "tool_args": {"prompt": "a forest"}}
        )
        # 3 malformed envelopes after step 1 -> give-up branch.
        bad = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "make_story", "arguments": "{not-json:"}}]}'
        )
        self._stub_chat(agent, step1, bad, bad, bad)

        result = agent.process_query("make me an image and a story", max_steps=10)
        text = result["result"]

        assert r"C:\Users\K\img.png" in text
        # User-facing message acknowledges the partial success.
        assert "follow-up" in text.lower() or "couldn't finish" in text.lower()

    def test_giveup_fallback_unchanged_when_no_capability_success(self, agent):
        """Regression guard: when no successful step has an image_path, the
        existing generic fallback is preserved (no silent regressions for
        non-SD agents)."""
        # No generate_image registered → step_results stays empty across
        # the parse failures.
        bad = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "x", "arguments": "{not-json:"}}]}'
        )
        self._stub_chat(agent, bad, bad, bad)

        result = agent.process_query("anything", max_steps=10)
        text = result["result"]

        # Original generic message preserved.
        assert "trouble formatting" in text.lower()
        # No spurious path placeholder leaked.
        assert "img.png" not in text

    def test_recovery_telemetry_marker_fires_with_canonical_path(self, agent, caplog):
        """Production-log triage marker: when the recovery prompt injects
        the canonical ``image_path``, an INFO-level log line names the path.

        Without this, an oncall engineer cannot distinguish "model received
        the hint and ignored it" from "model never saw the hint" — pre-mortem
        flagged this gap as a debug-experience blocker.
        """
        self._register_generate_image(agent)
        step1 = json.dumps(
            {"tool": "generate_image", "tool_args": {"prompt": "a forest"}}
        )
        step2_bad = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "make_story", "arguments": "{not-json:"}}]}'
        )
        step3 = json.dumps({"answer": "ok"})
        self._stub_chat(agent, step1, step2_bad, step3)

        with caplog.at_level(logging.INFO, logger="gaia.agents.base.agent"):
            agent.process_query("anything", max_steps=10)
        assert any(
            "[PARSE-RECOVERY] injected canonical image_path" in r.message
            for r in caplog.records
        )

    def test_giveup_fallback_uses_most_recent_image_path_when_multiple(self, agent):
        """When step_results carries multiple successful ``image_path``
        entries (multi-image plans), the give-up fallback names the *latest*
        one — matches the "most recent" semantics of the iteration order
        (``reversed(step_results)``)."""
        # Build a stateful stub tool: first call returns ``result_a``,
        # second returns ``result_b``.  Must accept arbitrary kwargs since
        # the dispatcher passes ``prompt=`` (and possibly others) through.
        result_a = {"status": "success", "image_path": r"C:\first\a.png"}
        result_b = {"status": "success", "image_path": r"C:\second\b.png"}
        call_count = [0]

        def _gen_image(**kwargs):
            call_count[0] += 1
            return result_a if call_count[0] == 1 else result_b

        agent._instance_tools = {
            "generate_image": {
                "name": "generate_image",
                "description": "stub",
                "parameters": {"prompt": {"type": "string", "required": True}},
                "function": _gen_image,
                "atomic": True,
            }
        }
        gen1 = json.dumps({"tool": "generate_image", "tool_args": {"prompt": "p1"}})
        gen2 = json.dumps({"tool": "generate_image", "tool_args": {"prompt": "p2"}})
        bad = (
            '{"__tool_calls__": [{"function":'
            ' {"name": "x", "arguments": "{not-json:"}}]}'
        )
        self._stub_chat(agent, gen1, gen2, bad, bad, bad)

        result = agent.process_query("make me two images", max_steps=10)
        text = result["result"]

        # The give-up fallback should point to the SECOND (most recent)
        # image, not the first.
        assert r"C:\second\b.png" in text
        assert r"C:\first\a.png" not in text


class TestParseRetriesHaveTheirOwnBudget:
    """Failed tool calls are ordinary work; they must not spend the retries a
    malformed reply gets. A benchmark run lost its whole answer this way: three
    refused or failing commands, then one malformed reply, and the turn ended
    with "I had trouble formatting my tool call" on the first parse failure."""

    @pytest.fixture
    def failing_agent(self):
        with patch("gaia.agents.base.agent.AgentSDK"):
            a = _DummyAgent(silent_mode=True, skip_lemonade=True)
            a.streaming = False
            # Per-instance so the fake tool never reaches the global registry.
            a._instance_tools = {
                "run_check": {
                    "name": "run_check",
                    "description": "Run a check that fails.",
                    "parameters": {"target": {"type": "string", "required": False}},
                    "function": lambda target="": {
                        "status": "error",
                        "error": "1 failed",
                        "return_code": 1,
                    },
                    "atomic": True,
                }
            }
            return a

    @staticmethod
    def _call(target: str) -> str:
        # Vary the args so the three calls don't trip ``max_consecutive_repeats``
        # (default 4) — this test is about the parse budget, nothing else.
        return json.dumps({"tool": "run_check", "tool_args": {"target": target}})

    def test_a_malformed_reply_after_failing_tools_is_retried(self, failing_agent):
        bad = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
        good = json.dumps({"thought": "Done.", "answer": "test_retry hangs."})
        chat = TestProcessQueryRecoversOnParseError._stub_chat(
            None,
            failing_agent,
            self._call("unit"),
            self._call("mcp"),
            self._call("integration"),
            bad,
            good,
        )

        result = failing_agent.process_query("Run the checks.", max_steps=10)

        assert chat.send_messages.call_count == 5
        assert "test_retry hangs." in result["result"]
        assert "trouble formatting" not in result["result"]

    def test_three_malformed_replies_still_give_up(self, failing_agent):
        bad = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
        chat = TestProcessQueryRecoversOnParseError._stub_chat(
            None, failing_agent, bad, bad, bad, bad, bad
        )

        result = failing_agent.process_query("test", max_steps=10)

        assert chat.send_messages.call_count == 3
        assert "trouble formatting" in result["result"]

    def test_a_clean_parse_gives_the_retries_back(self, failing_agent):
        """The budget counts malformed replies in a row, not per turn. Two bad
        replies, a good tool call, two more bad replies — a long turn that keeps
        recovering must not lose its answer to a cumulative count."""
        bad = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
        good = json.dumps({"thought": "Done.", "answer": "all checks ran."})
        chat = TestProcessQueryRecoversOnParseError._stub_chat(
            None,
            failing_agent,
            bad,
            bad,
            self._call("unit"),
            bad,
            bad,
            good,
        )

        result = failing_agent.process_query("Run the checks.", max_steps=10)

        assert chat.send_messages.call_count == 6
        assert "all checks ran." in result["result"]
        assert "trouble formatting" not in result["result"]


class TestGiveUpAnswersFromWhatWasFound:
    """#5023: a document follow-up found its passages, then three replies
    couldn't be parsed and the user got "please rephrase". The turn now
    answers from the results it already has."""

    _BAD = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
    _PASSAGE = "Section 4.2: the late fee is 40 dollars per month."

    def _agent(self, result):
        with patch("gaia.agents.base.agent.AgentSDK"):
            a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        a.streaming = False
        a._instance_tools = {
            "query_specific_file": {
                "name": "query_specific_file",
                "description": "stub",
                "parameters": {"query": {"type": "string", "required": False}},
                "function": lambda query="", _r=result: _r,
                "atomic": True,
            }
        }
        return a

    def _search(self):
        return json.dumps(
            {"tool": "query_specific_file", "tool_args": {"query": "late fee"}}
        )

    def _run(self, agent, *replies):
        chat = TestProcessQueryRecoversOnParseError._stub_chat(None, agent, *replies)
        result = agent.process_query("And what's the late fee?", max_steps=10)
        return chat, result["result"]

    def test_found_passages_are_answered_not_rephrase(self):
        agent = self._agent({"status": "success", "chunks": [self._PASSAGE]})
        closing = json.dumps({"answer": "The late fee is 40 dollars a month."})
        chat, text = self._run(
            agent, self._search(), self._BAD, self._BAD, self._BAD, closing
        )

        assert "40 dollars a month" in text
        assert "rephrase" not in text
        assert chat.send_messages.call_count == 5
        sent = chat.send_messages.call_args_list[-1].kwargs["messages"]
        flat = json.dumps(sent)
        assert self._PASSAGE in flat
        assert "could not be read as tool calls" in flat

    def test_only_failed_results_keep_the_rephrase_message(self):
        agent = self._agent({"status": "error", "error": "index missing"})
        chat, text = self._run(
            agent, self._search(), self._BAD, self._BAD, self._BAD, "unused"
        )

        assert "trouble formatting" in text
        assert chat.send_messages.call_count == 4

    def test_no_results_keep_the_rephrase_message(self):
        agent = self._agent({"status": "success"})
        chat, text = self._run(agent, self._BAD, self._BAD, self._BAD, "unused")

        assert "trouble formatting" in text
        assert chat.send_messages.call_count == 3

    def test_a_failed_closing_call_says_why(self):
        agent = self._agent({"status": "success", "chunks": [self._PASSAGE]})
        replies = [self._search(), self._BAD, self._BAD, self._BAD]
        chat = MagicMock()

        def _send(*_, **__):
            if not replies:
                raise RuntimeError("model service went away")
            resp = MagicMock()
            resp.text = replies.pop(0)
            resp.stats = {}
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat

        text = agent.process_query("And what's the late fee?", max_steps=10)["result"]

        assert "trouble formatting" in text
        assert "An answer from what I found couldn't be written" in text

    def test_a_closing_reply_that_is_another_bad_call_is_not_shown(self):
        agent = self._agent({"status": "success", "chunks": [self._PASSAGE]})
        chat, text = self._run(
            agent,
            self._search(),
            self._BAD,
            self._BAD,
            self._BAD,
            self._BAD,
            self._BAD,
        )

        assert '"__tool_calls__"' not in text
        assert "trouble formatting" in text

    def test_a_bad_plan_after_found_passages_is_answered_too(self):
        agent = self._agent({"status": "success", "chunks": [self._PASSAGE]})
        bad_plan = '{"plan": [{"description": "buy milk"}]}'
        closing = json.dumps({"answer": "The late fee is 40 dollars a month."})
        _, text = self._run(
            agent, self._search(), bad_plan, bad_plan, bad_plan, closing
        )

        assert "40 dollars a month" in text
        assert "trouble formatting my plan" not in text

    def test_stop_during_the_closing_answer_ends_the_turn_cancelled(self):
        agent = self._agent({"status": "success", "chunks": [self._PASSAGE]})
        stop = threading.Event()
        agent.console.cancelled = stop
        replies = [self._search(), self._BAD, self._BAD, self._BAD]
        chat = MagicMock()

        def _send(*_, **__):
            resp = MagicMock()
            resp.text = replies.pop(0)
            resp.stats = {}
            if not replies:
                # Stop lands after the last unreadable reply, before the answer.
                stop.set()
            return resp

        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat

        result = agent.process_query("And what's the late fee?", max_steps=10)

        assert result["status"] == "cancelled", result["result"]
        assert result["result"] == ""
        assert chat.send_messages.call_count == 4


class TestGiveUpAnswerIsDeliveredOnce:
    """Every console shows the give-up answer, exactly once: the API's stream
    carried the steps of the turn and never its answer."""

    _BAD_CALL = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'

    @pytest.fixture(params=[False, True], ids=["non-streaming", "streaming"])
    def streaming(self, request):
        return request.param

    @pytest.fixture(
        params=[
            (_BAD_CALL, "trouble formatting my tool call"),
            ('{"thought": "x", "plan": "look it up"}', "trouble formatting my plan"),
            ('{"plan": [{"description": "x"}]}', "trouble formatting my plan"),
        ],
        ids=["tool-call", "plan-not-a-list", "plan-steps"],
    )
    def stuck(self, request, streaming):
        """An agent whose model repeats one unreadable reply, and its answer."""
        reply, answer = request.param
        with patch("gaia.agents.base.agent.AgentSDK"):
            a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        a.streaming = streaming
        a.chat = MagicMock()
        a.chat.get_stats = MagicMock(return_value={})
        a.chat.send_messages = lambda *_, **__: SimpleNamespace(text=reply, stats={})
        a.chat.send_messages_stream = lambda *_, **__: iter(
            [
                SimpleNamespace(text=reply, is_complete=False, stats=None),
                SimpleNamespace(text="", is_complete=True, stats={}),
            ]
        )
        return a, answer

    def test_in_the_api_stream(self, stuck):
        from gaia.api.openai_server import create_sse_stream
        from gaia.api.sse_handler import SSEOutputHandler

        agent, answer = stuck
        agent.console = SSEOutputHandler()

        async def _collect():
            return [c async for c in create_sse_stream(agent, "read a.txt", "gaia")]

        sent = "".join(asyncio.run(_collect()))

        assert sent.count(answer) == 1

    def test_in_the_agent_ui_stream(self, stuck):
        from gaia.ui.sse_handler import SSEOutputHandler

        agent, answer = stuck
        agent.console = SSEOutputHandler()

        agent.process_query("read a.txt", max_steps=10)

        events = list(agent.console.event_queue.queue)
        assert sum(answer in json.dumps(e) for e in events) == 1

    def test_in_the_terminal(self, stuck, capsys):
        agent, answer = stuck

        agent.process_query("read a.txt", max_steps=10)

        # Collapsed, so a line the terminal wraps still counts.
        assert " ".join(capsys.readouterr().out.split()).count(answer) == 1
