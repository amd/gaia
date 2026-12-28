# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Publish to a local bare repository. GitHub is simulated and no credentials are used."""

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.engineering import candidate, checks, coder, preflight, publication
from gaia.engineering.findings import AREAS, Finding
from gaia.engineering.repairs import Repairs, _correction_reason, can_correct
from gaia.engineering.repository import OFFICIAL_REMOTE
from gaia.engineering.service import EngineeringService


def git(folder, *args):
    result = subprocess.run(
        ["git", "-C", str(folder), *args],
        check=True,
        capture_output=True,
        encoding="utf8",
    )
    return result.stdout.strip()


def test_skill_only_request_rejects_other_source_before_running_tests(
    managed, monkeypatch
):
    record = managed.repairs.get(managed.key)
    managed.repairs.save(record, finding="inbox-skill/duplicate", attempts=1)
    monkeypatch.setattr(
        checks, "python_tests", lambda *a: pytest.fail("Unrelated edit ran tests")
    )
    outcome = checks.verify(managed.repairs, managed.key, record["revision"])
    assert outcome["status"] == "failed_checks"
    assert outcome["checks"][0]["status"] == "wrong_scope"
    assert not outcome["verified"]
    reason = _correction_reason(outcome)
    assert "hub/skills/inbox-triage/SKILL.md" in reason
    assert "private-local-marker" not in reason
    with pytest.raises(ValueError, match="verified"):
        publication.preview(managed.repairs, managed.key)


def test_skill_edit_without_tests_requests_a_regression_not_a_scope_change(
    managed, monkeypatch
):
    record = managed.repairs.get(managed.key)
    managed.repairs.save(record, finding="inbox-skill/duplicate", attempts=1)
    patch = SimpleNamespace(files=("hub/skills/inbox-triage/SKILL.md",), diff="")
    monkeypatch.setattr(checks, "current", lambda *args: patch)
    outcome = checks.verify(managed.repairs, managed.key, record["revision"])
    assert outcome["status"] == "failed_checks"
    assert outcome["checks"][0]["status"] == "no_tests"
    assert "no runnable" in _correction_reason(outcome)


def test_skill_scope_is_rechecked_before_looking_up_the_publisher(managed, monkeypatch):
    # A changed category on a local record cannot mislabel a code change
    # as a skill-only fix, even if a previous verification appears valid.
    monkeypatch.setattr(
        preflight, "account", lambda: pytest.fail("Unexpected account lookup")
    )
    record = managed.repairs.get(managed.key)
    managed.repairs.save(
        record,
        finding="inbox-skill/duplicate",
        status="verified",
        verified=record["revision"],
        verification_version=checks.VERIFICATION_VERSION,
        checks=[dict(suite="pytest", status="passed", passed=1, failed=0)],
    )
    with pytest.raises(ValueError, match="approved skill"):
        publication.preview(managed.repairs, managed.key)


