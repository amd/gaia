# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia engineering fix`: a worktree from the running commit, and one coder run in it."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from gaia.engineering import coder

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

DEEPSEEK = "fireworks.deepseek-v4p1-flash-1214"
FAST = "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _private_config(monkeypatch, tmp_path):
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("GAIA_PRIVATE_TOKEN", "private-value")
    monkeypatch.setenv("GH_TOKEN", "private-value")
    monkeypatch.setenv("GAIA_BASE_URL", "private-value")
    monkeypatch.setattr(coder.preflight, "repair_binary", lambda: Path("/bin/gaiacpp"))
    monkeypatch.setattr(coder.preflight, "fireworks_key", lambda: "fireworks-test")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "gaia"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "app.py").write_text("VALUE = 1\n")
    _git(path, "add", "-A")
    _git(
        path,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    return path


class FakeCoder:
    """Stands in for the coder process: records the call, edits the worktree."""

    def __init__(self, returncode=0, stdout=None, raises=None):
        self.calls = []
        self.returncode = returncode
        self.stdout = stdout
        self.raises = raises

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.raises is not None:
            raise self.raises
        worktree = Path(kwargs["cwd"])
        (worktree / "app.py").write_text("VALUE = 2\n")
        (worktree / "test_app.py").write_text("def test_value(): pass\n")
        stdout = self.stdout
        if stdout is None:
            stdout = json.dumps(
                {
                    "type": "result",
                    "result": "Fixed VALUE.",
                    "model": argv[argv.index("--model") + 1],
                    "status": "success",
                    "is_error": False,
                }
            )
        return subprocess.CompletedProcess(argv, self.returncode, stdout, "")


def test_coder_metrics_only_keep_known_counts():
    record = dict(
        status="success",
        model=coder.NATIVE_MODEL,
        result="ok",
        is_error=False,
        cached_tokens=123,
        peak_context_tokens=456,
        tool_calls=[
            dict(name="file_read", wall_s=0.002, args="private-001"),
            dict(name="file_read", args="private-002"),
            dict(name="file_write", args="private-003"),
            dict(name="private-004"),
            None,
        ],
    )
    result = coder.FixResult("", "", "", coder.GAIA, "fireworks." + FAST, 0)
    coder._read_result(result, subprocess.CompletedProcess([], 0, json.dumps(record)))
    assert (result.cached_tokens, result.peak_context_tokens) == (123, 456)
    assert result.tool_counts == {"file_read": 2, "file_write": 1}
    assert result.tool_seconds == {"file_read": 0.002, "file_write": 0.0}
    record.update(is_error=True, error_kind="private-failure", llm_retries=3)
    coder._read_result(result, subprocess.CompletedProcess([], 1, json.dumps(record)))
    assert result.failure_kind == "task_failed"
    assert result.llm_retries == 3
    assert "private" not in repr(result)


def test_the_fix_runs_in_its_own_worktree_at_the_running_commit(repo, tmp_path):
    run = FakeCoder()
    result = coder.start_fix(
        "The value is wrong: it should be 2.",
        repo=repo,
        worktrees_dir=tmp_path / "fixes",
        runner=run,
    )
    worktree = Path(result.worktree)
    assert worktree.parent == (tmp_path / "fixes").resolve()
    assert re.fullmatch("[0-9a-f]{32}", worktree.name)
    assert result.base_commit == _git(repo, "rev-parse", "HEAD")
    assert _git(worktree, "symbolic-ref", "--short", "HEAD") == result.branch
    assert result.branch == "gaia/fix-" + worktree.name
    assert result.changed_files == ["app.py", "test_app.py"]
    assert result.answer == "Fixed VALUE."
    # The checkout the user runs from is untouched.
    assert (repo / "app.py").read_text() == "VALUE = 1\n"
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "symbolic-ref", "--short", "HEAD") == "main"


def test_multi_file_repairs_have_room_to_finish_within_the_same_time_limit():
    from gaia.engineering.findings import Finding

    repeated = "Inspect src/gaia/developer_mode.py and src/gaia/developer_mode.py"
    task = Finding("mail-thread", "disclosure").task()
    for scope, steps in [(task, "48"), (repeated, "36"), ("short task", "36")]:
        flags, _ = coder.coder_command(coder.GAIA, coder.brief(scope), None, 180)
        assert flags[flags.index("--max-steps") + 1] == steps
        assert flags[flags.index("--time-limit") + 1] == "180"


