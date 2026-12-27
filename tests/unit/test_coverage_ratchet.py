# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The per-area coverage summary, ratchet and diff-coverage scripts."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "util"))

import coverage_areas as ca  # noqa: E402
import coverage_ratchet as cr  # noqa: E402
import diff_coverage as dc  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


# --- areas -----------------------------------------------------------------


@pytest.mark.parametrize(
    "path, area",
    [
        ("src/gaia/agents/base/agent.py", "src/gaia/agents"),
        ("./src/gaia/ui/server.py", "src/gaia/ui"),
        ("src/gaia/llm/lemonade_client.py", "src/gaia/llm"),
        ("src/gaia/installer/init_command.py", "src/gaia/installer"),
        ("src/gaia/rag/sdk.py", "src/gaia/rag"),
        ("src/gaia/cli.py", "src/gaia/other"),
        ("src/gaia/daemon/broker.py", "src/gaia/other"),
        # A module named like an area package is not that package.
        ("src/gaia/ui.py", "src/gaia/other"),
        ("hub/agents/gaia/python/gaiapy/agent.py", "hub/agents/gaia/python"),
        ("hub/agents/gaia/npm/index.js", None),
        ("src/gaia/apps/webui/src/components/ChatView.tsx", "webui/renderer"),
        ("src/gaia/apps/webui/main.cjs", "webui/electron"),
        ("src/gaia/apps/webui/services/port-manager.cjs", "webui/electron"),
        ("tui/internal/ui/root/model.go", "tui/internal/ui"),
        ("tui/internal/lemonade/client.go", "tui/other"),
        ("tui/third_party/textarea/textarea.go", None),
        ("workers/some-worker/src/index.ts", "workers"),
        ("tests/unit/test_x.py", None),
        ("src\\gaia\\llm\\x.py", "src/gaia/llm"),
    ],
)
def test_area_for(path, area):
    assert ca.area_for(path) == area


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_cobertura_with_two_sources_resolves_each_file(tmp_path):
    _write(tmp_path / "src/gaia/llm/a.py", "x = 1\n")
    _write(tmp_path / "hub/agents/gaia/python/gaiapy/b.py", "y = 2\n")
    xml = _write(
        tmp_path / "coverage.xml",
        f"""<?xml version="1.0" ?>
<coverage><sources>
  <source>{tmp_path / 'src/gaia'}</source>
  <source>{tmp_path / 'hub/agents/gaia/python'}</source>
</sources><packages><package><classes>
  <class filename="llm/a.py"><lines>
    <line number="1" hits="3"/><line number="2" hits="0"/><line number="3" hits="1"/>
  </lines></class>
  <class filename="gaiapy/b.py"><lines>
    <line number="1" hits="0"/><line number="2" hits="0"/>
  </lines></class>
</classes></package></packages></coverage>""",
    )
    files = ca.read_cobertura(xml, tmp_path)
    assert files == {
        "src/gaia/llm/a.py": {1: 3, 2: 0, 3: 1},
        "hub/agents/gaia/python/gaiapy/b.py": {1: 0, 2: 0},
    }
    assert ca.summarize("python", files) == [
        {"lang": "python", "area": "hub/agents/gaia/python", "lines": 2, "covered": 0},
        {"lang": "python", "area": "src/gaia/llm", "lines": 3, "covered": 2},
    ]


def test_cobertura_file_in_no_source_fails_loudly(tmp_path):
    xml = _write(
        tmp_path / "coverage.xml",
        f"""<coverage><sources><source>{tmp_path / 'a'}</source><source>{tmp_path / 'b'}</source></sources>
<packages><package><classes><class filename="ghost.py"><lines><line number="1" hits="1"/></lines></class>
</classes></package></packages></coverage>""",
    )
    with pytest.raises(ValueError, match="cannot tell which <source>"):
        ca.read_cobertura(xml, tmp_path)


