# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The per-install feedback ID, deleting one's own reports, and adversarial input.

Every test keeps the ID file in its own temp folder and mocks the network; no
test reaches amd-gaia.ai or the real GAIA home.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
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

UI = {"x-gaia-ui": "1"}
FAKE_KEY = "sk-ant-api03-FAKEFAKEFAKEFAKEFAKEFAKE1234567890"


@pytest.fixture(autouse=True)
def id_file(tmp_path, monkeypatch):
    path = tmp_path / "feedback_id.json"
    monkeypatch.setattr(feedback_identity, "state_path", lambda: path)
    return path


@pytest.fixture
def online(monkeypatch):
    monkeypatch.delenv("GAIA_FEEDBACK_URL", raising=False)
    monkeypatch.setattr(
        "gaia.llm.local_only.effective_policy", lambda: NetworkPolicy.CLOUD_ALLOWED
    )


def _reply(monkeypatch, status, body=None, raise_=None):
    resp = MagicMock(status_code=status, reason="X")
    resp.json.side_effect = (lambda: body) if body is not None else ValueError("x")
    post = MagicMock(side_effect=raise_, return_value=resp)
    monkeypatch.setattr(requests, "post", post)
    return post


class TestIdentity:
    def test_none_until_a_report_makes_one(self, id_file):
        assert feedback_identity.current() is None
        assert not id_file.exists()

    def test_made_once_then_reused(self, id_file):
        first = feedback_identity.ensure()
        assert feedback_identity.ensure() == first
        assert feedback_identity.current() == first
        assert uuid.UUID(first.id).version == 4
        assert json.loads(id_file.read_text()) == {
            "id": first.id,
            "secret": first.secret,
        }

    def test_random_not_derived_from_this_pc(self, tmp_path, monkeypatch):
        ids = set()
        for n in range(3):
            path = tmp_path / f"id{n}.json"
            monkeypatch.setattr(feedback_identity, "state_path", lambda p=path: p)
            ids.add(feedback_identity.ensure().id)
        assert len(ids) == 3
        assert all(uuid.UUID(i).version == 4 for i in ids)

    def test_renew_changes_the_id_and_key(self):
        old = feedback_identity.ensure()
        new = feedback_identity.renew()
        assert new.id != old.id and new.secret != old.secret
        assert feedback_identity.current() == new

    def test_forget_removes_it_and_the_next_report_makes_a_new_one(self, id_file):
        old = feedback_identity.ensure()
        feedback_identity.forget()
        assert not id_file.exists() and feedback_identity.current() is None
        feedback_identity.forget()  # already gone: nothing to do, no error
        assert feedback_identity.ensure().id != old.id

    @pytest.mark.parametrize(
        "content",
        ["not json", "[]", '{"id": "x", "secret": "y"}', '{"id": "' + "a" * 36 + '"}'],
    )
    def test_a_damaged_file_is_an_error_not_a_silent_new_id(self, id_file, content):
        id_file.write_text(content, encoding="utf-8")
        with pytest.raises(feedback_identity.FeedbackIdentityError, match="Delete it"):
            feedback_identity.ensure()
        assert id_file.read_text(encoding="utf-8") == content

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
    def test_only_this_user_can_read_the_key(self, id_file):
        feedback_identity.ensure()
        assert (os.stat(id_file).st_mode & 0o077) == 0

    def test_a_report_carries_the_id_and_a_hash_never_the_secret(self):
        ident = feedback_identity.ensure()
        payload = feedback.build_payload("hi", identity=ident)
        assert payload["feedback_id"] == ident.id
        assert (
            payload["feedback_key"] == hashlib.sha256(ident.secret.encode()).hexdigest()
        )
        assert ident.secret not in feedback.encode(payload).decode()