def test_gaia_is_asked_headless_on_deepseek_inside_the_worktree(repo, tmp_path):
    run = FakeCoder()
    result = coder.start_fix(
        "The value is wrong.", repo=repo, worktrees_dir=tmp_path / "f", runner=run
    )
    ((argv, kwargs),) = run.calls
    assert kwargs["cwd"] == result.worktree
    flags = argv[argv.index("-p") :]
    assert flags[:4] == ["-p", "--repair-worktree", "--provider", "fireworks"]
    assert flags[4:6] == ["--model", FAST]
    assert flags[6:8] == ["--output-format", "json"]
    assert "The value is wrong." in kwargs["input"]
    assert result.worktree not in kwargs["input"]
    assert "The value" not in str(argv)
    assert "--full-access" not in flags
    assert flags[flags.index("--effort") + 1] == "low"
    assert flags[flags.index("--time-limit") + 1] == "1800"
    assert kwargs["env"]["GAIA_DEVELOPER_MODE"] == "1"
    assert kwargs["env"]["FIREWORKS_API_KEY"] == "fireworks-test"
    assert not Path(kwargs["env"]["HOME"]).exists()
    assert "private-value" not in kwargs["env"].values()
    assert kwargs["timeout"] == 1815
    assert (result.coder, result.model) == ("gaia", "fireworks." + FAST)


@pytest.mark.parametrize(
    "configured",
    [DEEPSEEK, "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214"],
)
def test_explicit_standard_route_is_respected_and_a_different_route_is_refused(
    repo, tmp_path, configured
):
    run = FakeCoder()
    result = coder.start_fix(
        "Fix the synthetic regression",
        repo=repo,
        worktrees_dir=tmp_path / "f",
        model=configured,
        runner=run,
    )
    ((argv, _),) = run.calls
    assert (
        argv[argv.index("--model") + 1]
        == "accounts/fireworks/models/deepseek-v4p1-flash-1214"
    )
    assert result.exit_code == 0 and result.model == configured
    wrong = json.dumps(
        dict(status="success", result="done", is_error=False, model=FAST)
    )
    coder._read_result(result, subprocess.CompletedProcess([], 0, wrong))
    assert result.exit_code != 0


def test_gaia_refuses_a_model_outside_the_developer_gate(repo, tmp_path):
    run = FakeCoder()
    with pytest.raises(coder.CoderError, match="only on DeepSeek on Fireworks"):
        coder.start_fix(
            "x is wrong",
            model="Gemma-4-E4B-it-GGUF",
            repo=repo,
            worktrees_dir=tmp_path / "f",
            runner=run,
        )
    assert run.calls == []
    # Refused before anything was made.
    assert not (tmp_path / "f").exists()
    assert _git(repo, "branch", "--list", "gaia/fix-*") == ""