def test_cobertura_garbage_fails_loudly(tmp_path):
    with pytest.raises(ValueError, match="not valid Cobertura"):
        ca.read_cobertura(_write(tmp_path / "c.xml", "<coverage"), tmp_path)


def test_lcov_relative_and_absolute_paths(tmp_path):
    base = tmp_path / "src/gaia/apps/webui"
    abs_main = tmp_path / "src/gaia/apps/webui/main.cjs"
    lcov = _write(
        base / "coverage/lcov.info",
        "TN:\nSF:src/App.tsx\nDA:1,1\nDA:2,0\nDA:2,4\nDA:3,0\nLF:3\nLH:2\nend_of_record\n"
        f"SF:{abs_main}\nDA:10,0\nend_of_record\n"
        # Totals without DA lines still count.
        "SF:services/x.cjs\nLF:4\nLH:1\nend_of_record\n"
        # Outside the repository: skipped, not counted.
        "SF:/elsewhere/node_modules/y.js\nDA:1,1\nend_of_record\n",
    )
    files = ca.read_lcov(lcov, tmp_path, base)
    entries = ca.summarize("vitest", files)
    assert entries == [
        {"lang": "vitest", "area": "webui/electron", "lines": 5, "covered": 1},
        {"lang": "vitest", "area": "webui/renderer", "lines": 3, "covered": 2},
    ]


def test_go_profile_merges_blocks_from_every_test_binary(tmp_path):
    prof = _write(
        tmp_path / "coverage.out",
        "mode: atomic\n"
        "github.com/amd/gaia/tui/internal/ui/root/m.go:1.1,3.2 2 0\n"
        "github.com/amd/gaia/tui/internal/ui/root/m.go:5.1,6.2 3 0\n"
        # The same block from another test binary, which ran it.
        "github.com/amd/gaia/tui/internal/ui/root/m.go:1.1,3.2 2 7\n"
        "github.com/amd/gaia/tui/cmd/gaia/main.go:1.1,2.2 4 1\n",
    )
    entries = ca.summarize("go", ca.read_go(prof), statements=True)
    assert entries == [
        {"lang": "go", "area": "tui/internal/ui", "lines": 5, "covered": 2},
        {"lang": "go", "area": "tui/other", "lines": 4, "covered": 4},
    ]


def test_go_profile_without_mode_line_fails(tmp_path):
    with pytest.raises(ValueError, match="not a Go coverage profile"):
        ca.read_go(_write(tmp_path / "c.out", "nonsense\n"))


def test_cli_missing_report_fails(tmp_path, capsys):
    assert (
        ca.main(
            [
                "go",
                str(tmp_path / "nope.out"),
                "--lang",
                "go",
                "--out",
                str(tmp_path / "o.json"),
            ]
        )
        == 1
    )
    assert "does not exist" in capsys.readouterr().err


def test_cli_report_with_no_area_fails(tmp_path):
    lcov = _write(tmp_path / "lcov.info", "SF:tests/x.js\nDA:1,1\nend_of_record\n")
    out = tmp_path / "o.json"
    assert (
        ca.main(
            [
                "lcov",
                str(lcov),
                "--lang",
                "jest",
                "--out",
                str(out),
                "--root",
                str(tmp_path),
            ]
        )
        == 1
    )
    assert not out.exists()


def test_cli_writes_entries(tmp_path):
    prof = _write(
        tmp_path / "c.out", "mode: set\ngithub.com/amd/gaia/tui/x.go:1.1,2.2 2 1\n"
    )
    out = tmp_path / "o.json"
    assert ca.main(["go", str(prof), "--lang", "go", "--out", str(out)]) == 0
    assert json.loads(out.read_text()) == [
        {"lang": "go", "area": "tui/other", "lines": 2, "covered": 2}
    ]


# --- ratchet ---------------------------------------------------------------


def _areas(tmp_path, entries):
    return _write(tmp_path / "areas.json", json.dumps(entries))