@pytest.fixture
def managed(tmp_path, monkeypatch, request):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("GAIA_PRIVATE_EXCEPTION", "private-example")
    source = tmp_path / "source"
    (source / "src/gaia").mkdir(parents=True)
    (source / "tests/unit").mkdir(parents=True)
    (source / "src/gaia/fixture.py").write_text("VALUE = 1\n")
    if getattr(request, "param", None) == "paired":
        (source / "tests/unit/test_fixture.py").write_text(
            "from pathlib import Path\n"
            "def test_compatibility():\n"
            "    assert Path('src/gaia/fixture.py').read_text().strip() == 'VALUE = 1'\n"
        )
    (source / ".gitignore").write_text("scratch/\n")
    git(source, "init", "-b", "main")
    git(source, "add", ".")
    git(
        source,
        "-c",
        "user.name=Upstream",
        "-c",
        "user.email=u@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    service = EngineeringService(tmp_path / "private", developer_mode=True)
    repo = service.repository
    repo.remote = source.as_uri()
    base = repo.ensure_clone()["head"]
    repairs = Repairs(service)
    record = repairs.create(Finding("inbox", "duplicate"), "gaia")
    key = record["fix_id"]
    folder = Path(repo.create_worktree(key, base)["path"])
    # This fixture performs no fetch after switching the cached origin.
    git(folder, "remote", "set-url", "origin", OFFICIAL_REMOTE)
    repo.remote = OFFICIAL_REMOTE
    (folder / "src/gaia/fixture.py").write_text("VALUE = 2\n")
    test = folder / "tests/unit/test_fixture.py"
    if test.exists():
        test = test.with_name("test_correction.py")
    test.parent.mkdir(exist_ok=True, parents=True)
    test.write_text(
        "import os\nfrom pathlib import Path\n\n"
        "def test_the_verified_tree_uses_no_private_profile_or_untracked_files():\n"
        "    assert 'GAIA_PRIVATE_EXCEPTION' not in os.environ\n"
        "    assert 'FIREWORKS_API_KEY' not in os.environ\n"
        "    assert 'GH_TOKEN' not in os.environ\n"
        "    assert not Path('scratch').exists()\n"
        "    assert not Path('.git').exists()\n"
        "    assert Path('src/gaia/fixture.py').read_text().strip() == 'VALUE = 2'\n"
    )
    (folder / "scratch").mkdir()
    (folder / "scratch/notes.log").write_text("private-local-marker")
    frozen = candidate.capture(repo, key, base)
    repairs.save(
        record, status="edited", base=base, revision=frozen.tree, committed=False
    )
    return SimpleNamespace(
        repairs=repairs,
        source=source,
        key=key,
        repo=repo,
        folder=folder,
        test=test,
        base=base,
        frozen=frozen,
    )


def test_one_reviewed_correction_can_repair_a_failed_proposal(managed, monkeypatch):
    m = managed
    monkeypatch.setattr(coder.developer_mode, "saved_coder", lambda: "gaia")
    # A prior generated test expected the wrong result. Test approval alone
    # does not grant the model access to the worktree.
    m.test.write_text(m.test.read_text().replace("VALUE = 2", "VALUE = 3"))
    original = candidate.capture(m.repo, m.key, m.base)
    m.repairs.save(
        m.repairs.get(m.key), revision=original.tree, automatic=True, attempts=1
    )
    (m.folder / "scratch/notes.log").unlink()
    monkeypatch.setattr(preflight, "fireworks_key", lambda: "fake-key")
    monkeypatch.setattr(preflight, "repair_binary", lambda: Path("gaiacpp"))
    calls = []

    def edit(argv, **kwargs):
        calls.append(kwargs["input"])
        assert "--repair-worktree" in argv and coder.NATIVE_MODEL in argv
        kwargs["require"]()
        m.test.write_text(m.test.read_text().replace("VALUE = 3", "VALUE = 2"))
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=json.dumps(
                dict(
                    result="ok",
                    model=coder.NATIVE_MODEL,
                    status="success",
                    is_error=False,
                )
            ),
        )

    monkeypatch.setattr(coder, "_run_coder", edit)
    claims = []

    def started(record):
        assert record == m.repairs.get(m.key)
        claims.append((record["status"], record["attempts"], record["revision"]))

    failed = checks.verify(m.repairs, m.key, original.tree, started=started)
    assert claims == [("checking", 1, original.tree)]
    assert failed["status"] == "failed_checks" and can_correct(failed)
    m.repairs.save(failed, paired=["private-diagnostic"])
    with pytest.raises(ValueError, match="changed"):
        m.repairs.correct(m.key, "0" * 40, started=started)
    with pytest.raises(ValueError):
        publication.preview(m.repairs, m.key)
    with monkeypatch.context() as offline:

        def missing():
            raise RuntimeError("Missing Fireworks key")

        offline.setattr(preflight, "fireworks_key", missing)
        with pytest.raises(RuntimeError, match="Missing Fireworks"):
            m.repairs.correct(m.key, original.tree, started=started)
    assert not calls and m.repairs.get(m.key)["attempts"] == 1
    verify = checks.verify

    def observe_handoff(manager, key, revision, *, pending=None):
        assert manager.get(key)["status"] == "checking"
        assert manager.get(key) == pending
        with pytest.raises(ValueError, match="busy"):
            verify(manager, key, revision)
        with pytest.raises(ValueError, match="changed"):
            verify(manager, key, revision, pending=dict(pending, attempts=1))
        return verify(manager, key, revision, pending=pending)

    monkeypatch.setattr(checks, "verify", observe_handoff)
    result = m.repairs.correct(m.key, original.tree, started=started)
    assert claims == [("checking", 1, original.tree), ("running", 2, None)]
    assert result["status"] == "verified" and result["verified"] == m.frozen.tree
    assert result["attempts"] == 2 and result["first_checks"] == failed["checks"]
    assert not can_correct(result)
    with pytest.raises(ValueError):
        m.repairs.correct(m.key, original.tree)
    assert len(calls) == 1 and "final correction" in calls[0]
    assert "tests/unit/test_fixture.py lines 1-10" in calls[0]
    assert "src/gaia/fixture.py lines 1-1" in calls[0]
    assert "GAIA_PRIVATE_EXCEPTION" not in calls[0] and "VALUE = 3" not in calls[0]
    assert "pinned revision" not in calls[0]
    assert "private-" not in calls[0] and str(m.folder) not in calls[0]
    assert not result["committed"] and not result.get("pr")


