# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The staging both eval workflows use before running gaia_* categories."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("user_terminal")

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "stage_eval_env", REPO_ROOT / "tests" / "fixtures" / "gaia" / "stage_eval_env.py"
)
stage_eval_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stage_eval_env)


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    # One staging for the whole file: each takes ~30 s on the Windows runner.
    home = tmp_path_factory.mktemp("home")
    stale = home / "gaia-eval" / "stale.txt"
    stale.parent.mkdir()
    stale.write_text("left from an earlier run")
    # Never the checkout's fixture_hub/_prepared: xdist workers would share it.
    # Module scope runs before the function-scoped user_terminal fixture.
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("GAIA_AGENT_CHILD", raising=False)
        skills_root = stage_eval_env.stage(home, hub_out=home / "fixture-hub")
    return home, skills_root


def test_home_is_required():
    with pytest.raises(SystemExit):
        stage_eval_env.main([])


def test_missing_home_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="not a directory"):
        stage_eval_env.stage(tmp_path / "nope")


def _skill_files(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


@pytest.mark.parametrize("name", sorted(stage_eval_env.NOT_PRE_INSTALLED))
def test_fixture_hub_copy_matches_the_shipped_skill(name):
    # The eval installs these from the fixture hub, so an edit to only the
    # hub/skills copy never reaches the scenarios that score it.
    shipped = REPO_ROOT / "hub" / "skills" / name
    fixture = REPO_ROOT / "tests" / "fixtures" / "gaia" / "fixture_hub" / "sources"
    fixture = fixture / name
    assert shipped.is_dir() and fixture.is_dir()
    drift = f"{fixture} has drifted from {shipped}; apply the same edit to both"
    assert _skill_files(fixture) == _skill_files(shipped), drift


def test_stages_fixtures_skills_and_a_trusted_fixture_hub(staged):
    home, skills_root = staged
    stale = home / "gaia-eval" / "stale.txt"
    staged = home / "gaia-eval"
    assert (staged / "csv" / "sales.csv").is_file()
    assert (staged / "mini_repo" / "tempkeeper" / "convert.py").is_file()
    assert (staged / "media" / "bakery_sign.png").is_file()
    assert (staged / "capture" / "word-count" / "SKILL.md").is_file()
    assert (staged / "documents" / "meeting_notes_q3.txt").is_file()
    assert not stale.exists(), "an earlier staging must be replaced, not merged"

    assert skills_root == home / ".gaia" / "skills"
    hub_skills = {
        p.name for p in (REPO_ROOT / "hub" / "skills").iterdir() if p.is_dir()
    }
    installed = {p.name for p in skills_root.iterdir() if p.is_dir()}
    assert hub_skills - stage_eval_env.NOT_PRE_INSTALLED <= installed
    assert not stage_eval_env.NOT_PRE_INSTALLED & installed
    assert (skills_root / "trusted-keys.json").is_file()
    assert (home / "fixture-hub" / "index.json").is_file()

    # The git workspaces are built into the staged copy, never the checkout.
    assert (staged / "tiers_resilience" / "journal" / ".git").is_dir()
    assert any((staged / "tiers_git_code").glob("*/.git"))


def test_nothing_that_holds_an_answer_is_staged(staged):
    """The backend runs from the staged folder, so the agent can read all of it."""
    staged = staged[0] / "gaia-eval"

    names = {p.name for p in staged.rglob("*")}
    assert "ground_truth.json" not in names
    assert not {n for n in names if n.startswith("_gen_")}
    assert not {"build_fixtures.py", "fake_gh_auth.json"} & names
    for harness in ("fake_gh", "email", "fixture_hub", "web", "rss", "mcp_stub"):
        assert not (staged / harness).exists(), harness
    assert not list(staged.glob("*.py")) and not list(staged.glob("*.json"))
    assert not (staged / "README.md").exists()


def test_staged_fake_gh_answers_ahead_of_any_real_gh(staged):
    bin_dir = staged[0] / ".gaia-eval-bin"
    path = os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])

    name = "gh.exe" if sys.platform == "win32" else "gh"
    launcher = bin_dir / name
    assert shutil.which(name, path=path) == str(launcher)
    # On Windows CreateProcess resolves the executable before it applies the
    # child's PATH. Launch the exact fixture selected above.
    proc = subprocess.run(
        [str(launcher) if sys.platform == "win32" else name, "--version"],
        env={**os.environ, "PATH": path},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "gaia eval fixture" in proc.stdout


def test_on_windows_the_fake_gh_gets_an_exe_launcher(tmp_path, monkeypatch):
    """CreateProcess resolves only gh.exe, so a .cmd shim alone loses to real gh."""
    from gaia.eval.bench import ghstub

    built = []

    def fake_launcher(python, script):
        built.append(Path(script))
        return b"MZ-launcher"

    monkeypatch.setattr(ghstub, "_exe_launcher", fake_launcher)
    monkeypatch.setattr(stage_eval_env.sys, "platform", "win32")
    bin_dir = stage_eval_env.install_fake_gh(tmp_path)

    assert bin_dir == tmp_path / ".gaia-eval-bin"
    assert (bin_dir / "gh.exe").read_bytes() == b"MZ-launcher"
    assert built == [stage_eval_env.HERE / "fake_gh" / "gh.py"]


def test_restaging_clears_read_only_files_and_built_repositories(staged):
    # The builders write objects read-only; a second staging must still clear them.
    home = staged[0]
    locked = home / "gaia-eval" / "locked.txt"
    locked.write_text("x")
    locked.chmod(0o444)
    journal_git = home / "gaia-eval" / "tiers_resilience" / "journal" / ".git"
    marker = journal_git / "left-from-the-first-staging"
    marker.write_text("x")

    stage_eval_env.stage(home, hub_out=home / "fixture-hub")

    assert not locked.exists()
    assert journal_git.is_dir() and not marker.exists()
    assert (home / "gaia-eval" / "csv" / "sales.csv").is_file()


def test_skills_and_trust_go_to_an_isolated_gaia_home(tmp_path):
    """Under GAIA_HOME the agent reads skills from <gaia-home>/skills, not ~/.gaia."""
    home = tmp_path / "home"
    home.mkdir()
    gaia_home = tmp_path / "gaia-home"

    skills_root = stage_eval_env.stage(home, gaia_home, hub_out=tmp_path / "hub")

    assert skills_root == gaia_home / "skills"
    assert (skills_root / "trusted-keys.json").is_file()
    assert not (home / ".gaia").exists(), "nothing may land in the real ~/.gaia"
    assert (home / "gaia-eval" / "csv" / "sales.csv").is_file()
