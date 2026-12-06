# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Send feedback: the payload, its redaction, the HTTP call, the UI route and the CLI.

The intake's contract lives in ``workers/admin/src/feedback.ts``; the drift
tests read it so GAIA never sends a field or size the Worker refuses.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import feedback, feedback_identity
from gaia.llm.local_only import NetworkPolicy
from gaia.ui.database import ChatDatabase
from gaia.ui.dependencies import get_db
from gaia.ui.routers import feedback as feedback_router

WORKER_SRC = (
    Path(__file__).resolve().parents[2] / "workers" / "admin" / "src" / "feedback.ts"
).read_text(encoding="utf-8")
UI = {"x-gaia-ui": "1"}


@pytest.fixture(autouse=True)
def _identity_file(tmp_path, monkeypatch):
    """Every test keeps its feedback ID in its own folder, never the real GAIA home."""
    path = tmp_path / "feedback_id.json"
    monkeypatch.setattr(feedback_identity, "state_path", lambda: path)
    return path


def _ts_list(name: str) -> set:
    m = re.search(rf"{name} = \[([^\]]*)\]", WORKER_SRC)
    assert m, f"{name} not found in feedback.ts"
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def _ts_limit(name: str) -> int:
    m = re.search(rf"\b{name}: ([\d_ *]+),", WORKER_SRC)
    assert m, f"LIMITS.{name} not found in feedback.ts"
    return eval(
        m.group(1).replace("_", "")
    )  # noqa: S307 - a literal from our own source


class TestContractWithWorker:
    def test_kinds_and_limits_match_the_intake(self):
        assert set(feedback.KINDS) == set(
            re.findall(
                r'"(\w+)"', re.search(r"KINDS = \[([^\]]*)\]", WORKER_SRC).group(1)
            )
        )
        assert feedback.MAX_MESSAGE == _ts_limit("message")
        assert feedback.MAX_EMAIL == _ts_limit("email")
        assert feedback.MAX_META == _ts_limit("meta")
        assert feedback.MAX_TRANSCRIPT == _ts_limit("transcript")
        assert feedback.MAX_LOGS == _ts_limit("logs")
        assert feedback.MAX_SYSTEM == _ts_limit("system")
        assert feedback.MAX_BODY == _ts_limit("body")

    def test_every_field_gaia_sends_is_one_the_intake_accepts(self):
        payload = feedback.build_payload(
            "x",
            kind="bug",
            email="a@b.co",
            transcript="t",
            logs="l",
            system="s",
            meta=feedback.system_meta("desktop", locale="ar", model="m"),
            identity=feedback_identity.ensure(),
        )
        assert {"feedback_id", "feedback_key"} <= set(payload)
        assert set(payload) <= _ts_list("TOP_FIELDS")
        assert set(payload["meta"]) <= _ts_list("META_FIELDS")


class TestFeedbackUrl:
    def test_defaults_to_amd_gaia(self, monkeypatch):
        monkeypatch.delenv("GAIA_FEEDBACK_URL", raising=False)
        assert feedback.feedback_url() == "https://amd-gaia.ai/api/feedback"

    @pytest.mark.parametrize(
        "url",
        ["http://localhost:8787/api/feedback", "https://staging.example/api/feedback"],
    )
    def test_accepts_https_or_local_http(self, monkeypatch, url):
        monkeypatch.setenv("GAIA_FEEDBACK_URL", url)
        assert feedback.feedback_url() == url

    @pytest.mark.parametrize("url", ["http://example.com/api/feedback", "ftp://x/y"])
    def test_refuses_plain_http_off_this_pc(self, monkeypatch, url):
        monkeypatch.setenv("GAIA_FEEDBACK_URL", url)
        with pytest.raises(feedback.FeedbackError, match="not an https URL"):
            feedback.feedback_url()