def test_malformed_verdict_cannot_restore_a_preview_or_draft(managed):
    m = managed
    for changes in (
        dict(failed=False),
        dict(passed=True),
        dict(passed=1_000_000),
        dict(suite="unknown"),
        dict(status="failed"),
    ):
        check = dict(suite="vitest", status="passed", passed=1, failed=0)
        check.update(changes)
        m.repairs.save(
            m.repairs.get(m.key),
            status="verified",
            verified=m.frozen.tree,
            verification_version=checks.VERIFICATION_VERSION,
            checks=[check],
        )
        job = m.repairs.get(m.key)
        assert job["status"] == "edited" and not job["verified"] and not job["checks"]
        with pytest.raises(ValueError, match="verified"):
            publication.preview(m.repairs, m.key)


def test_an_older_verdict_requires_new_checks_before_a_contribution(managed):
    m = managed
    m.repairs.save(
        m.repairs.get(m.key),
        status="verified",
        verified=m.frozen.tree,
        verification_version=checks.VERIFICATION_VERSION - 1,
        checks=[dict(suite="pytest", status="passed", passed=1, failed=0)],
    )
    job = m.repairs.get(m.key)
    assert job["status"] == "edited" and not job["verified"] and not job["checks"]
    assert candidate.current(m.repairs, m.key).tree == m.frozen.tree
    with pytest.raises(ValueError, match="verified"):
        publication.preview(m.repairs, m.key)


@pytest.mark.parametrize(
    "diagnostic", ["return dict(success=False, error=key)", "print(key)"]
)
def test_mail_identifier_in_an_error_or_log_stops_before_generated_tests(
    managed, diagnostic, monkeypatch
):
    m = managed
    package = m.folder / "src/gaia"
    (package / "__init__.py").write_text("")
    (package / "mail_service.py").write_text(
        "class MailService:\n"
        "    _email_turn_reads = _email_turn_body_chars = 0\n"
        "    def dispatch(self, method, request):\n"
        "        key = request['args']['message_id']\n"
        "        if self._email_call('get_message', key) is None:\n"
        f"            {diagnostic}\n"
        "            return dict(success=False, error='No message')\n"
        "        return dict(success=True)\n"
    )
    snapshot = candidate.capture(m.repo, m.key, m.base)
    m.repairs.save(m.repairs.get(m.key), revision=snapshot.tree, attempts=1)
    monkeypatch.setattr(
        checks,
        "python_tests",
        lambda *a: pytest.fail(
            "Run generated tests only after the privacy check passes"
        ),
    )
    job = checks.verify(m.repairs, m.key, snapshot.tree)
    assert job["status"] == "failed_checks" and can_correct(job)
    assert [(c["suite"], c["status"]) for c in job["checks"]] == [
        ("mail_privacy", "assertion"),
    ]
    assert "msg-" not in str(job)
    with pytest.raises(ValueError, match="verified"):
        publication.preview(m.repairs, m.key)