def _baseline(tmp_path, areas, lang="python", commit="abc123"):
    data = {
        "tolerance": 0.1,
        "langs": {
            lang: {
                "commit": commit,
                "run_id": 1,
                "areas": {
                    a: {"percent": p, "lines": 1000, "covered": int(p * 10)}
                    for a, p in areas.items()
                },
            }
        },
    }
    return _write(tmp_path / "baseline.json", json.dumps(data))


def _check(tmp_path, base, cur, *extra):
    return cr.main(
        [
            "check",
            "--baseline",
            str(base),
            "--current",
            str(cur),
            "--head",
            "def456",
            "--summary",
            str(tmp_path / "summary.md"),
            *extra,
        ]
    )


def test_check_passes_within_tolerance(tmp_path):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0})
    cur = _areas(
        tmp_path,
        [{"lang": "python", "area": "src/gaia/llm", "lines": 10000, "covered": 7991}],
    )
    assert _check(tmp_path, base, cur) == 0
    assert "src/gaia/llm" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_check_fails_on_drop_and_names_area_and_range(tmp_path, capsys):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0, "src/gaia/ui": 70.0})
    cur = _areas(
        tmp_path,
        [
            {"lang": "python", "area": "src/gaia/llm", "lines": 1000, "covered": 798},
            {"lang": "python", "area": "src/gaia/ui", "lines": 1000, "covered": 750},
        ],
    )
    assert _check(tmp_path, base, cur) == 1
    out = capsys.readouterr().out
    assert (
        "::error title=Coverage dropped::python src/gaia/llm: 79.80% is 0.20 points below"
        in out
    )
    assert "src/gaia/ui" not in out.split("::error")[-1]
    assert "abc123..def456" in out
    assert "compare/abc123...def456" in out


def test_check_report_only_never_fails(tmp_path, capsys):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0})
    cur = _areas(
        tmp_path,
        [{"lang": "python", "area": "src/gaia/llm", "lines": 1000, "covered": 500}],
    )
    assert _check(tmp_path, base, cur, "--report-only") == 0
    assert "::warning" in capsys.readouterr().out


def test_check_fails_when_baseline_area_is_missing(tmp_path, capsys):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0, "src/gaia/rag": 60.0})
    cur = _areas(
        tmp_path,
        [{"lang": "python", "area": "src/gaia/llm", "lines": 10, "covered": 9}],
    )
    assert _check(tmp_path, base, cur) == 1
    assert (
        "src/gaia/rag: in the baseline but not in this run" in capsys.readouterr().out
    )


def test_check_fails_without_a_baseline_for_the_lang(tmp_path, capsys):
    base = _baseline(tmp_path, {"tui/other": 50.0}, lang="go")
    cur = _areas(
        tmp_path,
        [{"lang": "python", "area": "src/gaia/llm", "lines": 10, "covered": 9}],
    )
    assert _check(tmp_path, base, cur) == 1
    assert "no 'python' section" in capsys.readouterr().out
    # The measured values still reach the summary.
    assert "| python | src/gaia/llm (new) | — | 90.00% |" in (
        tmp_path / "summary.md"
    ).read_text(encoding="utf-8")


def test_check_fails_when_report_is_missing_or_empty(tmp_path):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0})
    assert _check(tmp_path, base, tmp_path / "absent.json") == 1
    assert _check(tmp_path, base, _areas(tmp_path, [])) == 1


def test_check_new_area_does_not_fail(tmp_path):
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0})
    cur = _areas(
        tmp_path,
        [
            {"lang": "python", "area": "src/gaia/llm", "lines": 10, "covered": 8},
            {"lang": "python", "area": "src/gaia/rag", "lines": 10, "covered": 1},
        ],
    )
    assert _check(tmp_path, base, cur) == 0