class TestBuildPayload:
    def test_redacts_secrets_and_the_home_folder(self):
        home = str(Path.home())
        payload = feedback.build_payload(
            f"key sk-abcdefghijklmnopqrstuvwxyz123456 in {home}{Path('/x.txt')}"
        )
        assert "sk-abc" not in payload["message"]
        assert home not in payload["message"]
        assert "[redacted]" in payload["message"]

    def test_leaves_out_empty_optional_fields(self):
        payload = feedback.build_payload(
            "  hi  ", meta={"app_version": "1", "model": None}
        )
        assert payload == {"message": "hi", "meta": {"app_version": "1"}}

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"message": "  "}, "Write what happened"),
            ({"message": "x" * (feedback.MAX_MESSAGE + 1)}, "shorten it"),
            ({"message": "x", "kind": "rant"}, "kind must be one of"),
            ({"message": "x", "email": "not an email"}, "look like an email"),
            ({"message": "x", "email": "a@b"}, "look like an email"),
        ],
    )
    def test_refuses_what_the_intake_would(self, kwargs, match):
        with pytest.raises(feedback.FeedbackError, match=match) as e:
            feedback.build_payload(**kwargs)
        assert e.value.status == 400


class TestKnownSecrets:
    def test_a_saved_key_no_pattern_matches_is_removed_from_every_field(
        self, monkeypatch
    ):
        monkeypatch.setattr(feedback, "_known_secrets", lambda: ("plainsecret42",))
        payload = feedback.build_payload(
            "my key plainsecret42 failed",
            transcript=feedback.format_transcript(
                [{"role": "user", "content": "use plainsecret42"}]
            ),
            meta=feedback.system_meta("cli", model="m-plainsecret42"),
        )
        assert "plainsecret42" not in feedback.encode(payload).decode("utf-8")


class TestCleanText:
    def test_control_characters_go_here_so_the_preview_matches_what_is_stored(self):
        payload = feedback.build_payload(
            "red \x1b[31mtext\x00",
            transcript="a\x07b\n\tc",
            logs=" l\x1b ",
            system="s\x9f",
        )
        assert payload["message"] == "red [31mtext"
        assert payload["transcript"] == "ab\n\tc"
        assert payload["logs"] == "l"
        assert payload["system"] == "s"


class TestBodySize:
    def test_sends_utf8_not_escapes(self):
        assert feedback.encode({"message": "مرحبا"}) == '{"message": "مرحبا"}'.encode(
            "utf-8"
        )

    def test_a_long_chat_in_any_script_is_trimmed_to_fit_keeping_the_newest(self):
        transcript = "قديم " + "ع" * (feedback.MAX_TRANSCRIPT - 10) + " الأحدث"
        logs = "ل" * feedback.MAX_LOGS
        payload = feedback.build_payload("x", transcript=transcript, logs=logs)
        assert len(feedback.encode(payload)) <= feedback.MAX_BODY
        assert payload["transcript"].endswith(" الأحدث")
        assert payload["logs"] == logs

    def test_ascii_at_the_limits_needs_no_trimming(self):
        payload = feedback.build_payload(
            "x", transcript="a" * feedback.MAX_TRANSCRIPT, logs="b" * feedback.MAX_LOGS
        )
        assert len(payload["transcript"]) == feedback.MAX_TRANSCRIPT


class TestRecentLogs:
    def test_starts_with_the_error_then_each_log_redacted(self, monkeypatch, tmp_path):
        from gaia import log_sources
        from gaia.log_sources import LogFile

        home = str(Path.home())
        log = tmp_path / "gaia.log"
        log.write_text(
            f"INFO start\nERROR failed reading {home}{Path('/doc.pdf')} with token=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            log_sources,
            "find_file",
            lambda source, name: (
                LogFile(name="gaia.log", path=log) if source == "gaia" else None
            ),
        )
        text = feedback.recent_logs("Model ran out of context")
        assert text.startswith("Error shown:\nModel ran out of context")
        assert "--- gaia log (gaia.log), last 2 lines" in text
        assert "--- agent log: nothing written yet" in text
        assert home not in text
        assert "ghp_abc" not in text