def test_export_and_verify_ignore_private_files_and_the_real_index(managed):
    m = managed
    assert m.frozen.files == ("src/gaia/fixture.py", "tests/unit/test_fixture.py")
    assert "private-local-marker" not in m.frozen.diff
    assert not git(m.folder, "diff", "--cached")
    assert "test_the_verified_tree" in m.frozen.diff
    result = checks.verify(m.repairs, m.key, m.frozen.tree)
    assert result["status"] == "verified" and result["verified"] == m.frozen.tree
    assert result["checks"] == [
        dict(suite="pytest", status="passed", passed=1, failed=0),
        dict(suite="regression", status="passed", passed=1, failed=0),
    ]
    assert not git(m.folder, "diff", "--cached")
    assert not (m.folder / "tests/unit/__pycache__").exists()


def test_checks_reject_skips_empty_coverage_and_broken_regressions(managed):
    m = managed
    for text in (
        "def test_bad(): assert False\n",
        "def helper(): pass\n",
        "import pytest\n@pytest.mark.skip(reason='fixture')\ndef test_skip(): pass\n",
        "def bad syntax()\n",
        "def test_vacuous(): assert True\n",
    ):
        m.test.write_text(text)
        snapshot = candidate.capture(m.repo, m.key, m.base)
        m.repairs.save(m.repairs.get(m.key), revision=snapshot.tree)
        result = checks.verify(m.repairs, m.key, snapshot.tree)
        assert result["status"] == "failed_checks" and result["verified"] is None
        with pytest.raises(ValueError, match="verified"):
            publication.preview(m.repairs, m.key)
    assert result["checks"][-1]["status"] == "not_reproduced"


@pytest.mark.parametrize("managed", ["paired"], indirect=True)
def test_an_existing_suite_can_veto_a_green_new_regression(managed):
    m = managed
    result = checks.verify(m.repairs, m.key, m.frozen.tree)
    assert result["status"] == "failed_checks" and result["verified"] is None
    assert result["checks"] == [
        dict(suite="pytest", status="assertion", passed=1, failed=1)
    ]
    assert result["paired"] == ["tests/unit/test_fixture.py"]
    # Trying to weaken this existing assertion cannot make the repair pass.
    (m.folder / result["paired"][0]).write_text(
        "def test_compatibility(): assert True\n"
    )
    snapshot = candidate.capture(m.repo, m.key, m.base)
    m.repairs.save(result, revision=snapshot.tree)
    result = checks.verify(m.repairs, m.key, snapshot.tree)
    assert result["status"] == "failed_checks" and result["verified"] is None
    assert result["checks"][0]["status"] == "changed_test"


@pytest.mark.parametrize("managed", ["paired"], indirect=True)
def test_appending_to_a_protected_python_suite_is_not_a_missing_test(managed):
    m = managed
    target = m.folder / "tests/unit/test_fixture.py"
    target.write_text(target.read_text() + "\ndef test_extra(): assert False\n")
    snapshot = candidate.capture(m.repo, m.key, m.base)
    m.repairs.save(m.repairs.get(m.key), revision=snapshot.tree)
    result = checks.verify(m.repairs, m.key, snapshot.tree)
    assert result["status"] == "failed_checks" and result["verified"] is None
    assert result["checks"] == [
        dict(suite="regression", status="changed_test", passed=0, failed=0)
    ]
    with pytest.raises(ValueError, match="verified"):
        publication.preview(m.repairs, m.key)


@pytest.mark.parametrize("managed", ["paired"], indirect=True)
def test_literal_contract_update_is_proven_and_disclosed(managed):
    m = managed
    target = m.folder / "tests/unit/test_fixture.py"
    target.write_text(target.read_text().replace("VALUE = 1", "VALUE = 2"))
    snapshot = candidate.capture(m.repo, m.key, m.base)
    m.repairs.save(m.repairs.get(m.key), revision=snapshot.tree)
    result = checks.verify(m.repairs, m.key, snapshot.tree)
    assert result["status"] == "verified"
    assert result["changed_expectations"] == 1
    assert result["checks"][-1] == dict(
        suite="regression", status="passed", passed=2, failed=0
    )
    assert "1 assertion" in publication._description(result)[1]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\r", "\v", "\x85"])