class TestDeleteReports:
    def test_posts_the_id_with_the_secret_as_a_bearer(self, monkeypatch, online):
        ident = feedback_identity.ensure()
        post = _reply(monkeypatch, 200, {"deleted": 3})
        assert feedback.delete_reports(ident) == 3
        args, kwargs = post.call_args
        assert args == ("https://amd-gaia.ai/api/feedback/delete",)
        assert json.loads(kwargs["data"]) == {"feedback_id": ident.id}
        assert kwargs["headers"]["authorization"] == f"Bearer {ident.secret}"

    @pytest.mark.parametrize(
        "status, body, want, match",
        [
            (401, {"error": "Send the key"}, 400, "refused to delete"),
            (429, {"error": "Too many"}, 429, "Not deleted: Too many"),
            (503, {"error": "not configured"}, 503, "Not deleted"),
            (500, None, 502, "nothing was deleted"),
            (200, ["not", "an", "object"], 502, "couldn't delete"),
        ],
    )
    def test_says_why_it_was_not_deleted(
        self, monkeypatch, online, status, body, want, match
    ):
        _reply(monkeypatch, status, body)
        with pytest.raises(feedback.FeedbackError, match=match) as e:
            feedback.delete_reports(feedback_identity.ensure())
        assert e.value.status == want

    def test_offline_is_a_clear_error(self, monkeypatch, online):
        post = _reply(monkeypatch, 200, {"deleted": 1})
        monkeypatch.setattr(
            "gaia.llm.local_only.effective_policy", lambda: NetworkPolicy.OFFLINE
        )
        with pytest.raises(feedback.FeedbackError, match="Offline") as e:
            feedback.delete_reports(feedback_identity.ensure())
        assert e.value.status == 409
        post.assert_not_called()

    def test_unreachable_says_nothing_was_deleted(self, monkeypatch, online):
        _reply(monkeypatch, 0, raise_=requests.ConnectionError("down"))
        with pytest.raises(feedback.FeedbackError, match="nothing was deleted") as e:
            feedback.delete_reports(feedback_identity.ensure())
        assert e.value.status == 502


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
        monkeypatch.setattr(
            feedback,
            "send",
            lambda p: calls.append(p) or feedback.FeedbackResult(7, False),
        )
        return calls

    @pytest.fixture
    def deleted(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            feedback, "delete_reports", lambda ident: calls.append(ident) or 2
        )
        return calls

    def test_preview_shows_the_id_and_send_carries_the_same_bytes(self, client, sent):
        assert client.get("/api/feedback/identity", headers=UI).json()["id"] is None
        shown = client.post(
            "/api/feedback/preview", json={"message": "hi"}, headers=UI
        ).json()
        ident = feedback_identity.current()
        assert shown["payload"]["feedback_id"] == ident.id
        assert ident.secret not in json.dumps(shown)
        r = client.post(
            "/api/feedback",
            json={"message": "hi", "preview_token": shown["token"]},
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert feedback.encode(sent[0]) == feedback.encode(shown["payload"])
        assert client.get("/api/feedback/identity", headers=UI).json() == {
            "id": ident.id,
            "deleted": None,
        }

    def test_every_report_reuses_the_id(self, client, sent):
        for text in ("one", "two"):
            client.post("/api/feedback", json={"message": text}, headers=UI)
        assert sent[0]["feedback_id"] == sent[1]["feedback_id"]

    def test_new_id_keeps_old_reports_unless_asked(self, client, deleted):
        old = feedback_identity.ensure()
        r = client.post("/api/feedback/identity/renew", json={}, headers=UI).json()
        assert r["id"] != old.id and r["deleted"] is None
        assert deleted == []

    def test_new_id_can_delete_the_old_ids_reports_first(self, client, deleted):
        old = feedback_identity.ensure()
        r = client.post(
            "/api/feedback/identity/renew", json={"delete_reports": True}, headers=UI
        ).json()
        assert deleted == [old] and r["deleted"] == 2 and r["id"] != old.id

    def test_a_failed_delete_keeps_the_id_so_it_can_be_tried_again(
        self, client, monkeypatch
    ):
        old = feedback_identity.ensure()

        def refuse(ident):
            raise feedback.FeedbackError("Couldn't reach amd-gaia.ai", status=502)

        monkeypatch.setattr(feedback, "delete_reports", refuse)
        for route in ("renew", "forget"):
            r = client.post(
                f"/api/feedback/identity/{route}",
                json={"delete_reports": True},
                headers=UI,
            )
            assert r.status_code == 502 and "Couldn't reach" in r.json()["detail"]
            assert feedback_identity.current() == old

    def test_delete_id_removes_it_and_the_next_report_makes_a_new_one(
        self, client, sent, deleted
    ):
        old = feedback_identity.ensure()
        r = client.post("/api/feedback/identity/forget", json={}, headers=UI)
        assert r.json() == {"id": None, "deleted": None}
        assert feedback_identity.current() is None and deleted == []
        client.post("/api/feedback", json={"message": "again"}, headers=UI)
        assert sent[0]["feedback_id"] != old.id

    def test_delete_my_reports_keeps_the_id(self, client, deleted):
        ident = feedback_identity.ensure()
        r = client.post("/api/feedback/identity/delete-reports", headers=UI).json()
        assert r == {"id": ident.id, "deleted": 2}
        assert feedback_identity.current() == ident

    def test_delete_my_reports_without_an_id_says_so(self, client, deleted):
        r = client.post("/api/feedback/identity/delete-reports", headers=UI)
        assert r.status_code == 409 and "no feedback ID" in r.json()["detail"]
        assert deleted == []

    def test_identity_routes_need_the_ui_header(self, client, deleted):
        client.headers.pop("x-gaia-ui", None)
        assert client.get("/api/feedback/identity").status_code == 403
        assert client.post("/api/feedback/identity/delete-reports").status_code == 403
        assert deleted == []

    # -- adversarial input -------------------------------------------------

    def test_a_fake_api_key_in_the_logs_is_masked_in_preview_and_payload(
        self, client, sent, monkeypatch, tmp_path
    ):
        from gaia import log_sources
        from gaia.log_sources import LogFile

        log = tmp_path / "gaia.log"
        log.write_text(
            f"ERROR auth failed with {FAKE_KEY} for bob@example.com "
            f"in {Path.home() / 'secret.txt'}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            log_sources,
            "find_file",
            lambda source, name: (
                LogFile(name="gaia.log", path=log) if source == "gaia" else None
            ),
        )
        ask = {"message": "It broke", "include_logs": True}
        shown = client.post("/api/feedback/preview", json=ask, headers=UI).json()
        client.post(
            "/api/feedback",
            json={**ask, "preview_token": shown["token"]},
            headers=UI,
        )
        for text in (
            json.dumps(shown, ensure_ascii=False),
            feedback.encode(sent[0]).decode(),
        ):
            assert FAKE_KEY not in text
            assert "bob@example.com" not in text
            assert str(Path.home()) not in text
        assert "[email]" in sent[0]["logs"]

    def test_emails_in_the_chat_are_masked_but_the_reply_address_is_kept(
        self, client, db, sent
    ):
        s = db.create_session(title="t", model="m")
        db.add_message(s["id"], "user", "mail carol@corp.example.org the summary")
        r = client.post(
            "/api/feedback",
            json={
                "message": "x",
                "email": "me@example.com",
                "session_id": s["id"],
                "include_transcript": True,
            },
            headers=UI,
        )
        assert r.status_code == 200, r.text
        assert "carol@corp.example.org" not in sent[0]["transcript"]
        assert sent[0]["email"] == "me@example.com"

    def test_a_huge_message_is_refused_before_anything_is_sent(self, client, sent):
        r = client.post(
            "/api/feedback",
            json={"message": "a" * (feedback.MAX_MESSAGE + 1)},
            headers=UI,
        )
        assert r.status_code == 400 and "shorten it" in r.json()["detail"]
        assert sent == []

    def test_emoji_rtl_and_control_bytes(self, client, sent):
        text = "توقف 🙂‮\x00\x07 é" + "😀" * 10
        r = client.post("/api/feedback", json={"message": text}, headers=UI)
        assert r.status_code == 200, r.text
        got = sent[0]["message"]
        assert "\x00" not in got and "\x07" not in got
        assert got.startswith("توقف 🙂") and got.endswith("😀" * 10)
        # Counted by code points, as the Worker counts them.
        exact = "😀" * feedback.MAX_MESSAGE
        assert feedback.build_payload(exact)["message"] == exact

    @pytest.mark.parametrize(
        "email", ["not-an-email", "a@b", "x" * 250 + "@b.co", "<script>@x.io bad"]
    )
    def test_a_bad_reply_email_is_refused(self, client, sent, email):
        r = client.post(
            "/api/feedback", json={"message": "x", "email": email}, headers=UI
        )
        assert r.status_code in (400, 422)
        assert sent == []

    @pytest.mark.parametrize(
        "status, body, want",
        [
            (400, {"error": "message is required"}, 400),
            (429, {"error": "Too much"}, 429),
            (500, None, 502),
            (503, {"error": "paused"}, 503),
        ],
    )
    def test_server_errors_reach_the_dialog_and_keep_nothing_hidden(
        self, client, monkeypatch, online, status, body, want
    ):
        _reply(monkeypatch, status, body)
        r = client.post("/api/feedback", json={"message": "x"}, headers=UI)
        assert r.status_code == want and r.json()["detail"]

    def test_offline_network_says_nothing_was_sent(self, client, monkeypatch, online):
        _reply(monkeypatch, 0, raise_=requests.ConnectionError("no route"))
        r = client.post("/api/feedback", json={"message": "x"}, headers=UI)
        assert r.status_code == 502 and "nothing was sent" in r.json()["detail"]


class TestCli:
    def _args(self, **kw):
        base = dict(
            message=None,
            kind=None,
            email=None,
            dry_run=False,
            system=False,
            yes=True,
            show_id=False,
            reset_id=False,
            forget_id=False,
            delete_my_reports=False,
        )
        base.update(kw)
        return argparse.Namespace(**base)

    def test_flags_are_registered(self):
        from gaia import feedback_cli

        parser = argparse.ArgumentParser()
        feedback_cli.add_subparser(parser.add_subparsers(dest="action"))
        args = parser.parse_args(["feedback", "--reset-id", "--delete-my-reports"])
        assert args.reset_id and args.delete_my_reports and args.message is None

    def test_show_id(self, capsys):
        from gaia import feedback_cli

        feedback_cli.handle(self._args(show_id=True))
        assert "No feedback ID yet" in capsys.readouterr().out
        ident = feedback_identity.ensure()
        feedback_cli.handle(self._args(show_id=True))
        assert ident.id in capsys.readouterr().out

    def test_reset_and_forget(self, capsys, monkeypatch):
        from gaia import feedback_cli

        monkeypatch.setattr(feedback, "delete_reports", MagicMock())
        old = feedback_identity.ensure()
        feedback_cli.handle(self._args(reset_id=True))
        assert feedback_identity.current().id != old.id
        assert "keep the old ID" in capsys.readouterr().out
        feedback_cli.handle(self._args(forget_id=True))
        assert feedback_identity.current() is None
        feedback.delete_reports.assert_not_called()

    def test_delete_my_reports_asks_and_can_be_declined(self, capsys, monkeypatch):
        from gaia import feedback_cli

        delete = MagicMock(return_value=4)
        monkeypatch.setattr(feedback, "delete_reports", delete)
        ident = feedback_identity.ensure()
        monkeypatch.setattr(feedback_cli.sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(feedback_cli.sys.stdout, "isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda prompt: "n")
        feedback_cli.handle(
            self._args(delete_my_reports=True, reset_id=True, yes=False)
        )
        assert "Nothing deleted" in capsys.readouterr().out
        delete.assert_not_called()
        assert feedback_identity.current() == ident  # declining also keeps the ID
        feedback_cli.handle(self._args(delete_my_reports=True, reset_id=True))
        delete.assert_called_once_with(ident)
        assert "Deleted 4 report(s)" in capsys.readouterr().out
        assert feedback_identity.current().id != ident.id

    def test_a_failed_delete_exits_1_and_keeps_the_id(self, capsys, monkeypatch):
        from gaia import feedback_cli

        def refuse(ident):
            raise feedback.FeedbackError("Couldn't reach amd-gaia.ai", status=502)

        monkeypatch.setattr(feedback, "delete_reports", refuse)
        ident = feedback_identity.ensure()
        with pytest.raises(SystemExit) as e:
            feedback_cli.handle(self._args(delete_my_reports=True, forget_id=True))
        assert e.value.code == 1 and "Couldn't reach" in capsys.readouterr().err
        assert feedback_identity.current() == ident

    def test_message_and_id_flags_do_not_mix(self, capsys):
        from gaia import feedback_cli

        with pytest.raises(SystemExit) as e:
            feedback_cli.handle(self._args(message="hi", reset_id=True))
        assert e.value.code == 2

    def test_dry_run_shows_the_id_it_would_send(self, capsys):
        from gaia import feedback_cli

        feedback_cli.handle(self._args(message="hi", dry_run=True))
        out = capsys.readouterr().out
        ident = feedback_identity.current()
        assert f'"feedback_id": "{ident.id}"' in out
        assert ident.secret not in out