class TestSystemDetails:
    @pytest.fixture
    def config(self, tmp_path, monkeypatch):
        from gaia.config import GaiaConfig

        path = tmp_path / "config.json"
        monkeypatch.setattr(
            GaiaConfig, "config_path", staticmethod(lambda p=None: path)
        )
        return path

    def test_lists_specs_and_settings_without_secrets_or_the_host_name(self, config):
        import platform

        home = str(Path.home())
        config.write_text(
            '{"default_model": "Gemma-4-E4B-it-GGUF", "fireworks_api_key": "fw_secretvalue123456",'
            f' "documents_dir": {__import__("json").dumps(home + "/Documents")}}}',
            encoding="utf-8",
        )
        text = feedback.system_details(
            {
                "gpu_name": "AMD Radeon 8060S",
                "gpu_vram_gb": 48.0,
                "npu_detected": True,
                "lemonade_running": True,
            }
        )
        assert text.startswith("PC\n- OS: ")
        for line in (
            "- Processor: ",
            "- Memory: ",
            "- GPU: AMD Radeon 8060S, 48 GB",
            "- NPU: yes",
            "- Model server: answering",
        ):
            assert line in text
        assert '"default_model": "Gemma-4-E4B-it-GGUF"' in text
        assert "fw_secretvalue123456" not in text
        assert home not in text
        node = platform.node()
        assert not node or node.lower() not in text.lower()
        assert len(text) <= feedback.MAX_SYSTEM

    def test_addresses_accounts_and_paths_in_settings_show_only_as_set(self, config):
        config.write_text(
            '{"lemonade_base_url": "http://kalins-desktop.lan:13305", "default_model": "Gemma",'
            ' "custom_models": [{"name": "m", "checkpoint": "D:/models/secret-project.gguf",'
            ' "source_url": "https://huggingface.co/me/private"}], "account_email": "me@example.com",'
            ' "flag": true}',
            encoding="utf-8",
        )
        text = feedback.system_details()
        for leaked in (
            "kalins-desktop",
            "secret-project",
            "huggingface.co/me",
            "me@example.com",
        ):
            assert leaked not in text
        assert '"lemonade_base_url": "(set)"' in text
        assert '"checkpoint": "(set)"' in text
        assert '"default_model": "Gemma"' in text and '"flag": true' in text

    def test_says_when_devices_were_not_read_and_when_there_is_no_config(self, config):
        text = feedback.system_details()
        assert "- GPU and NPU: not read" in text
        assert "No config.json yet" in text

    def test_a_broken_config_is_reported_not_hidden(self, config):
        config.write_text("{not json", encoding="utf-8")
        assert "config.json could not be read:" in feedback.system_details()


class TestTranscript:
    def test_names_roles_tools_and_errors(self):
        text = feedback.format_transcript(
            [
                {
                    "role": "user",
                    "content": "summarize",
                    "created_at": "2026-12-01T10:00:00",
                },
                {
                    "role": "assistant",
                    "content": "Done",
                    "agent_steps": [
                        {"type": "tool", "tool": "read_file"},
                        {"type": "tool", "tool": "read_file"},
                        {"type": "error", "label": "Model ran out of context"},
                    ],
                },
            ],
            title="My chat",
        )
        assert text.startswith("Chat: My chat")
        assert "--- user (2026-12-01 10:00:00)\nsummarize" in text
        assert "(tools used: read_file)" in text
        assert "(error: Model ran out of context)" in text

    def test_redacts_and_keeps_the_newest_part_of_a_long_chat(self):
        msgs = [
            {"role": "user", "content": f"old {i} " + "x" * 1000} for i in range(300)
        ]
        msgs.append(
            {
                "role": "user",
                "content": "token=ghp_abcdefghijklmnopqrstuvwxyz0123456789 newest",
            }
        )
        text = feedback.format_transcript(msgs)
        assert len(text) <= feedback.MAX_TRANSCRIPT
        assert text.startswith("[earlier part of the chat left out")
        assert text.endswith("newest")
        assert "ghp_abc" not in text
        assert "old 0 " not in text