def test_every_byte_of_added_text_must_be_reviewable(managed, separator):
    m = managed
    path = m.folder / "src/gaia/fixture.py"
    path.write_bytes(f"# text{separator}customer@example.invalid\nVALUE = 2\n".encode())
    # Test capture itself. A changed hash alone is too late for a fresh edit.
    with pytest.raises(ValueError, match="private data|line separator"):
        candidate.capture(m.repo, m.key, m.base)


def test_process_environment_scan_stops_before_test_or_contribution(managed):
    m = managed
    # A real proposal looked for orphan helpers by reading every process's
    # environment. Keep the example inert. No process inspection is needed.
    m.test.write_text(
        'def test_cleanup():\n    return process_tree.readable_processes(["environ"])\n'
    )
    with pytest.raises(ValueError, match="process environment"):
        candidate.capture(m.repo, m.key, m.base)


def test_unexpected_files_changes_and_links_cannot_pass_review(managed):
    m = managed
    for name, text in (
        ("src/gaia/bad.py", b"# fixture@example.invalid\n"),
        ("src/gaia/new.py", b"# C:\\Users\\Example\\notes.txt\n"),
        ("src/gaia/new.py", b"\0binary"),
        ("src/gaia/trace.log", b"private"),
        ("src/gaia/.env.py", b"private"),
        ("src/gaia/private.py", b"# Authorization: Basic abc1234\n"),
        ("src/gaia/user@example.invalid.py", b"private"),
        ("screen.png", b"image"),
        ("hub.txt", b"personal"),
    ):
        path = m.folder / name
        path.write_bytes(text)
        with pytest.raises(ValueError):
            candidate.current(m.repairs, m.key)
        path.unlink()
    outside = m.folder.parent / "private"
    outside.write_text("not in the checkout")
    link = m.folder / "src/gaia/link.py"
    link.hardlink_to(outside)
    with pytest.raises(ValueError, match="regular source"):
        candidate.current(m.repairs, m.key)
    link.unlink()
    m.test.write_text("def test_another(): pass\n")
    with pytest.raises(ValueError, match="changed"):
        candidate.current(m.repairs, m.key)
    git(m.folder, "add", "tests/unit/test_fixture.py")
    with pytest.raises(ValueError, match="staged"):
        candidate.current(m.repairs, m.key)


def test_reject_a_changed_branch_or_commit(managed):
    m = managed
    git(m.folder, "switch", "--detach", m.base)
    with pytest.raises(ValueError, match="history"):
        candidate.current(m.repairs, m.key)
    git(m.folder, "switch", "-c", "other")
    with pytest.raises(ValueError, match="history"):
        candidate.current(m.repairs, m.key)
    git(m.folder, "branch", "-m", "other-again")
    git(m.folder, "switch", "gaia/engineering-" + m.key)
    git(
        m.folder,
        "-c",
        "user.name=Fake",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--allow-empty",
        "-qm",
        "stray",
    )
    with pytest.raises(ValueError, match="history"):
        candidate.current(m.repairs, m.key)
    # Identical tree and correct branch, but the pinned base no longer matches.
    other = git(m.folder, "rev-parse", "HEAD")
    git(m.folder, "update-ref", "refs/gaia/bases/" + m.key, other)
    git(m.folder, "update-ref", "HEAD", m.base, other)
    with pytest.raises(ValueError, match="history"):
        candidate.current(m.repairs, m.key)