def test_claude_code_is_run_with_claude_p(repo, tmp_path, monkeypatch):
    real_which = shutil.which
    monkeypatch.setattr(
        coder.shutil,
        "which",
        lambda name: "/opt/bin/claude" if name == "claude" else real_which(name),
    )
    run = FakeCoder()
    result = coder.start_fix(
        "x is wrong",
        coder="claude-code",
        repo=repo,
        worktrees_dir=tmp_path / "f",
        runner=run,
    )
    ((argv, kwargs),) = run.calls
    assert argv[:2] == ["/opt/bin/claude", "-p"]
    assert argv[3:5] == ["--model", "claude-opus-5-5"]
    assert argv[5:7] == ["--output-format", "json"]
    assert "--restricted" in argv and "--strict-mcp-config" in argv
    assert argv[argv.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep"
    assert "--dangerously-skip-permissions" not in argv
    assert kwargs["cwd"] == result.worktree
    assert result.coder == "claude-code"


def test_with_no_coder_named_the_saved_one_does_the_work(repo, tmp_path, monkeypatch):
    from gaia.config import GaiaConfig

    GaiaConfig.save_key("developer_coder", "claude-code")
    real_which = shutil.which
    monkeypatch.setattr(
        coder.shutil,
        "which",
        lambda name: "/bin/claude" if name == "claude" else real_which(name),
    )
    run = FakeCoder()
    result = coder.start_fix(
        "The value is wrong.", repo=repo, worktrees_dir=tmp_path / "f", runner=run
    )
    assert result.coder == "claude-code"
    assert run.calls[0][0][0] == "/bin/claude"


def test_a_saved_coder_gaia_cannot_run_is_refused(repo, tmp_path):
    (tmp_path / "config.json").write_text('{"developer_coder": "cursor"}')
    with pytest.raises(coder.CoderError, match="developer_coder"):
        coder.start_fix("x", repo=repo, worktrees_dir=tmp_path / "f")
    assert not (tmp_path / "f").exists()


def test_a_missing_claude_cli_says_how_to_get_it(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(
        coder.shutil, "which", lambda name: None if name == "claude" else "/usr/bin/git"
    )
    with pytest.raises(coder.CoderError, match="`claude`. is not on PATH"):
        coder.start_fix(
            "x", coder="claude-code", repo=repo, worktrees_dir=tmp_path / "f"
        )


def test_a_coder_that_runs_out_of_time_still_reports_its_changes(repo, tmp_path):
    run = FakeCoder(raises=subprocess.TimeoutExpired("gaia", 10))
    result = coder.start_fix(
        "x is wrong", repo=repo, worktrees_dir=tmp_path / "f", runner=run
    )
    assert result.timed_out and result.exit_code == 1
    assert result.changed_files == []
    assert "time limit reached" in "\n".join(coder.describe(result))


def test_a_failed_coder_is_reported_as_failed(repo, tmp_path):
    run = FakeCoder(returncode=1, stdout="the model backend is unreachable")
    result = coder.start_fix(
        "x is wrong", repo=repo, worktrees_dir=tmp_path / "f", runner=run
    )
    assert result.exit_code == 1
    assert "did not return a result" in result.answer
    assert "did not finish cleanly (exit 1)" in "\n".join(coder.describe(result))


def test_an_empty_problem_and_an_unknown_coder_are_refused(repo, tmp_path):
    with pytest.raises(coder.CoderError, match="description is empty"):
        coder.start_fix("  ", repo=repo, worktrees_dir=tmp_path / "f")
    with pytest.raises(coder.CoderError, match="Unknown coder") as caught:
        coder.start_fix("x", coder="cursor", repo=repo, worktrees_dir=tmp_path / "f")
    assert "cursor" not in str(caught.value)


def test_status_uses_the_same_git_policy_as_the_source_cache(
    repo, tmp_path, monkeypatch
):
    config = tmp_path / "personal-settings"
    config.write_text("[user]\n\tname = private-marker\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    assert coder._git(repo, "rev-parse", "HEAD") == coder.Repository(repo).git(
        "-C", str(repo), "rev-parse", "HEAD"
    )
    assert "private-marker" not in coder._git(repo, "config", "--list")


def test_a_worktree_inside_the_checkout_is_refused(repo):
    with pytest.raises(coder.CoderError, match="inside the checkout"):
        coder.start_fix("x is wrong", repo=repo, worktrees_dir=repo / "fixes")


def test_a_folder_that_is_not_a_checkout_is_refused(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(coder.CoderError, match="git rev-parse --show-toplevel failed"):
        coder.start_fix("x is wrong", repo=plain, worktrees_dir=tmp_path / "f")


def test_the_summary_says_nothing_was_applied(repo, tmp_path):
    result = coder.start_fix(
        "x is wrong", repo=repo, worktrees_dir=tmp_path / "f", runner=FakeCoder()
    )
    text = "\n".join(coder.describe(result))
    assert f"Fix branch {result.branch} is in {result.worktree}" in text
    assert "Changed 2 file(s):" in text and "  app.py" in text
    assert "GAIA applied nothing to the copy you are running" in text
    assert "though it was told not to" not in text


def test_a_coder_that_commits_is_still_seen_and_called_out(repo, tmp_path):
    def committing(argv, **kwargs):
        worktree = Path(kwargs["cwd"])
        (worktree / "app.py").write_text("VALUE = 2\n")
        _git(worktree, "add", "-A")
        _git(
            worktree,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fix",
        )
        return subprocess.CompletedProcess(argv, 0, '{"result": "done"}', "")

    result = coder.start_fix(
        "x is wrong", repo=repo, worktrees_dir=tmp_path / "f", runner=committing
    )
    assert result.changed_files == ["app.py"]
    assert result.committed and result.exit_code
    assert "though it was told not to" in "\n".join(coder.describe(result))


def test_a_time_limit_must_be_positive(repo, tmp_path):
    with pytest.raises(coder.CoderError, match="positive number of seconds"):
        coder.start_fix(
            "x is wrong", repo=repo, worktrees_dir=tmp_path / "f", time_limit_s=0
        )


def test_the_command_needs_developer_mode(repo, tmp_path, monkeypatch):
    import argparse

    from gaia.engineering import cli

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="action"))
    args = parser.parse_args(["engineering", "fix", "x is wrong", "--repo", str(repo)])
    # No --coder: the one saved on the Developer screen decides.
    assert (args.coder, args.time_limit) == (None, 1800)
    with pytest.raises(PermissionError, match="needs developer mode"):
        cli.run(args)


def test_local_only_refuses_claude_code_before_a_worktree_is_made(
    repo, tmp_path, monkeypatch
):
    monkeypatch.setattr("gaia.engineering.coder.shutil.which", lambda n: f"/bin/{n}")
    monkeypatch.setattr("gaia.llm.local_only.cloud_blocked", lambda: True)
    with pytest.raises(coder.CoderError, match="Local only is on"):
        coder.start_fix(
            "x", coder="claude-code", repo=repo, worktrees_dir=tmp_path / "f"
        )
    assert not (tmp_path / "f").exists()


def test_self_test_repairs_the_scanned_revision_after_an_upstream_update(
    tmp_path, repo, monkeypatch
):
    from gaia.engineering.service import EngineeringService

    service = EngineeringService(tmp_path / "profile", developer_mode=True)
    cache = service.repository
    cache.remote = repo.as_uri()
    scanned = cache.ensure_clone()["head"]
    (repo / "later.py").write_text("VALUE = 3\n")
    _git(repo, "add", "later.py")
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "concurrent update",
    )
    # Another job can refresh the shared cache during the self-test.
    current = cache.ensure_clone()["head"]
    assert current != scanned
    monkeypatch.setattr(cache, "ensure_clone", lambda: pytest.fail("fetched twice"))
    run = FakeCoder()
    result = coder.start_fix(
        "Synthetic example", service=service, runner=run, expected_base=scanned
    )
    assert result.base_commit == scanned
    assert not (Path(result.worktree) / "later.py").exists()
    assert _git(cache.repo, "rev-parse", "refs/gaia/upstream") == current
    # An unpublished commit in the same cache is not a self-test base.
    local = _git(
        cache.repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit-tree",
        current + "^{tree}",
        "-p",
        current,
        "-m",
        "local",
    )
    for invalid in [local, "refs/gaia/upstream", "", "0" * 40]:
        with pytest.raises(coder.CoderError, match="self-test"):
            coder.start_fix(
                "Synthetic example", service=service, runner=run, expected_base=invalid
            )
    assert len(run.calls) == 1