class TestSend:
    @pytest.fixture(autouse=True)
    def _online(self, monkeypatch):
        monkeypatch.delenv("GAIA_FEEDBACK_URL", raising=False)
        monkeypatch.setattr(
            "gaia.llm.local_only.effective_policy", lambda: NetworkPolicy.CLOUD_ALLOWED
        )

    def _reply(self, monkeypatch, status, body=None, raise_=None):
        resp = MagicMock(status_code=status, reason="X")
        resp.json.side_effect = (
            (lambda: body) if body is not None else ValueError("no json")
        )
        post = MagicMock(side_effect=raise_, return_value=resp)
        monkeypatch.setattr(requests, "post", post)
        return post

    def test_posts_json_to_the_intake_and_returns_the_id(self, monkeypatch):
        post = self._reply(monkeypatch, 201, {"id": 12, "duplicate": False})
        result = feedback.send({"message": "hi"})
        assert result == feedback.FeedbackResult(id=12, duplicate=False)
        args, kwargs = post.call_args
        assert args == ("https://amd-gaia.ai/api/feedback",)
        assert kwargs["data"] == '{"message": "hi"}'.encode()
        assert kwargs["headers"]["content-type"] == "application/json; charset=utf-8"
        assert kwargs["timeout"] == feedback.TIMEOUT_S
        assert kwargs["headers"]["user-agent"].startswith("gaia/")

    def test_a_repeat_returns_the_first_id(self, monkeypatch):
        self._reply(monkeypatch, 200, {"id": 3, "duplicate": True})
        assert feedback.send({"message": "hi"}).duplicate is True

    @pytest.mark.parametrize(
        "status, body, want_status, match",
        [
            (429, {"error": "Too much feedback"}, 429, "Not sent: Too much feedback"),
            (
                400,
                {"error": "message is required"},
                400,
                "refused the feedback: message is required",
            ),
            (
                503,
                {"error": "Feedback is paused for today"},
                503,
                "Not sent: Feedback is paused",
            ),
            (502, None, 502, "HTTP 502"),
            (200, {"unexpected": True}, 502, "couldn't take the feedback"),
        ],
    )
    def test_says_why_the_intake_refused(
        self, monkeypatch, status, body, want_status, match
    ):
        self._reply(monkeypatch, status, body)
        with pytest.raises(feedback.FeedbackError, match=match) as e:
            feedback.send({"message": "hi"})
        assert e.value.status == want_status

    def test_errors_name_the_intake_actually_used(self, monkeypatch):
        monkeypatch.setenv("GAIA_FEEDBACK_URL", "http://localhost:8787/api/feedback")
        self._reply(monkeypatch, 400, {"error": "message is required"})
        with pytest.raises(feedback.FeedbackError, match="^localhost:8787 refused"):
            feedback.send({"message": "hi"})

    def test_an_unreachable_intake_is_a_502_saying_nothing_was_sent(self, monkeypatch):
        self._reply(monkeypatch, 0, raise_=requests.ConnectionError("refused"))
        with pytest.raises(feedback.FeedbackError, match="nothing was sent") as e:
            feedback.send({"message": "hi"})
        assert e.value.status == 502

    def test_offline_sends_nothing(self, monkeypatch):
        post = self._reply(monkeypatch, 201, {"id": 1})
        monkeypatch.setattr(
            "gaia.llm.local_only.effective_policy", lambda: NetworkPolicy.OFFLINE
        )
        with pytest.raises(feedback.FeedbackError, match="Offline") as e:
            feedback.send({"message": "hi"})
        assert e.value.status == 409
        post.assert_not_called()