@pytest.fixture
def destination(managed, monkeypatch, tmp_path):
    m = managed
    sink = tmp_path / "sink.git"
    sink.mkdir()
    git(sink, "init", "--bare")
    # A GitHub fork already has the base; simulate this without touching the network.
    git(sink, "fetch", str(m.source), m.base + ":refs/heads/main")
    assert git(sink, "rev-parse", "refs/heads/main") == m.base
    state = SimpleNamespace(
        sink=sink, calls=[], pushed=[], owner="dev-example", freeze=False, rows=[]
    )
    actual = m.repo.git

    def route(*args, **kwargs):
        if "push" in args:
            state.pushed.append(args)
            assert args[-2] == "https://github.com/dev-example/gaia.git"
            return actual(*args[:-2], sink.as_uri(), args[-1], **kwargs)
        assert "fetch" not in args
        return actual(*args, **kwargs)

    monkeypatch.setattr(m.repo, "git", route)

    def github(*args, **kwargs):
        state.calls.append(args)
        if args[:2] == ("pr", "list"):
            return "[{}]" if state.freeze else "[]"
        if args[1] == "user":
            return json.dumps(dict(login=state.owner, id=42))
        if args[1] == f"repos/{state.owner}/gaia":
            return json.dumps(
                dict(
                    fork=True,
                    full_name=f"{state.owner}/gaia",
                    parent={"full_name": "amd/gaia"},
                    permissions={"push": True},
                    archived=False,
                )
            )
        if "compare" in args[1]:
            return "ahead"
        if "pulls?" in args[1]:
            return json.dumps(state.rows)
        assert args[:3] == ("pr", "create", "--draft")
        state.rows = [
            dict(
                html_url="https://github.com/amd/gaia/pull/123",
                state="open",
                head=dict(sha=git(sink, "rev-parse", "refs/heads/" + m.frozen.branch)),
            )
        ]
        if getattr(state, "lose_response", False):
            raise RuntimeError("response lost")
        return state.rows[0]["html_url"]

    monkeypatch.setattr(preflight, "github", github)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "private-real-name")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "private-address@example.invalid")
    m.repairs.save(
        m.repairs.get(m.key),
        status="verified",
        verified=m.frozen.tree,
        verification_version=checks.VERIFICATION_VERSION,
        checks=[dict(suite="pytest", status="passed", passed=1, failed=0)],
    )
    return state


@pytest.mark.parametrize(
    "count,unit,regression,expectation",
    [(1, "check", "test", "assertion"), (3, "checks", "tests", "assertions")],
)
def test_draft_summary_uses_the_count_for_each_noun(
    count, unit, regression, expectation
):
    record = dict(
        finding="source",
        checks=[
            dict(suite=suite, status="passed", passed=count, failed=0)
            for suite in ("build", "ui_regression")
        ],
        changed_expectations=count,
    )
    _, body = publication._description(record)
    assert body.splitlines()[-3:] == [
        f"- build passed {count} {unit}",
        f"- Reproduced {count} failing {regression} on the original source",
        f"- Existing expected values changed in {count} {expectation}. Review the intended behavior.",
    ]


@pytest.mark.parametrize(
    "field, value",
    [
        ("passed", True),
        ("failed", False),
        ("failed", 0.0),
        ("changed_expectations", True),
    ],
)
def test_draft_never_formats_non_integer_check_counts(field, value):
    check = dict(suite="pytest", status="passed", passed=1, failed=0)
    record = dict(finding="source", checks=[check], changed_expectations=0)
    if field in check:
        check[field] = value
    else:
        record[field] = value
    with pytest.raises(ValueError, match="Invalid verification record"):
        publication._description(record)


def test_public_metadata_describes_the_fixed_scenario_without_personal_context():
    record = dict(
        checks=[dict(suite="pytest", status="passed", passed=3, failed=0)],
        conversation="example-customer-2701",
        feedback="private test user's mailbox",
        error="test.person@example.invalid",
        summary="user-authored private context",
    )
    for item in Finding.catalog():
        record["finding"] = item.code
        title, body = publication._description(record)
        assert title.startswith("fix(gaia): ") and len(title) <= 72
        assert "Synthetic reproduction" in body
        assert "pytest passed 3 checks" in body
        assert not any(
            record[field] in title + body
            for field in ("conversation", "feedback", "error", "summary")
        )
    record["finding"] = "inbox/duplicate"
    title, body = publication._description(record)
    assert "duplicate results" in title and "urgent-first" in body
    record["finding"] = "mail-read/failed"
    _, body = publication._description(record)
    assert "missing synthetic message ID" in body and "three-message" not in body
    record["finding"] = "inbox/example-customer-2701"
    with pytest.raises(ValueError):
        publication._description(record)