def test_managed_repairs_share_only_the_cache_and_do_not_reuse_paths(
    tmp_path, repo, monkeypatch
):
    from gaia.engineering.service import EngineeringService

    service = EngineeringService(tmp_path / "profile", developer_mode=True)
    service.repository.remote = repo.as_uri()
    monkeypatch.setattr(
        coder, "running_checkout", lambda: pytest.fail("inspected user's install")
    )
    a, b = [
        coder.start_fix("Synthetic example", service=service, runner=FakeCoder())
        for _ in range(2)
    ]
    assert a.fix_id and b.fix_id and a.fix_id != b.fix_id
    assert Path(a.worktree) == service.repository.root / "worktrees" / a.fix_id
    assert a.branch == "gaia/engineering-" + a.fix_id
    assert a.base_commit == b.base_commit == _git(repo, "rev-parse", "HEAD")
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(Path(b.worktree), "rev-parse", "--is-shallow-repository") == "true"


def test_worker_gates_before_creating_any_files(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
    with pytest.raises(PermissionError):
        coder.start_fix(
            "test", explicit=True, repo=repo, worktrees_dir=tmp_path / "not-made"
        )
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setattr("gaia.llm.local_only.cloud_blocked", lambda: True)
    with pytest.raises(coder.CoderError, match="Local only"):
        coder.start_fix("test", repo=repo, worktrees_dir=tmp_path / "not-made")
    assert not (tmp_path / "not-made").exists()


@pytest.mark.parametrize(
    "stdout",
    [
        "not a record",
        '{"is_error":true,"result":"fixed"}',
        '{"status":"success","result":"done"}',
    ],
)
def test_worker_cannot_claim_success_without_a_native_result(repo, tmp_path, stdout):
    result = coder.start_fix(
        "test",
        repo=repo,
        worktrees_dir=tmp_path / "edits",
        runner=FakeCoder(stdout=stdout),
    )
    assert result.exit_code == 1


def test_worker_cannot_claim_success_without_an_edit(repo, tmp_path):
    def no_edit(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                dict(
                    result="fixed",
                    model=coder.NATIVE_MODEL,
                    status="success",
                    is_error=False,
                )
            ),
            "",
        )

    result = coder.start_fix(
        "test", repo=repo, worktrees_dir=tmp_path / "edits", runner=no_edit
    )
    assert result.exit_code == 1 and not result.changed_files