class TestRoute:
    @pytest.fixture
    def db(self, tmp_path):
        d = ChatDatabase(str(tmp_path / "chat.db"))
        yield d
        d.close()

    @pytest.fixture
    def client(self, db, monkeypatch, tmp_path):
        from gaia.ui import feedback_prompt

        monkeypatch.delenv("GAIA_FEEDBACK_URL", raising=False)
        monkeypatch.setattr(
            feedback_prompt, "state_path", lambda: tmp_path / "prompt.json"
        )
        app = FastAPI()
        app.include_router(feedback_router.router)
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as c:
            yield c

    @pytest.fixture
    def sent(self, monkeypatch):
        calls = []

        def fake_send(payload):
            calls.append(payload)
            return feedback.FeedbackResult(id=99, duplicate=False)

        monkeypatch.setattr(feedback, "send", fake_send)
        return calls

    def _chat(self, db):
        s = db.create_session(title="Broken PDF", model="Gemma-4-E4B-it-GGUF")
        db.add_message(s["id"], "user", "summarize report.pdf")
        db.add_message(s["id"], "assistant", "It stopped")
        return s["id"]

    def test_needs_the_ui_header(self, client, sent):
        # conftest gives every TestClient the header, as real clients send it.
        client.headers.pop("x-gaia-ui", None)
        assert client.post("/api/feedback", json={"message": "hi"}).status_code == 403
        assert (
            client.post("/api/feedback/preview", json={"message": ""}).status_code
            == 403
        )
        assert sent == []

    def test_sends_message_and_system_details_but_no_chat_unless_asked(
        self, client, db, sent
    ):
        sid = self._chat(db)
        r = client.post(
            "/api/feedback",
            json={
                "message": "It froze",
                "kind": "bug",
                "session_id": sid,
                "surface": "desktop",
                "locale": "ar",
            },
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"id": 99, "duplicate": False}
        (payload,) = sent
        assert "transcript" not in payload
        assert payload["kind"] == "bug"
        assert payload["meta"]["model"] == "Gemma-4-E4B-it-GGUF"
        assert payload["meta"]["surface"] == "desktop"
        assert payload["meta"]["locale"] == "ar"
        assert payload["meta"]["app_version"]

    def test_includes_the_chat_when_asked(self, client, db, sent):
        sid = self._chat(db)
        r = client.post(
            "/api/feedback",
            json={"message": "see chat", "session_id": sid, "include_transcript": True},
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert "--- user" in sent[0]["transcript"]
        assert "summarize report.pdf" in sent[0]["transcript"]
        assert sent[0]["transcript"].startswith("Chat: Broken PDF")

    def test_includes_the_error_and_logs_when_asked(self, client, sent, monkeypatch):
        monkeypatch.setattr(
            feedback,
            "recent_logs",
            lambda error: f"Error shown:\n{error}\n--- gaia log",
        )
        r = client.post(
            "/api/feedback",
            json={
                "message": "broke",
                "include_logs": True,
                "error": "Model ran out of context",
            },
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert sent[0]["logs"].startswith("Error shown:\nModel ran out of context")
        r = client.post("/api/feedback", json={"message": "no logs"}, headers=UI)
        assert "logs" not in sent[1]

    def test_includes_pc_specs_and_settings_when_asked(self, client, sent, monkeypatch):
        from gaia.ui.routers import onboarding

        async def probe():
            return {
                "gpu_name": "Test GPU",
                "gpu_vram_gb": 8.0,
                "npu_detected": False,
                "lemonade_running": True,
            }

        monkeypatch.setattr(onboarding, "_probe_lemonade_devices", probe)
        r = client.post(
            "/api/feedback",
            json={"message": "slow", "include_system": True},
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert "- GPU: Test GPU, 8 GB" in sent[0]["system"]
        assert "- NPU: no" in sent[0]["system"]
        r = client.post(
            "/api/feedback/preview",
            json={"message": "", "include_system": True},
            headers=UI,
        )
        assert "- Processor: " in r.json()["payload"]["system"]
        r = client.post("/api/feedback", json={"message": "plain"}, headers=UI)
        assert "system" not in sent[1]

    def test_preview_shows_what_would_be_sent_and_sends_nothing(self, client, db, sent):
        sid = self._chat(db)
        r = client.post(
            "/api/feedback/preview",
            json={"message": "", "session_id": sid, "include_transcript": True},
            headers=UI,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["destination"] == "https://amd-gaia.ai/api/feedback"
        assert body["payload"]["meta"]["model"] == "Gemma-4-E4B-it-GGUF"
        assert "It stopped" in body["payload"]["transcript"]
        # No message yet, so there is nothing to send and no token for it.
        assert "message" not in body["payload"] and body["token"] is None
        assert sent == []

    def test_preview_is_the_whole_submission_and_send_transmits_that_snapshot(
        self, client, db, sent, monkeypatch
    ):
        sid = self._chat(db)
        lines = iter(["first read", "SECOND READ"])
        monkeypatch.setattr(feedback, "recent_logs", lambda error: next(lines))
        ask = {
            "message": "key sk-abcdefghijklmnopqrstuvwxyz123456 broke",
            "kind": "bug",
            "email": "me@example.com",
            "session_id": sid,
            "include_transcript": True,
            "include_logs": True,
        }
        shown = client.post("/api/feedback/preview", json=ask, headers=UI).json()
        assert shown["payload"]["message"] == "key [redacted] broke"
        assert shown["payload"]["kind"] == "bug"
        assert shown["payload"]["email"] == "me@example.com"
        assert shown["payload"]["logs"] == "first read"
        r = client.post(
            "/api/feedback", json={**ask, "preview_token": shown["token"]}, headers=UI
        )
        assert r.status_code == 200, r.text
        # Exactly what was shown, not a second reading of the logs.
        assert sent == [shown["payload"]]

    def test_a_snapshot_sends_once_and_an_unknown_one_is_refused(self, client, sent):
        shown = client.post(
            "/api/feedback/preview", json={"message": "x"}, headers=UI
        ).json()
        ok = client.post(
            "/api/feedback",
            json={"message": "x", "preview_token": shown["token"]},
            headers=UI,
        )
        assert ok.status_code == 200
        again = client.post(
            "/api/feedback",
            json={"message": "x", "preview_token": shown["token"]},
            headers=UI,
        )
        assert again.status_code == 410
        assert "no longer current" in again.json()["detail"]
        assert len(sent) == 1

    def test_an_old_snapshot_expires(self, client, sent, monkeypatch):
        shown = client.post(
            "/api/feedback/preview", json={"message": "x"}, headers=UI
        ).json()
        real = feedback_router.time.monotonic
        monkeypatch.setattr(
            feedback_router.time,
            "monotonic",
            lambda: real() + feedback_router._PREVIEW_TTL_S + 1,
        )
        r = client.post(
            "/api/feedback",
            json={"message": "x", "preview_token": shown["token"]},
            headers=UI,
        )
        assert r.status_code == 410
        assert sent == []

    def test_a_chat_needs_a_session_that_exists(self, client, sent):
        r = client.post(
            "/api/feedback",
            json={"message": "x", "include_transcript": True},
            headers=UI,
        )
        assert r.status_code == 400
        r = client.post(
            "/api/feedback",
            json={"message": "x", "session_id": "nope", "include_transcript": True},
            headers=UI,
        )
        assert r.status_code == 404
        assert sent == []

    def test_a_deleted_chat_does_not_block_feedback_that_leaves_it_out(
        self, client, sent
    ):
        r = client.post(
            "/api/feedback", json={"message": "x", "session_id": "gone"}, headers=UI
        )
        assert r.status_code == 200, r.text
        assert sent[0]["meta"].get("model") is None

    def test_passes_on_why_it_was_not_sent(self, client, monkeypatch):
        def refuse(payload):
            raise feedback.FeedbackError("Not sent: Too much feedback", status=429)

        monkeypatch.setattr(feedback, "send", refuse)
        r = client.post("/api/feedback", json={"message": "x"}, headers=UI)
        assert r.status_code == 429
        assert r.json()["detail"] == "Not sent: Too much feedback"

    def test_an_empty_message_is_a_400(self, client, sent):
        r = client.post("/api/feedback", json={"message": "  "}, headers=UI)
        assert r.status_code == 400
        assert "Write what happened" in r.json()["detail"]


class TestCli:
    def _args(self, **kw):
        base = {
            "message": "Love it",
            "kind": "comment",
            "email": None,
            "dry_run": False,
            "system": False,
            "yes": True,
            "show_id": False,
            "reset_id": False,
            "forget_id": False,
            "delete_my_reports": False,
        }
        base.update(kw)
        return argparse.Namespace(**base)

    def test_is_registered(self):
        from gaia import feedback_cli
        from gaia.cli import main  # noqa: F401 - the parser is built inside main

        parser = argparse.ArgumentParser()
        feedback_cli.add_subparser(parser.add_subparsers(dest="action"))
        args = parser.parse_args(["feedback", "--kind", "bug", "It broke"])
        assert (args.action, args.kind, args.message) == ("feedback", "bug", "It broke")

    def test_help_says_where_to_email_for_help(self, capsys):
        from gaia import feedback_cli

        parser = argparse.ArgumentParser()
        feedback_cli.add_subparser(parser.add_subparsers(dest="action"))
        with pytest.raises(SystemExit):
            parser.parse_args(["feedback", "--help"])
        assert "Email gaia@amd.com" in capsys.readouterr().out

    def test_sends_and_prints_the_reference(self, monkeypatch, capsys, tmp_path):
        from gaia import feedback_cli
        from gaia.ui import feedback_prompt

        state = tmp_path / "prompt.json"
        monkeypatch.setattr(feedback_prompt, "state_path", lambda: state)

        calls = []
        monkeypatch.setattr(
            feedback,
            "send",
            lambda p: calls.append(p) or feedback.FeedbackResult(5, False),
        )
        feedback_cli.handle(self._args())
        assert "#5" in capsys.readouterr().out
        assert calls[0]["kind"] == "comment"
        assert calls[0]["meta"]["surface"] == "cli"
        assert "transcript" not in calls[0]
        # Sending from the terminal counts: the Agent UI won't ask on this version.
        assert feedback_prompt.mark_asked(path=state) is False

    def test_system_flag_adds_specs_and_settings(self, monkeypatch, capsys):
        from gaia import feedback_cli

        monkeypatch.setattr(feedback, "send", MagicMock())
        feedback_cli.handle(self._args(dry_run=True, system=True))
        out = capsys.readouterr().out
        assert '"system": "PC\\n- OS: ' in out
        assert "- Processor: " in out

    def test_shows_what_it_sends_and_asks_first(self, monkeypatch, capsys):
        from gaia import feedback_cli

        send = MagicMock(return_value=feedback.FeedbackResult(8, False))
        monkeypatch.setattr(feedback, "send", send)
        monkeypatch.setattr(feedback_cli.sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(feedback_cli.sys.stdout, "isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda prompt: "n")
        feedback_cli.handle(self._args(yes=False))
        out = capsys.readouterr().out
        assert '"message": "Love it"' in out and "Not sent." in out
        send.assert_not_called()
        monkeypatch.setattr("builtins.input", lambda prompt: "y")
        monkeypatch.setattr("gaia.ui.feedback_prompt.mark_asked", lambda: True)
        feedback_cli.handle(self._args(yes=False))
        send.assert_called_once()

    def test_refuses_to_send_unasked_when_nobody_can_answer(self, monkeypatch, capsys):
        from gaia import feedback_cli

        send = MagicMock()
        monkeypatch.setattr(feedback, "send", send)
        monkeypatch.setattr(feedback_cli.sys.stdin, "isatty", lambda: False)
        with pytest.raises(SystemExit) as e:
            feedback_cli.handle(self._args(yes=False))
        assert e.value.code == 2
        assert "--yes" in capsys.readouterr().err
        send.assert_not_called()

    def test_dry_run_sends_nothing(self, monkeypatch, capsys):
        from gaia import feedback_cli

        monkeypatch.setattr(feedback, "send", MagicMock())
        feedback_cli.handle(self._args(dry_run=True))
        out = capsys.readouterr().out
        assert "Would send to https://amd-gaia.ai/api/feedback" in out
        assert '"message": "Love it"' in out
        feedback.send.assert_not_called()

    def test_failure_exits_1_with_the_reason(self, monkeypatch, capsys):
        from gaia import feedback_cli

        def refuse(p):
            raise feedback.FeedbackError("Couldn't reach amd-gaia.ai", status=502)

        monkeypatch.setattr(feedback, "send", refuse)
        with pytest.raises(SystemExit) as e:
            feedback_cli.handle(self._args())
        assert e.value.code == 1
        assert "Couldn't reach amd-gaia.ai" in capsys.readouterr().err


class TestPrompt:
    """The once-per-version ask: its clock, its thresholds, and that it asks only once."""

    @pytest.fixture
    def db(self, tmp_path):
        d = ChatDatabase(str(tmp_path / "chat.db"))
        yield d
        d.close()

    @pytest.fixture
    def state(self, tmp_path):
        return tmp_path / "feedback_prompt.json"

    def _use(self, db, days, per_day, start):
        from datetime import timedelta

        s = db.create_session(title="t")
        for d in range(days):
            for i in range(per_day):
                db.add_message(s["id"], "user", f"m{d}-{i}")
                db._conn.execute(
                    "UPDATE messages SET created_at = ? WHERE id = (SELECT MAX(id) FROM messages)",
                    ((start + timedelta(days=d, minutes=i)).isoformat(),),
                )
        db._conn.commit()

    def test_a_new_version_starts_its_clock_and_is_not_due(self, db, state):
        from datetime import datetime, timezone

        from gaia.ui import feedback_prompt as fp

        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        s = fp.status(db, path=state, version="1.0", now=now)
        assert s["due"] is False and s["asked"] is False
        assert s["since"] == now.isoformat()
        assert state.exists()

    def test_due_after_enough_use_of_this_version_then_asks_only_once(self, db, state):
        from datetime import datetime, timedelta, timezone

        from gaia.ui import feedback_prompt as fp

        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        fp.status(db, path=state, version="1.0", now=start)
        self._use(
            db,
            days=fp.MIN_DAYS,
            per_day=fp.MIN_MESSAGES // fp.MIN_DAYS,
            start=start + timedelta(hours=1),
        )
        assert fp.status(db, path=state, version="1.0")["due"] is True
        fp.mark_asked(path=state, version="1.0")
        again = fp.status(db, path=state, version="1.0")
        assert again["due"] is False and again["asked"] is True

    def test_lots_of_use_on_too_few_days_is_not_enough(self, db, state):
        from datetime import datetime, timedelta, timezone

        from gaia.ui import feedback_prompt as fp

        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        fp.status(db, path=state, version="1.0", now=start)
        self._use(
            db,
            days=fp.MIN_DAYS - 1,
            per_day=fp.MIN_MESSAGES,
            start=start + timedelta(hours=1),
        )
        assert fp.status(db, path=state, version="1.0")["due"] is False

    def test_use_before_an_update_does_not_count_and_the_update_can_ask_again(
        self, db, state
    ):
        from datetime import datetime, timedelta, timezone

        from gaia.ui import feedback_prompt as fp

        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        fp.status(db, path=state, version="1.0", now=start)
        self._use(db, days=5, per_day=10, start=start + timedelta(hours=1))
        fp.mark_asked(path=state, version="1.0")
        update = datetime(2026, 12, 1, tzinfo=timezone.utc)
        after = fp.status(db, path=state, version="1.1", now=update)
        assert after["due"] is False and after["asked"] is False
        assert after["messages"] == 0
        self._use(db, days=fp.MIN_DAYS, per_day=10, start=update + timedelta(hours=1))
        assert fp.status(db, path=state, version="1.1")["due"] is True

    def test_a_broken_state_file_is_an_error_naming_it(self, db, state):
        from gaia.ui import feedback_prompt as fp

        state.write_text("{not json", encoding="utf-8")
        with pytest.raises(
            fp.FeedbackPromptError, match="feedback_prompt.json is not valid JSON"
        ):
            fp.status(db, path=state, version="1.0")

    @pytest.fixture
    def client(self, db, state, monkeypatch):
        from gaia.ui import feedback_prompt as fp

        monkeypatch.setattr(fp, "state_path", lambda: state)
        app = FastAPI()
        app.include_router(feedback_router.router)
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as c:
            yield c

    def test_routes_report_and_settle_the_ask(self, client):
        r = client.get("/api/feedback/prompt", headers=UI)
        assert r.status_code == 200, r.text
        assert r.json()["due"] is False and r.json()["asked"] is False
        r = client.post("/api/feedback/prompt", headers=UI)
        assert r.json()["asked"] is True
        # A second window that also saw "due" is told no, so it never asks twice.
        assert client.post("/api/feedback/prompt", headers=UI).status_code == 409

    def test_sending_feedback_settles_this_versions_ask(self, client, monkeypatch):
        monkeypatch.setattr(
            feedback, "send", lambda p: feedback.FeedbackResult(1, False)
        )
        assert (
            client.post("/api/feedback", json={"message": "hi"}, headers=UI).status_code
            == 200
        )
        assert client.get("/api/feedback/prompt", headers=UI).json()["asked"] is True

    def test_a_broken_state_file_is_a_500_saying_what_to_do(self, client, state):
        state.write_text("[]", encoding="utf-8")
        r = client.get("/api/feedback/prompt", headers=UI)
        assert r.status_code == 500
        assert "Delete it" in r.json()["detail"]