@pytest.mark.parametrize("upgraded", [False, True])
def test_local_commit_and_single_draft_survive_lost_response(
    managed, destination, upgraded
):
    m, d = managed, destination

    def objects():
        return set(
            git(
                d.sink, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)"
            ).splitlines()
        )

    before = objects()
    review = publication.preview(m.repairs, m.key)
    assert (
        review["draft"] and review["email"] == "42+dev-example@users.noreply.github.com"
    )
    assert not d.pushed
    d.lose_response = True
    with pytest.raises(RuntimeError, match="response lost"):
        publication.publish(m.repairs, m.key, review["approval"])
    approval = review["approval"]
    if upgraded:
        # The v5 host did not include a verification version in the review
        # digest. A pending submission from it still has its old approval.
        legacy = {
            k: v
            for k, v in review.items()
            if k not in ("approval", "verification_version")
        }
        approval = hashlib.sha256(
            json.dumps(legacy, sort_keys=True).encode()
        ).hexdigest()
        assert approval != review["approval"]
        job = m.repairs.save(
            m.repairs.get(m.key), verification_version=5, approval=approval
        )
        assert publication.needs_reconciliation(job)
        d.owner = "different-login"
        with pytest.raises(PermissionError, match="account"):
            publication.reconcile(m.repairs, m.key)
        d.owner = "dev-example"
        result = publication.reconcile(m.repairs, m.key)
        assert len(d.pushed) == 1
    else:
        result = publication.publish(m.repairs, m.key, review["approval"])
    assert result["status"] == "published"
    assert result["pr"] == "https://github.com/amd/gaia/pull/123"
    assert publication.publish(m.repairs, m.key, approval) == result
    assert len([c for c in d.calls if c[:2] == ("pr", "create")]) == 1
    assert all(
        c[-1] == result["commit"] + ":refs/heads/" + m.frozen.branch for c in d.pushed
    )
    assert (
        git(d.sink, "rev-list", "--parents", "-n", "1", result["commit"])
        == result["commit"] + " " + m.base
    )
    assert git(d.sink, "rev-parse", result["commit"] + "^{tree}") == m.frozen.tree
    raw = git(d.sink, "cat-file", "commit", result["commit"])
    assert raw.count("dev-example <42+dev-example@users.noreply.github.com>") == 2
    assert "private-" not in str(d.calls) + raw
    assert "private-local-marker" not in git(d.sink, "show", result["commit"])
    # Inspect even unreferenced objects delivered to the Git destination.
    # Checking a diff alone would miss extra objects or commit metadata.
    kinds = []
    for oid in objects() - before:
        kind = git(d.sink, "cat-file", "-t", oid)
        kinds.append(kind)
        data = subprocess.run(
            ["git", "-C", str(d.sink), "cat-file", kind, oid],
            capture_output=True,
            check=True,
        ).stdout
        for marker in (b"private-", b"example.invalid", str(m.folder).encode()):
            assert marker not in data
    assert kinds.count("commit") == 1
    assert kinds.count("blob") == len(m.frozen.files)
    assert set(kinds) == {"tree", "commit", "blob"}
    assert git(d.sink, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/gaia/engineering-" + m.key,
        "refs/heads/main",
    ]


def test_reconcile_interrupted_v7_disclosure_after_reproduction_changed(
    managed, destination, monkeypatch
):
    m, d = managed, destination
    d.lose_response = True
    verified = m.repairs.get(m.key)
    with monkeypatch.context() as previous:
        previous.setattr(publication, "VERIFICATION_VERSION", 7)
        previous.setattr(checks, "VERIFICATION_VERSION", 7)
        previous.setitem(
            publication.MAIL_HTTP,
            "mail-read/disclosure",
            "Use a missing synthetic message ID.",
        )
        m.repairs.save(verified, finding="mail-read/disclosure", verification_version=7)
        old = publication.preview(m.repairs, m.key)
        assert "missing synthetic message ID" in old["body"]
        with pytest.raises(RuntimeError, match="response lost"):
            publication.publish(m.repairs, m.key, old["approval"])

    pending = m.repairs.get(m.key)
    assert "HTTP 404" in publication._description(pending)[1]
    assert publication.needs_reconciliation(pending)
    with pytest.raises(ValueError, match="verified"):
        publication.publish(m.repairs, m.key, old["approval"])
    result = publication.reconcile(m.repairs, m.key)
    assert result["status"] == "published" and result["commit"] == pending["commit"]
    assert len(d.pushed) == 1
    assert len([c for c in d.calls if c[:2] == ("pr", "create")]) == 1


