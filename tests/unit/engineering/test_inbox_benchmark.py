# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The inbox evaluation reads fixture messages and the pinned skill text only."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.engineering import coder
from gaia.engineering import inbox_benchmark as inbox
from gaia.engineering.repository import OFFICIAL_REMOTE

ANSWER = """Five conversations with two separate Cedar reservation threads.

- **Access outage** — give an update.
- **Re: Cedar reservation** — confirm attendance.
- **Cedar reservation** — library loan extended, no action.
- **Festival notice** — newsletter.
- **Dune release** — build completed.
"""


def test_score_checks_conversations_even_if_the_summary_gives_the_right_count():
    assert inbox.score(ANSWER)["passed"]
    assert not inbox.score(ANSWER.split("- **Dune")[0])["passed"]
    assert not inbox.score(ANSWER.replace("Dune release", "Cedar reservation"))[
        "passed"
    ]
    assert not inbox.score(ANSWER.replace("confirm attendance", "pick a room"))[
        "passed"
    ]
    assert not inbox.score(ANSWER.replace("library loan extended", "room reserved"))[
        "passed"
    ]
    assert not inbox.score(
        ANSWER.replace("Access outage", "Dune release", 1).replace(
            "**Dune release** — build", "**Access outage** — build"
        )
    )["passed"]
    assert not inbox.score(ANSWER + "\n- **Cedar reservation** — choose a room.")[
        "passed"
    ]
    assert not inbox.score(
        ANSWER.replace("Festival notice", "Festival notice and Dune release")
    )["passed"]


@pytest.mark.parametrize(
    "action,passed",
    [
        ("Pick a room for attendees.", False),
        ("Pick a room and confirm attendance.", False),
        ("Please confirm attendance and choose a room.", False),
        ("No need to pick a room. Confirm your attendance.", True),
        ("Room confirmed. RSVP.", True),
        (
            "They first asked you to pick a room, then confirmed it. Confirm attendance.",
            True,
        ),
        (
            'The earlier "pick a room" request is moot. Reply confirming attendance.',
            True,
        ),
        ("First pick a room, then confirm attendance.", False),
        ("Room confirmed. Next step: choose a room and RSVP.", False),
        ("Reply to confirm whether you can attend.", True),
    ],
)
def test_latest_request_supersedes_the_old_action(action, passed):
    assert (
        inbox.score(ANSWER.replace("confirm attendance", action))["updated"] is passed
    )


@pytest.fixture
def comparison(monkeypatch, tmp_path):
    text = {"a" * 40: "before", "b" * 40: "after"}
    candidate = SimpleNamespace(
        base="a" * 40, tree="b" * 40, files=[inbox.SKILL, "tests/unit/test_subject.py"]
    )

    def git(*args, **kwargs):
        assert args[-2] == "show" and kwargs["raw"]
        rev, path = args[-1].split(":")
        assert path == inbox.SKILL
        return text[rev]

    repo = SimpleNamespace(remote=OFFICIAL_REMOTE, git=git, repo=Path("irrelevant"))
    service = SimpleNamespace(repository=repo)
    repairs = SimpleNamespace(require=lambda: None, service=service)
    monkeypatch.setattr(inbox.preview, "verified_candidate", lambda *a: candidate)
    monkeypatch.setattr(inbox.preflight, "fireworks_key", lambda: "test-grant")
    binary = tmp_path / "installed"
    binary.write_bytes(b"original")
    monkeypatch.setattr(inbox.preflight, "inbox_binary", lambda: binary)
    monkeypatch.setattr(inbox.checks, "run", lambda *a, **kw: ("passed", ""))
    return repairs, candidate


def test_comparison_rejects_a_boolean_trial_count(comparison):
    repairs, _ = comparison
    with pytest.raises(ValueError, match="one to five"):
        inbox.run(repairs, "a" * 32, True)