def test_raise_only_raises_and_adds_new_areas(tmp_path, monkeypatch):
    out = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    base = _baseline(
        tmp_path, {"src/gaia/llm": 80.0, "src/gaia/ui": 70.0, "src/gaia/rag": 50.0}
    )
    cur = _areas(
        tmp_path,
        [
            {
                "lang": "python",
                "area": "src/gaia/llm",
                "lines": 1000,
                "covered": 850,
            },  # rose
            {
                "lang": "python",
                "area": "src/gaia/ui",
                "lines": 1000,
                "covered": 650,
            },  # fell: kept
            {
                "lang": "python",
                "area": "src/gaia/rag",
                "lines": 1000,
                "covered": 500,
            },  # level: kept
            {
                "lang": "python",
                "area": "src/gaia/agents",
                "lines": 3,
                "covered": 1,
            },  # new
        ],
    )
    body = tmp_path / "body.md"
    assert (
        cr.main(
            [
                "raise",
                "--baseline",
                str(base),
                "--current",
                str(cur),
                "--commit",
                "fff",
                "--run-id",
                "9",
                "--body",
                str(body),
            ]
        )
        == 0
    )
    data = json.loads(base.read_text())["langs"]["python"]
    assert data["commit"] == "fff" and data["run_id"] == 9
    assert {a: v["percent"] for a, v in data["areas"].items()} == {
        "src/gaia/agents": 33.33,
        "src/gaia/llm": 85.0,
        "src/gaia/rag": 50.0,
        "src/gaia/ui": 70.0,
    }
    assert "changed=true" in out.read_text()
    assert "src/gaia/llm`: 80.00% to 85.00%" in body.read_text(encoding="utf-8")


def test_raise_with_nothing_risen_leaves_file_alone(tmp_path, monkeypatch):
    out = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    base = _baseline(tmp_path, {"src/gaia/llm": 80.0})
    before = base.read_text()
    cur = _areas(
        tmp_path,
        [{"lang": "python", "area": "src/gaia/llm", "lines": 10000, "covered": 8005}],
    )
    assert (
        cr.main(
            [
                "raise",
                "--baseline",
                str(base),
                "--current",
                str(cur),
                "--commit",
                "f",
                "--run-id",
                "1",
            ]
        )
        == 0
    )
    assert base.read_text() == before
    assert "changed=false" in out.read_text()


def test_raise_creates_a_baseline_from_nothing(tmp_path):
    base = tmp_path / "baseline.json"
    cur = _areas(
        tmp_path, [{"lang": "go", "area": "tui/other", "lines": 4, "covered": 3}]
    )
    assert (
        cr.main(
            [
                "raise",
                "--baseline",
                str(base),
                "--current",
                str(cur),
                "--commit",
                "c",
                "--run-id",
                "2",
            ]
        )
        == 0
    )
    data = json.loads(base.read_text())
    assert data["tolerance"] == 0.1
    assert data["langs"]["go"]["areas"]["tui/other"]["percent"] == 75.0


def test_committed_baseline_is_well_formed():
    data = json.loads(
        (REPO / "tests/coverage-baseline.json").read_text(encoding="utf-8")
    )
    assert data["tolerance"] == 0.1
    assert set(data["langs"]) == {"python", "go", "jest", "vitest"}
    for lang, entry in data["langs"].items():
        assert len(entry["commit"]) == 40, lang
        assert entry["run_id"] > 0, lang
        for area, v in entry["areas"].items():
            assert 0 <= v["percent"] <= 100, (lang, area)
            assert v["lines"] > 0 and 0 <= v["covered"] <= v["lines"], (lang, area)


# --- diff coverage ---------------------------------------------------------