def test_recover_an_upgraded_submission_with_no_draft(
    managed, destination, monkeypatch
):
    m, d = managed, destination
    # The original release grouped message and thread failures together.
    # The upgrade split the category, changing the default commit title.
    m.repairs.save(m.repairs.get(m.key), finding="mail-read/failed")
    monkeypatch.setattr(
        checks, "mail_privacy", lambda folder: checks.Check("mail_privacy", "passed", 1)
    )
    posted = publication._pull_request

    def offline(*args):
        raise RuntimeError("before creation")

    monkeypatch.setattr(publication, "_pull_request", offline)
    with monkeypatch.context() as previous:
        previous.setitem(
            AREAS, "mail-read", ("Reading a thread", AREAS["mail-read"][1])
        )
        original = publication.preview(m.repairs, m.key)
        assert original["title"].endswith("Reading a thread")
        with pytest.raises(RuntimeError, match="before creation"):
            publication.publish(m.repairs, m.key, original["approval"])
    pending = m.repairs.get(m.key)
    assert pending["status"] == "publishing" and len(d.pushed) == 1 and not d.rows
    with pytest.raises(ValueError):
        publication.reconcile(m.repairs, m.key)
    version = checks.VERIFICATION_VERSION + 1
    monkeypatch.setattr(publication, "VERIFICATION_VERSION", version)
    monkeypatch.setattr(checks, "VERIFICATION_VERSION", version)
    assert publication.needs_reconciliation(pending)
    with pytest.raises(ValueError):
        publication.publish(m.repairs, m.key, original["approval"])
    d.rows = [dict(head=dict(sha="e" * 40), state="open")]
    with pytest.raises(RuntimeError, match="does not match"):
        publication.reconcile(m.repairs, m.key)
    assert m.repairs.get(m.key) == pending
    d.rows = []
    job = publication.reconcile(m.repairs, m.key)
    assert job["status"] == "edited" and not job["verified"] and "approval" not in job
    assert job["commit"] == pending["commit"] and len(d.pushed) == 1
    with pytest.raises(ValueError, match="verified"):
        publication.preview(m.repairs, m.key)
    checked = checks.verify(m.repairs, m.key, m.frozen.tree)
    assert checked["status"] == "verified"
    with pytest.raises(PermissionError):
        publication.publish(m.repairs, m.key, original["approval"])
    assert not d.rows and len(d.pushed) == 1
    review = publication.preview(m.repairs, m.key)
    assert review["approval"] != original["approval"]
    assert review["title"] == original["title"]
    monkeypatch.setattr(publication, "_pull_request", posted)
    result = publication.publish(m.repairs, m.key, review["approval"])
    assert result["status"] == "published" and result["commit"] == pending["commit"]
    assert len(d.rows) == 1 and len({args[-1] for args in d.pushed}) == 1


@pytest.mark.parametrize("rows", [None, {}, [None], [{"head": {}}], [{}, {}]])
def test_recovery_never_treats_an_unconfirmed_response_as_no_pr(monkeypatch, rows):
    monkeypatch.setattr(preflight, "github", lambda *args: json.dumps(rows))
    with pytest.raises(RuntimeError):
        publication._existing("dev-example:branch", "a" * 40, include_closed=True)


def test_changes_to_review_identity_freeze_or_policy_block_publication(
    managed, destination, monkeypatch
):
    m, d = managed, destination
    approval = publication.preview(m.repairs, m.key)["approval"]
    with pytest.raises(PermissionError):
        publication.publish(m.repairs, m.key, "untrusted")
    d.owner = "another-account"
    with pytest.raises(PermissionError):
        publication.publish(m.repairs, m.key, approval)
    d.owner = "dev-example"
    d.freeze = True
    with pytest.raises(RuntimeError, match="freeze"):
        publication.publish(m.repairs, m.key, approval)
    d.freeze = False
    m.test.write_text("def test_changed(): pass\n")
    with pytest.raises(ValueError, match="changed"):
        publication.publish(m.repairs, m.key, approval)
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
    with pytest.raises(PermissionError):
        publication.publish(m.repairs, m.key, approval)
    assert not d.pushed
