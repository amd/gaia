# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every generator with a ``--check`` flag is in ``util/check_generated.py``'s list.

A generator that is checked only in its own workflow behind a ``paths:`` filter,
or only in a unit test the coverage map may not select, can ship stale output
(#10917). ``generated_files.yml`` runs the one list on every PR; this test keeps
the list complete.
"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_generated  # noqa: E402  pylint: disable=wrong-import-position

# Where the repo keeps scripts that write committed files.
GENERATOR_GLOBS = (
    "util/*.py",
    "hub/agents/*/python/packaging/*.py",
    "hub/agents/*/python/*/export_*.py",
    "src/gaia/ui/export_*.py",
    "src/gaia/apps/*/scripts/*.mjs",
    "installer/version/*.mjs",
)


def _tracked(glob: str):
    out = subprocess.run(
        ["git", "ls-files", "--", glob],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def _scripts_with_a_check_flag():
    found = []
    for glob in GENERATOR_GLOBS:
        for rel in _tracked(glob):
            if rel == "util/check_generated.py":
                continue  # the checker itself, which only runs the others
            text = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")
            if '"--check"' in text or "'--check'" in text:
                found.append(rel)
    return sorted(found)


def test_every_check_flag_is_a_registered_generator_or_explained():
    registered = {g.script for g in check_generated.GENERATORS}
    missing = [
        rel
        for rel in _scripts_with_a_check_flag()
        if rel not in registered and rel not in check_generated.NOT_GENERATORS
    ]
    assert not missing, (
        f"{missing} take --check but are not in util/check_generated.py. Add a "
        "Generator row (so generated_files.yml checks their output on every PR), "
        "or a NOT_GENERATORS entry with the reason."
    )


def test_registered_scripts_exist_and_names_are_unique():
    names = [g.name for g in check_generated.GENERATORS]
    assert len(names) == len(set(names))
    for gen in check_generated.GENERATORS:
        assert (REPO_ROOT / gen.script).is_file(), gen.script
        assert gen.fix, f"{gen.name} needs a fix command for the failure message"


def test_an_explained_exclusion_still_exists():
    for rel in check_generated.NOT_GENERATORS:
        assert (
            REPO_ROOT / rel
        ).is_file(), f"{rel} is gone; drop it from NOT_GENERATORS"


def test_a_stale_row_names_its_fix(monkeypatch, capsys):
    bad = check_generated.Generator(
        "demo", "util/demo.py", "python util/demo.py", lambda: (False, "x is stale")
    )
    monkeypatch.setattr(check_generated, "GENERATORS", [bad])
    assert check_generated.main([]) == 1
    out = capsys.readouterr().out
    assert "x is stale" in out
    assert "python util/demo.py" in out


def test_a_tool_that_is_not_installed_is_a_failure_not_a_skip():
    gen = check_generated.Generator(
        "demo", "x", "fix", ["no-such-tool-gaia", "--check"]
    )
    ok, detail = check_generated.run(gen)
    assert not ok
    assert "not installed" in detail


@pytest.mark.parametrize("name", ["cpp-doc-tables", "app-help", "harness-catalog"])
def test_the_committed_outputs_are_current(name):
    """The cheapest rows run here too, so a PR that forgets to regenerate fails the unit lane as well."""
    gen = next(g for g in check_generated.GENERATORS if g.name == name)
    ok, detail = check_generated.run(gen)
    assert ok, f"{name}: {detail}\nfix: {gen.fix}"