def test_parse_diff_keeps_added_python_lines_only():
    diff = (
        "+++ b/src/gaia/llm/a.py\n@@ -1,0 +2,3 @@\n+x\n+y\n+z\n@@ -10 +12 @@\n-a\n+b\n"
        "@@ -20,2 +22,0 @@\n-gone\n-gone\n"
        "+++ b/src/gaia/apps/webui/main.cjs\n@@ -1 +1 @@\n+js\n"
        "+++ /dev/null\n@@ -1 +0,0 @@\n"
    )
    assert dc.parse_diff(diff) == {"src/gaia/llm/a.py": {2, 3, 4, 12}}


def test_ranges():
    assert dc.ranges([1, 2, 3, 5, 7, 8]) == "1-3, 5, 7-8"
    assert dc.ranges([]) == ""


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _write(tmp_path / "src/gaia/llm/a.py", "def f():\n    return 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _write(
        tmp_path / "src/gaia/llm/a.py",
        "def f():\n    return 1\n\n\ndef g(x):\n    y = (x +\n         1)\n    return y\n",
    )
    _write(tmp_path / "src/gaia/llm/new.py", "# comment\nA = 1\nB = 2\n")
    _write(tmp_path / "docs/x.py", "Z = 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "change")
    return tmp_path


def _cov_xml(root, hits):
    rows = "".join(
        f'<class filename="{f}"><lines>'
        + "".join(f'<line number="{n}" hits="{h}"/>' for n, h in lines.items())
        + "</lines></class>"
        for f, lines in hits.items()
    )
    return _write(
        root / "coverage.xml",
        f"<coverage><sources><source>{root / 'src/gaia'}</source></sources>"
        f"<packages><package><classes>{rows}</classes></package></packages></coverage>",
    )


def test_diff_coverage_counts_statements_and_continuation_lines(repo, capsys):
    # g's body: lines 5, 6 (statement spanning 6-7) and 8; new.py: 2 and 3.
    xml = _cov_xml(
        repo, {"llm/a.py": {1: 1, 2: 1, 5: 1, 6: 1, 8: 0}, "llm/new.py": {2: 1, 3: 1}}
    )
    assert (
        dc.main(
            [
                "--base",
                "HEAD^1",
                "--coverage",
                str(xml),
                "--root",
                str(repo),
                "--min",
                "80",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "**80.0%** of 5 changed Python statements" in out
    assert "| `src/gaia/llm/a.py` | 2/3 | 8 |" in out
    assert "docs/x.py" not in out


def test_diff_coverage_below_min_warns_or_fails(repo, capsys):
    xml = _cov_xml(repo, {"llm/a.py": {5: 0, 6: 0, 8: 0}, "llm/new.py": {2: 1, 3: 1}})
    args = [
        "--base",
        "HEAD^1",
        "--coverage",
        str(xml),
        "--root",
        str(repo),
        "--min",
        "80",
    ]
    assert dc.main(args) == 0
    assert "::warning title=Diff coverage::40.0%" in capsys.readouterr().out
    assert dc.main([*args, "--enforce"]) == 1
    assert "::error title=Diff coverage::40.0%" in capsys.readouterr().out


def test_diff_coverage_without_a_report_counts_everything_uncovered(repo, capsys):
    args = [
        "--base",
        "HEAD^1",
        "--coverage",
        str(repo / "absent.xml"),
        "--root",
        str(repo),
        "--enforce",
    ]
    assert dc.main(args) == 1
    out = capsys.readouterr().out
    assert "**0.0%** of 5 changed Python statements" in out
    assert "No selected test ran" in out


def test_diff_coverage_bad_base_fails_loudly(repo, capsys):
    assert (
        dc.main(["--base", "no-such-ref", "--coverage", "x.xml", "--root", str(repo)])
        == 2
    )
    assert "::error" in capsys.readouterr().out


def test_diff_coverage_git_timeout_fails_loudly(repo, capsys, monkeypatch):
    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(dc.subprocess, "run", hang)
    assert (
        dc.main(["--base", "HEAD^1", "--coverage", "x.xml", "--root", str(repo)]) == 2
    )
    assert "did not finish in 120s" in capsys.readouterr().out
