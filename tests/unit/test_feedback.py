# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Send feedback: the payload, its redaction, the HTTP call, the UI route and the CLI.

The intake's contract lives in ``workers/admin/src/feedback.ts``; the drift
tests read it so GAIA never sends a field or size the Worker refuses.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import feedback, feedback_files
from gaia.llm.local_only import NetworkPolicy
from gaia.ui import session_environment
from gaia.ui.database import ChatDatabase
from gaia.ui.dependencies import get_db
from gaia.ui.routers import feedback as feedback_router
from gaia.ui.security import require_local_pc

WORKER_SRC = (
    Path(__file__).resolve().parents[2] / "workers" / "admin" / "src" / "feedback.ts"
).read_text(encoding="utf-8")
FILES_SRC = (
    Path(__file__).resolve().parents[2]
    / "workers"
    / "admin"
    / "src"
    / "feedbackfiles.ts"
).read_text(encoding="utf-8")
UI = {"x-gaia-ui": "1"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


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

    def test_file_limits_match_the_intake(self):
        limits = {
            k: int(v.replace("_", ""))
            for k, v in re.findall(
                r"(\w+): ([\d_]+)",
                re.search(r"FILE_LIMITS = \{(.*?)\}", FILES_SRC, re.S).group(1),
            )
        }
        assert limits == {
            "count": feedback_files.MAX_FILES,
            "each": feedback_files.MAX_FILE_BYTES,
            "total": feedback_files.MAX_FILES_BYTES,
            "name": feedback_files.MAX_NAME,
        }

    def test_the_largest_text_and_files_fit_one_request(self):
        files = 4 * ((feedback_files.MAX_FILES_BYTES + 2) // 3) + 4 * 1000
        assert feedback.MAX_TEXT_BODY + files <= feedback.MAX_BODY

    def test_every_field_gaia_sends_is_one_the_intake_accepts(self):
        payload = feedback.build_payload(
            "x",
            kind="bug",
            email="a@b.co",
            transcript="t",
            logs="l",
            system="s",
            meta=feedback.system_meta("desktop", model="m"),
        )
        payload["files"] = feedback_files.check([("a.png", _b64(PNG))])
        assert set(payload) == _ts_list("TOP_FIELDS")
        assert set(payload["files"][0]) == {"name", "data"}
        assert set(feedback.META_FIELDS) == _ts_list("META_FIELDS")
        assert set(payload["meta"]) <= set(feedback.META_FIELDS)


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


class TestDetails:
    def test_only_the_five_details_and_nothing_that_names_the_pc_or_person(self):
        import getpass
        import platform

        meta = feedback.system_meta("desktop", model="Gemma-4-E4B-it-GGUF")
        assert set(meta) == set(feedback.META_FIELDS)
        assert meta["model"] == "Gemma-4-E4B-it-GGUF"
        text = " ".join(filter(None, meta.values())).lower()
        for name in (platform.node(), getpass.getuser()):
            assert len(name) < 4 or name.lower() not in text

    def test_a_model_the_user_added_is_not_named(self):
        meta = feedback.system_meta("cli", model="user.acme-merger-finetune")
        assert meta["model"] == "custom model"

    @pytest.mark.parametrize(
        "model, shown",
        [
            ("amd.some-model", "amd.some-model"),
            ("fireworks.accounts/fireworks/models/x", "fireworks.x"),
            ("fireworks.accounts/acme-corp/models/x", "custom model"),
            ("amd.some-org/some-model", "amd.some-model"),
            ("fireworks.", "custom model"),
            ("acme-gateway.gpt-9", "custom model"),
            ("mymodel", "custom model"),
        ],
    )
    def test_only_built_in_providers_models_are_named(self, monkeypatch, model, shown):
        # A provider the user added is a listed one to the rest of GAIA.
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.cloud_model_provider", lambda m: "acme-gateway"
        )
        assert feedback.system_meta("cli", model=model)["model"] == shown


class TestKnownSecrets:
    def test_says_when_the_saved_key_could_not_be_read(self, monkeypatch):
        now = {"value": (["k"], None)}
        monkeypatch.setattr(
            "gaia.llm.lemonade_logs.known_secrets", lambda: now["value"]
        )
        assert feedback.masking_gap() is False
        now["value"] = ([], "could not read the key store")
        assert feedback.masking_gap() is True

    def test_a_saved_key_no_pattern_matches_is_removed_from_every_field(
        self, monkeypatch
    ):
        monkeypatch.setattr(feedback, "_known_secrets", lambda: ("plainsecret42",))
        payload = feedback.build_payload(
            "my key plainsecret42 failed",
            transcript=feedback.format_transcript(
                [{"role": "user", "content": "use plainsecret42"}]
            ),
            meta=feedback.system_meta("cli", model="plainsecret42"),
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

    def test_pasted_text_matches_the_inbox_at_both_edges(self):
        text = "\ufeff \u2003\ufeffA\ufeffB\ufeff\n\ufeff"
        payload = feedback.build_payload(
            text,
            transcript=text,
            logs=text,
            system=text,
            email="\ufeffuser@example.org",
        )
        for field in ("message", "transcript", "logs", "system"):
            assert payload[field] == "A\ufeffB"
        assert payload["email"] == "user@example.org"

    def test_a_file_marker_alone_is_not_a_message(self):
        with pytest.raises(feedback.FeedbackError, match="Write what happened"):
            feedback.build_payload(" \ufeff\n")

    def test_clipping_at_a_space_still_matches_the_inbox(self, monkeypatch):
        for limit in ("MAX_TRANSCRIPT", "MAX_LOGS", "MAX_SYSTEM"):
            monkeypatch.setattr(feedback, limit, 5)
        payload = feedback.build_payload(
            "Report", transcript="old last", logs="first\nlast", system="info rest"
        )
        assert payload["transcript"] == "last"
        assert payload["logs"] == "last"
        assert payload["system"] == "info"
        assert feedback._clip("name next", 5) == "name"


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
    def test_long_logs_keep_the_reported_error_and_the_newest_lines(
        self, monkeypatch, tmp_path
    ):
        from gaia import log_sources
        from gaia.log_sources import LogFile

        log = tmp_path / "gaia.log"
        log.write_text("older line\n" * 50 + "newest line\n", encoding="utf-8")
        monkeypatch.setattr(feedback, "LOG_SOURCES", ("gaia",))
        monkeypatch.setattr(feedback, "MAX_LOGS", 172)
        monkeypatch.setattr(
            log_sources,
            "find_file",
            lambda source, name: LogFile(name=log.name, path=log),
        )
        text = feedback.recent_logs("Failed for a@example.com")
        assert text.startswith("Error shown:\nFailed for [email]\n\n")
        assert "earlier log lines left out" in text
        assert text.endswith("newest line")
        assert len(text) <= feedback.MAX_LOGS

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
            f' "documents_dir": {json.dumps(home + "/Documents")}}}',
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
        assert '"flag": true' in text

    def test_added_models_and_server_addresses_never_show_by_name(self, config):
        config.write_text(
            json.dumps(
                {
                    "default_model": "user.acme-merger-GGUF",
                    "last_model": "acme-merger-7b-FLM",
                    "vision_model": "Gemma-4-E4B-it-GGUF",
                    "skipped_models": ["user.acme-merger-GGUF"],
                    "context_sizes": {
                        "user.acme-merger-GGUF": 8192,
                        "user.acme-other-GGUF": 4096,
                        "Gemma-4-E4B-it-GGUF": 65536,
                    },
                    "run_profiles": {"local": {"chat": "user.acme-merger-GGUF"}},
                    "custom_models": [
                        {"id": "user.acme-merger-GGUF", "display_name": "Acme merger"}
                    ],
                    "users_server_providers": {
                        "http://acme-server.lan:13305": ["fireworks"]
                    },
                }
            ),
            encoding="utf-8",
        )
        text = feedback.system_details()
        assert "acme" not in text.lower()
        assert '"default_model": "custom model"' in text
        assert '"vision_model": "Gemma-4-E4B-it-GGUF"' in text
        assert '"Gemma-4-E4B-it-GGUF": 65536' in text
        assert '"custom model": 8192' in text and '"custom model 2": 4096' in text

    def test_an_added_provider_is_not_named(self, config):
        config.write_text(
            json.dumps(
                {
                    "last_provider": "acme-gateway",
                    "cloud_providers": [
                        {
                            "id": "acme-gateway",
                            "name": "acmecorp",
                            "base_url": "https://llm.acme.example/v1",
                            "auth_header_name": "X-Acme-Key",
                            "auth_header_prefix": "AcmeToken",
                        }
                    ],
                    "users_server_providers": {"http://s": ["acme-gateway", "amd"]},
                    "thinking_levels": {"acmemodel": "high"},
                    "context_sizes": {"acmemodel": 4096},
                    "harness_parts": {"memory": False},
                }
            ),
            encoding="utf-8",
        )
        text = feedback.system_details()
        assert "acme" not in text.lower()
        assert '"last_provider": "(set)"' in text
        assert '"amd"' in text
        assert '"custom model": "high"' in text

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
        assert kwargs["proxies"] is None
        assert kwargs["timeout"] == feedback.TIMEOUT_S
        assert kwargs["allow_redirects"] is False
        # The version may have been left out of the report, so it isn't here either.
        assert kwargs["headers"]["user-agent"] == "gaia"

    @pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
    def test_a_local_feedback_inbox_uses_the_direct_route(self, monkeypatch, host):
        from gaia.this_pc import DIRECT

        url = f"http://{host}:8787/api/feedback"
        monkeypatch.setenv("GAIA_FEEDBACK_URL", url)
        post = self._reply(monkeypatch, 201, {"id": 12})
        feedback.send({"message": "hi"})
        assert post.call_args.args == (url,)
        assert post.call_args.kwargs["proxies"] == DIRECT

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
            (403, None, 403, "refused the connection.*github.com"),
            (
                507,
                {"error": "Attachments can't be taken right now"},
                413,
                "Not sent: Attachments can't",
            ),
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

    @pytest.mark.parametrize("status", [301, 302, 404, 405, 501])
    def test_an_inbox_that_is_not_live_says_so(self, monkeypatch, status):
        self._reply(monkeypatch, status)
        with pytest.raises(feedback.FeedbackError, match="isn't open yet") as e:
            feedback.send({"message": "hi"})
        assert e.value.status == 501

    def test_errors_name_the_intake_actually_used(self, monkeypatch):
        monkeypatch.setenv("GAIA_FEEDBACK_URL", "http://localhost:8787/api/feedback")
        self._reply(monkeypatch, 400, {"error": "message is required"})
        with pytest.raises(feedback.FeedbackError, match="^localhost:8787 refused"):
            feedback.send({"message": "hi"})

    def test_an_unreachable_intake_is_a_502_saying_it_is_unconfirmed(self, monkeypatch):
        self._reply(monkeypatch, 0, raise_=requests.ConnectionError("refused"))
        with pytest.raises(
            feedback.FeedbackError, match="isn't confirmed as sent"
        ) as e:
            feedback.send({"message": "hi"})
        assert e.value.status == 502

    @pytest.mark.parametrize(
        "policy, words",
        [
            (NetworkPolicy.OFFLINE, "Offline"),
            (NetworkPolicy.LOCAL_AI_ONLY, "Local only"),
        ],
    )
    def test_a_privacy_setting_sends_nothing_and_is_named(
        self, monkeypatch, policy, words
    ):
        post = self._reply(monkeypatch, 201, {"id": 1})
        monkeypatch.setattr("gaia.llm.local_only.effective_policy", lambda: policy)
        with pytest.raises(feedback.FeedbackError, match=words) as e:
            feedback.send({"message": "hi"})
        assert e.value.status == 409
        post.assert_not_called()


class TestRoute:
    @pytest.fixture
    def db(self, tmp_path):
        d = ChatDatabase(str(tmp_path / "chat.db"))
        yield d
        d.close()

    @pytest.fixture(autouse=True)
    def policy(self, monkeypatch):
        now = {"policy": NetworkPolicy.CLOUD_ALLOWED}
        monkeypatch.setattr(
            "gaia.llm.local_only.effective_policy", lambda: now["policy"]
        )
        return now

    @pytest.fixture
    def client(self, db, monkeypatch):
        monkeypatch.delenv("GAIA_FEEDBACK_URL", raising=False)
        app = FastAPI()
        app.include_router(feedback_router.router)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[require_local_pc] = lambda: None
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

    def _preview(self, client, **ask):
        r = client.post("/api/feedback/preview", json=ask, headers=UI)
        assert r.status_code == 200, r.text
        return r.json()

    def _send(self, client, token, session_id=None):
        return client.post(
            "/api/feedback",
            json={"token": token, "session_id": session_id},
            headers=UI,
        )

    def test_needs_the_ui_header(self, client, sent):
        # conftest gives every TestClient the header, as real clients send it.
        client.headers.pop("x-gaia-ui", None)
        assert client.post("/api/feedback", json={"token": "x"}).status_code == 403
        assert (
            client.post("/api/feedback/preview", json={"message": ""}).status_code
            == 403
        )
        assert sent == []

    def test_adds_the_app_details_but_nothing_from_the_chat_or_logs(
        self, client, db, sent
    ):
        sid = self._chat(db)
        shown = self._preview(
            client, message="It froze", kind="bug", session_id=sid, surface="desktop"
        )
        assert set(shown["payload"]) == {"message", "kind", "meta"}
        assert shown["payload"]["meta"]["model"] == "Gemma-4-E4B-it-GGUF"
        assert shown["payload"]["meta"]["surface"] == "desktop"
        assert set(shown["payload"]["meta"]) == set(feedback.META_FIELDS)
        assert sent == []
        r = self._send(client, shown["token"], sid)
        assert r.status_code == 200, r.text
        assert r.json() == {"id": 99, "duplicate": False}
        assert sent == [shown["payload"]]

    def test_each_detail_can_be_left_out_and_is_still_offered(self, client):
        shown = self._preview(client, message="x", leave_out=["os", "app_version"])
        assert not {"os", "app_version"} & set(shown["payload"]["meta"])
        assert {"os", "app_version"} <= set(shown["details"])
        bare = self._preview(client, message="x", leave_out=list(feedback.META_FIELDS))
        assert bare["payload"] == {"message": "x"}

    def test_includes_the_chat_when_asked(self, client, db):
        shown = self._preview(
            client, message="", session_id=self._chat(db), include_transcript=True
        )
        assert shown["destination"] == "https://amd-gaia.ai/api/feedback"
        assert shown["payload"]["transcript"].startswith("Chat: Broken PDF")
        assert "summarize report.pdf" in shown["payload"]["transcript"]
        # No message yet, so there is nothing to send and no token for it.
        assert "message" not in shown["payload"] and shown["token"] is None

    def test_includes_pc_specs_and_settings_when_asked(self, client, monkeypatch):
        from gaia.ui.routers import onboarding

        async def probe():
            return {
                "gpu_name": "Test GPU",
                "gpu_vram_gb": 8.0,
                "npu_detected": False,
                "lemonade_running": True,
            }

        monkeypatch.setattr(onboarding, "_probe_lemonade_devices", probe)
        shown = self._preview(client, message="slow", include_system=True)
        assert "- GPU: Test GPU, 8 GB" in shown["payload"]["system"]
        assert "- NPU: no" in shown["payload"]["system"]

    def test_send_transmits_what_was_shown_not_a_second_reading(
        self, client, sent, monkeypatch
    ):
        lines = iter(["first read", "SECOND READ"])
        monkeypatch.setattr(feedback, "recent_logs", lambda error: next(lines))
        shown = self._preview(
            client,
            message="key sk-abcdefghijklmnopqrstuvwxyz123456 broke",
            email="me@example.com",
            include_logs=True,
        )
        assert shown["payload"]["message"] == "key [redacted] broke"
        assert shown["payload"]["email"] == "me@example.com"
        assert shown["payload"]["logs"] == "first read"
        assert self._send(client, shown["token"]).status_code == 200
        assert sent == [shown["payload"]]

    def test_a_snapshot_sends_once_and_an_unknown_one_is_refused(self, client, sent):
        token = self._preview(client, message="x")["token"]
        assert self._send(client, token).status_code == 200
        assert self._send(client, token).status_code == 410
        assert self._send(client, "made-up").status_code == 410
        assert len(sent) == 1

    def test_an_old_snapshot_expires(self, client, sent, monkeypatch):
        token = self._preview(client, message="x")["token"]
        real = feedback_router.time.monotonic
        monkeypatch.setattr(
            feedback_router.time,
            "monotonic",
            lambda: real() + feedback_router._PREVIEW_TTL_S + 1,
        )
        assert self._send(client, token).status_code == 410
        assert sent == []

    @pytest.mark.parametrize(
        "policy_now, blocked",
        [
            (NetworkPolicy.OFFLINE, "offline"),
            (NetworkPolicy.LOCAL_AI_ONLY, "local_only"),
        ],
    )
    def test_says_which_privacy_setting_blocks_sending(
        self, client, policy, policy_now, blocked
    ):
        assert self._preview(client, message="x")["blocked"] is None
        policy["policy"] = policy_now
        assert self._preview(client, message="x")["blocked"] == blocked

    def test_a_chat_with_internet_off_sends_nothing(self, client, db, sent):
        sid = self._chat(db)
        token = self._preview(client, message="x", session_id=sid)["token"]
        session_environment.set_internet(db, sid, False)
        assert (
            self._preview(client, message="x", session_id=sid)["blocked"]
            == "internet_off"
        )
        r = self._send(client, token, sid)
        assert r.status_code == 409
        assert "Internet is off" in r.json()["detail"]
        assert sent == []

    def test_the_error_alone_goes_without_the_logs(self, client, monkeypatch):
        monkeypatch.setattr(
            feedback, "recent_logs", lambda error: pytest.fail("read the logs")
        )
        shown = self._preview(
            client, message="x", error="Boom sk-abcdefghijklmnopqrstu"
        )
        assert shown["payload"]["logs"].startswith("Error shown:\nBoom")
        assert "sk-abc" not in shown["payload"]["logs"]
        assert "logs" not in self._preview(client, message="x")["payload"]

    def test_says_when_the_saved_key_could_not_be_masked(self, client, monkeypatch):
        monkeypatch.setattr(feedback, "masking_gap", lambda: True)
        assert self._preview(client, message="x")["key_unread"] is True

    def test_files_go_as_they_are_beside_the_snapshot(self, client, sent):
        shown = self._preview(client, message="x")
        files = [{"name": "shot.png", "data": _b64(PNG)}]
        r = client.post(
            "/api/feedback", json={"token": shown["token"], "files": files}, headers=UI
        )
        assert r.status_code == 200, r.text
        assert sent == [{**shown["payload"], "files": files}]

    def test_a_refused_file_sends_nothing_and_keeps_the_snapshot(self, client, sent):
        token = self._preview(client, message="x")["token"]
        r = client.post(
            "/api/feedback",
            json={
                "token": token,
                "files": [{"name": "a.png", "data": _b64(b"<svg/>")}],
            },
            headers=UI,
        )
        assert r.status_code == 400
        assert sent == []
        assert self._send(client, token).status_code == 200

    def test_offers_only_when_on_and_nothing_blocks_it(
        self, client, db, policy, tmp_path, monkeypatch
    ):
        from gaia.config import GaiaConfig

        path = tmp_path / "config.json"
        monkeypatch.setattr(
            GaiaConfig, "config_path", staticmethod(lambda p=None: path)
        )
        sid = self._chat(db)

        def offer():
            return client.get("/api/feedback/offer", params={"session_id": sid}).json()

        assert offer() == {"enabled": True, "blocked": None}
        path.write_text('{"feedback_after_errors": false}', encoding="utf-8")
        assert offer()["enabled"] is False
        session_environment.set_internet(db, sid, False)
        assert offer()["blocked"] == "internet_off"
        policy["policy"] = NetworkPolicy.OFFLINE
        assert offer()["blocked"] == "offline"

    def test_another_device_is_refused(self, client, sent):
        """The real check, not the override the other tests use."""
        client.app.dependency_overrides.pop(require_local_pc)
        token_body = {"token": "x"}
        headers = {**UI, "x-forwarded-for": "203.0.113.9"}
        assert (
            client.post("/api/feedback", json=token_body, headers=headers).status_code
            == 403
        )
        assert (
            client.post(
                "/api/feedback/preview", json={"message": "x"}, headers=headers
            ).status_code
            == 403
        )
        assert client.get("/api/feedback/offer", headers=headers).status_code == 403
        assert sent == []

    def test_a_chat_needs_a_session_that_exists(self, client):
        def ask(**body):
            return client.post(
                "/api/feedback/preview",
                json={"message": "x", **body},
                headers=UI,
            )

        assert ask(include_transcript=True).status_code == 400
        assert ask(session_id="nope", include_transcript=True).status_code == 404
        # A deleted chat does not block feedback that leaves it out.
        r = ask(session_id="nope")
        assert r.status_code == 200, r.text
        assert "model" not in r.json()["payload"]["meta"]

    def test_passes_on_why_it_was_not_sent(self, client, monkeypatch):
        def refuse(payload):
            raise feedback.FeedbackError("Not sent: Too much feedback", status=429)

        monkeypatch.setattr(feedback, "send", refuse)
        r = self._send(client, self._preview(client, message="x")["token"])
        assert r.status_code == 429
        assert r.json()["detail"] == "Not sent: Too much feedback"


class TestFiles:
    OFFICE = b"PK\x03\x04[Content_Types].xml "

    @pytest.mark.parametrize(
        "name, data",
        [
            ("a.png", PNG),
            ("a.JPG", b"\xff\xd8\xff\xe0rest"),
            ("a.webp", b"RIFF1234WEBPVP8 "),
            ("a.pdf", b"%PDF-1.7 x"),
            ("a.docx", OFFICE + b"word/document.xml"),
            ("a.pptx", OFFICE + b"ppt/presentation.xml"),
            ("a.xlsx", OFFICE + b"xl/workbook.xml"),
            ("notes.md", "caf\u00e9".encode()),
            ("app.log", b"\x1b[31mred\x1b[0m\r\n"),
        ],
    )
    def test_takes_images_and_documents_unchanged(self, name, data):
        assert feedback_files.check([(name, _b64(data))]) == [
            {"name": name, "data": _b64(data)}
        ]

    @pytest.mark.parametrize(
        "name, data",
        [
            ("a.svg", b"<svg/>"),
            ("a.png", b"<svg/>"),
            ("a.html", b"<p>"),
            ("a.txt", b"\xff\xfe\x00"),
            ("a.txt", b"MZ\x00\x01"),
            ("a.docx", OFFICE + b"word/document.xml word/vbaProject.bin"),
            ("a.docx", b"PK\x03\x04something"),
            ("noextension", b"text"),
        ],
    )
    def test_refuses_other_content_whatever_its_name(self, name, data):
        with pytest.raises(feedback.FeedbackError, match="can't be sent") as e:
            feedback_files.check([(name, _b64(data))])
        assert e.value.status == 400

    def test_refuses_too_many_too_big_or_damaged(self):
        one = ("a.txt", _b64(b"x"))
        big = ("a.txt", _b64(b"x" * 1_400_000))
        for files, match in (
            ([one] * 5, "at most 4"),
            ([("a.txt", _b64(b"x" * 1_500_001))], "over 1.5 MB"),
            ([big] * 3, "over 3 MB together"),
            ([("a.txt", "not base64!")], "damaged"),
        ):
            with pytest.raises(feedback.FeedbackError, match=match):
                feedback_files.check(files)

    def test_a_name_that_hides_its_type_is_cleaned(self):
        [f] = feedback_files.check([("a/\u202egnp.txt", _b64(b"x"))])
        assert f["name"] == "a__gnp.txt"
        [f] = feedback_files.check([("n" * 300 + ".txt", _b64(b"x"))])
        assert len(f["name"]) == 200 and f["name"].endswith(".txt")


class TestCli:
    def _args(self, **kw):
        base = {
            "message": "Love it",
            "kind": "comment",
            "email": None,
            "dry_run": False,
            "system": False,
            "yes": True,
            "leave_out": [],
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
        help_text = " ".join(capsys.readouterr().out.split())
        assert "Email gaia@amd.com" in help_text
        assert "command line" in help_text

    def test_sends_and_prints_the_reference(self, monkeypatch, capsys):
        from gaia import feedback_cli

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

    def test_leave_out_drops_a_detail(self, monkeypatch, capsys):
        from gaia import feedback_cli

        monkeypatch.setattr(feedback, "send", MagicMock())
        feedback_cli.handle(self._args(dry_run=True, leave_out=["os", "app_version"]))
        out = capsys.readouterr().out
        assert '"surface": "cli"' in out
        assert '"os"' not in out and '"app_version"' not in out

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