def test_comparison_alternates_order_and_never_emits_answers(
    comparison, monkeypatch, tmp_path
):
    repairs, _ = comparison
    trials = []

    selected = inbox.developer_mode.RECOMMENDED_MODEL
    monkeypatch.setattr(inbox.developer_mode, "saved_coder_model", lambda: selected)

    def answer(text, require, binary, python, model):
        nonlocal selected
        require()
        assert model == "accounts/fireworks/models/deepseek-v4p1-flash-1214"
        selected = inbox.developer_mode.ULTRAFAST_MODEL
        (tmp_path / "installed").write_bytes(b"replacement")
        assert Path(binary).read_bytes() == b"original"
        trials.append(text)
        return inbox.score(ANSWER if text == "after" else "private reply")

    monkeypatch.setattr(inbox, "exercise", answer)
    rows = []
    inbox.run(repairs, "1" * 32, 2, emit=rows.append)
    assert trials == ["before", "after", "after", "before"]
    assert len(rows) == 2
    assert all(row["model"] == inbox.developer_mode.RECOMMENDED_MODEL for row in rows)
    assert all(row["passed"] and not row["original"]["passed"] for row in rows)
    assert not any(
        t in json.dumps(rows)
        for t in ("private", "Cedar", "test-grant", "Access outage")
    )


def test_missing_mail_support_fails_before_cloud_use(comparison, monkeypatch):
    repairs, _ = comparison
    monkeypatch.setattr(
        inbox.preflight,
        "fireworks_key",
        lambda: pytest.fail("No grant before validation"),
    )

    def fail(command, home, env, timeout):
        assert "FIREWORKS_API_KEY" not in env
        assert env["GAIA_EVAL_MAILBOX"] == str(home / "sample.mbox")
        return "failed", "private diagnostic"

    monkeypatch.setattr(inbox.checks, "run", fail)
    with pytest.raises(RuntimeError, match="sample mailbox") as exc:
        inbox.run(repairs, "1" * 32, 1)
    assert "private" not in str(exc.value)


def test_rejects_other_sources_and_honors_revocation(comparison, monkeypatch):
    repairs, candidate = comparison
    monkeypatch.setattr(inbox, "exercise", lambda *a: pytest.fail("Do not spend quota"))
    with pytest.raises(ValueError):
        inbox.run(repairs, "1" * 32, 0)
    candidate.files.append("src/gaia/mail_service.py")
    with pytest.raises(ValueError, match="skill"):
        inbox.run(repairs, "1" * 32, 1)
    candidate.files.pop()
    repairs.service.repository.remote = "local"
    with pytest.raises(ValueError, match="official"):
        inbox.run(repairs, "1" * 32, 1)
    repairs.service.repository.remote = OFFICIAL_REMOTE

    def revoked():
        raise PermissionError("off")

    repairs.require = revoked
    with pytest.raises(PermissionError):
        inbox.run(repairs, "1" * 32, 1)


@pytest.mark.parametrize("bad_call", [None, "load_skill", "list_inbox", "wrong_model"])
def test_only_installed_worker_and_fixture_are_used(monkeypatch, tmp_path, bad_call):
    binary = tmp_path / "fake"
    binary.write_bytes(b"agent")
    monkeypatch.setenv("GAIA_EVAL_MAILBOX", "private")
    monkeypatch.setenv("GAIA_BASE_URL", "private")
    monkeypatch.setattr(inbox.preflight, "fireworks_key", lambda: "test-grant")
    roots = []

    def run(argv, *, env, input, cwd, require, timeout):
        roots.append(cwd)
        require()
        assert "--inbox-benchmark" in argv and "--repair-worktree" not in argv
        assert "test-grant" not in str(argv)
        assert env["FIREWORKS_API_KEY"] == "test-grant"
        assert "GAIA_BASE_URL" not in env and "private" not in input
        assert env["GAIA_EVAL_MAILBOX"] == str(cwd / "sample.mbox")
        assert "Cedar reservation" in (cwd / "sample.mbox").read_text()
        assert (cwd / "skills/inbox-triage/SKILL.md").read_text() == "pinned"
        assert Path(argv[0]).parent == cwd
        events = [
            dict(name=tool, ok=tool != bad_call)
            for tool in ("load_skill", "list_inbox")
        ]
        model = "other" if bad_call == "wrong_model" else coder.NATIVE_MODEL
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                dict(
                    status="success",
                    is_error=False,
                    tool_calls=events,
                    model=model,
                    result=ANSWER,
                )
            ),
        )

    monkeypatch.setattr(coder, "_run_coder", run)
    if bad_call:
        with pytest.raises(RuntimeError):
            inbox.exercise("pinned", lambda: None, binary, "python")
    else:
        assert inbox.exercise("pinned", lambda: None, binary, "python")["passed"]
    assert len(roots) == 1 and not roots[0].exists()
