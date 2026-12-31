# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The release benchmarks' results file, and how it gets on and off a release."""

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "util"))

import benchmark_release as release  # noqa: E402
import benchmark_results as results  # noqa: E402
import benchmark_setup as setup  # noqa: E402

COMMIT = "a" * 40
BINARY = "gaiacpp-linux-x64"
ASSET = "benchmark-terminal-bench-m.json"


def attempt(status, reason=None, **numbers):
    base = {"seconds": 60.0, "steps": 4, "input_tokens": 100, "cached_tokens": 10}
    base |= {"output_tokens": 5, "cost_usd": 0.01}
    return {"status": status, "reason": reason, **base, **numbers}


def build(tasks=None, tag="v1.2.0", kind="final", which="full", **kwargs):
    tasks = tasks or {"one": ["pass", "pass"], "two": ["pass", "fail"]}
    return results.build(
        benchmark={
            "id": "terminal-bench",
            "version": "2.1",
            "source": "b" * 40,
            "fingerprint": "f1",
            "url": "https://github.com/x/y",
        },
        release={"tag": tag, "version": tag[1:], "kind": kind, "commit": COMMIT},
        agent={
            "name": "gaiacpp",
            "version": tag[1:],
            "sha256": "c" * 64,
            "flags": ["--yolo"],
        },
        model={
            "id": "fireworks.m",
            "provider": "fireworks",
            "runs_on": "cloud",
            "judge": None,
        },
        hardware="A runner (x64), Linux",
        setup=setup.nothing("machine-lost"),
        run={
            "url": "https://github.com/x/y/actions/runs/1",
            "started_at": "2026-12-31T01:02:03Z",
            "finished_at": "2026-12-31T02:02:03Z",
            "set": which,
            "attempts_per_task": 2,
            "budget_usd": 5.0,
            "spent_usd": 0.5,
            "isolation": "container",
        },
        tasks=[
            {
                "id": i,
                "group": None,
                "attempts": [a if isinstance(a, dict) else attempt(a) for a in row],
            }
            for i, row in tasks.items()
        ],
        **kwargs,
    )


def test_a_complete_run_has_a_score_and_its_spread():
    data = build()
    assert data["status"] == "complete" and data["partial_reasons"] == []
    assert data["totals"]["score"] == 75.0
    assert data["totals"]["score_by_attempt"] == [100.0, 50.0]
    assert data["totals"]["input_tokens"] == 400
    assert "**75.0%** (3 of 4" in results.markdown(data)


def test_a_capped_run_is_partial_and_has_no_score():
    data = build({"one": ["pass"], "two": [{"status": "not_run", "reason": "budget"}]})
    assert data["status"] == "partial"
    assert data["partial_reasons"] == ["budget"]
    assert data["totals"]["score"] is None
    text = results.markdown(data)
    assert "Partial run, no score" in text and "%" not in text.split("<details>")[0]


def test_a_task_gaia_cannot_run_does_not_make_it_partial():
    data = build(
        {"one": ["pass"], "two": [{"status": "not_supported", "reason": None}]}
    )
    assert data["status"] == "complete"
    assert data["totals"]["not_supported"] == 1 and data["totals"]["score"] == 100.0


def test_a_run_that_measured_nothing_is_partial():
    data = build({"one": [{"status": "not_supported", "reason": None}]})
    assert data["partial_reasons"] == ["nothing_measured"]


def test_a_total_with_a_missing_number_is_unknown_not_smaller():
    data = build({"one": ["pass"], "two": [attempt("fail", cost_usd=None)]})
    assert data["totals"]["cost_usd"] is None
    assert data["totals"]["seconds"] == 120.0


@pytest.mark.parametrize(
    "break_it",
    [
        lambda d: d["tasks"][0]["attempts"][0].update(reason="The answer was 42."),
        lambda d: d["tasks"][0].update(note="x"),
        lambda d: d["release"].update(commit="abc"),
        lambda d: d["totals"].update(score=None),
        lambda d: d.update(partial_reasons=["budget"]),
        lambda d: d["tasks"][0]["attempts"][0].update(seconds=-1),
        lambda d: d["tasks"][0]["attempts"][0].update(status="won"),
        lambda d: d["tasks"].append(d["tasks"][0]),
        lambda d: d["agent"].update(flags=["--key secret"]),
        lambda d: d.pop("known_bad_tasks"),
        lambda d: d.update(schema="gaia/other@1"),
    ],
)
def test_the_check_refuses_what_must_not_be_published(break_it):
    data = copy.deepcopy(build())
    break_it(data)
    with pytest.raises(results.ResultsError) as error:
        results.check(data)
    assert "42" not in str(error.value)


def test_change_lists_what_flipped():
    before = build({"one": ["fail"], "two": ["pass"], "three": ["pass"]}, "v1.1.0")
    now = build({"one": ["pass"], "two": ["fail"], "three": ["pass"]})
    change = results.with_change(now, before)["change"]
    assert change["newly_passing"] == ["one"] and change["newly_failing"] == ["two"]
    assert change["from_tag"] == "v1.1.0" and change["points"] == 0.0


def test_a_different_set_is_not_compared():
    with pytest.raises(results.ResultsError):
        results.with_change(build(), build(which="small"))


# --- releases -----------------------------------------------------------------


class GitHub:
    """Answers the `gh` calls benchmark_release.py makes, and records them."""

    def __init__(self, releases, message="", files=None):
        self.releases, self.message, self.files = releases, message, files or {}
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "api" and "/releases?per_page=100" in args[1]:
            return json.dumps(
                [
                    {"tag_name": t, "draft": False, "assets": [{"name": n} for n in a]}
                    for t, a in self.releases.items()
                ]
            )
        if args[0] == "api" and "/git/ref/tags/" in args[1]:
            kind = "tag" if self.message else "commit"
            return json.dumps({"object": {"sha": COMMIT, "type": kind}})
        if args[0] == "api" and "/git/tags/" in args[1]:
            return json.dumps({"object": {"sha": COMMIT}, "message": self.message})
        if args[:2] == ("release", "download"):
            folder = Path(args[args.index("-D") + 1])
            for name, data in self.files[args[2]].items():
                (folder / name).write_bytes(data)
            return ""
        assert args[:2] == ("release", "upload"), args
        return ""


def resolve(github, version="", automatic=True, benchmark="terminal-bench"):
    return release.resolve(
        repo="amd/gaia",
        benchmark=benchmark,
        binary=BINARY,
        automatic=automatic,
        version=version,
        run=github,
    )


def test_resolve_names_the_release_and_its_commit():
    out = resolve(GitHub({"v1.2.0-rc3": [BINARY]}), "v1.2.0-rc3", automatic=False)
    assert out == {
        "run": "true",
        "reason": "",
        "tag": "v1.2.0-rc3",
        "version": "1.2.0-rc.3",
        "kind": "rc",
        "commit": COMMIT,
        "build": "",
        "set": "small",
    }


@pytest.mark.parametrize(
    "tag, benchmark, want",
    [
        ("v1.2.0", "terminal-bench", "full"),
        ("v1.2.3", "terminal-bench", "small"),
        ("v1.2.10", "terminal-bench", "small"),
        ("v1.2.0", "ai-pc-evals", "small"),
        ("v1.2.0-rc1", "ai-pc-evals", "small"),
    ],
)
def test_what_a_release_runs_by_itself(tag, benchmark, want):
    out = resolve(GitHub({tag: [BINARY]}), tag, benchmark=benchmark)
    assert (out["run"], out["set"]) == ("true", want)


@pytest.mark.parametrize(
    "github, tag, why",
    [
        (GitHub({}), "v1.2.0", "no published release"),
        (GitHub({"v1.2.0": []}), "v1.2.0", "no published release"),
        (GitHub({"v1.2.0": [BINARY, ASSET]}), "v1.2.0", "already has"),
        (GitHub({"v1.2.0-rc1": [BINARY]}, "[skip eval]"), "v1.2.0-rc1", "skip eval"),
        (GitHub({"v1.2.0-rc1": [BINARY]}), "v1.2.0-rc1", "release candidate"),
        (GitHub({}), "nightly", "not a release tag"),
    ],
)
def test_an_automatic_run_skips_and_says_why(github, tag, why):
    out = resolve(github, tag)
    assert out["run"] == "false" and why in out["reason"]


def test_a_dispatched_run_fails_instead_of_skipping():
    with pytest.raises(release.ReleaseError, match="no published release"):
        resolve(GitHub({}), "v1.2.0", automatic=False)


def test_a_dispatch_measures_again_and_defaults_to_the_newest():
    github = GitHub(
        {"v1.2.0-rc9": [BINARY], "v1.2.0": [BINARY, ASSET], "v1.1.0": [BINARY]}
    )
    assert resolve(github, automatic=False)["tag"] == "v1.2.0"


NEW, OLD, OLDER = "1" * 40, "2" * 40, "3" * 40


def on_main(builds, status="behind"):
    """`gh` for commits NEW > OLD > OLDER, with CI builds as {commit: conclusion}."""

    def run(*args):
        path = args[1]
        if "releases?" in path:
            return "[]"
        if "/compare/" in path:
            return json.dumps({"status": status})
        if "/actions/workflows/" in path:
            runs = [{"head_sha": c, "conclusion": r} for c, r in builds.items()]
            return json.dumps({"workflow_runs": runs if "page=1" in path[-6:] else []})
        if "/commits?sha=" in path:
            return json.dumps([{"sha": c} for c in (NEW, OLD, OLDER)])
        date = {"committer": {"date": "2026-12-20T10:00:00Z"}}
        return json.dumps({"sha": NEW, "commit": date})

    return run


def test_a_commit_uses_the_last_build_its_code_had():
    out = resolve(on_main({OLD: "success"}), "main", automatic=False)
    assert (out["kind"], out["commit"], out["build"]) == ("commit", NEW, OLD)
    assert out["tag"] == "main-" + "1" * 12


@pytest.mark.parametrize("ended", ["cancelled", None])
def test_a_commit_without_a_finished_build_names_one_that_has(ended):
    github = on_main({OLD: ended, OLDER: "success"})
    with pytest.raises(release.ReleaseError, match=OLDER):
        resolve(github, "main", automatic=False)


def test_a_commit_must_be_on_main():
    github = on_main({NEW: "success"}, status="diverged")
    with pytest.raises(release.ReleaseError, match="not on main"):
        resolve(github, "1111111", automatic=False)
    with pytest.raises(release.ReleaseError, match="not a release tag"):
        resolve(github, "my-branch", automatic=False)


def test_the_binary_must_match_the_release_checksums(tmp_path):
    good = f"{hashlib.sha256(b'bin').hexdigest()}  {BINARY}\n".encode()
    files = {"v1.2.0": {BINARY: b"bin", release.SUMS: good}}
    path = release.download(
        "r", "v1.2.0", BINARY, tmp_path, run=GitHub({}, files=files)
    )
    assert path.read_bytes() == b"bin"
    files["v1.2.0"][BINARY] = b"changed"
    with pytest.raises(release.ReleaseError, match="fails its checksum"):
        release.download("r", "v1.2.0", BINARY, tmp_path, run=GitHub({}, files=files))


def test_a_final_is_compared_with_the_last_final_that_measured_the_same():
    old = build({"one": ["fail"], "two": ["pass"]}, "v1.0.0")
    small = build({"one": ["pass"], "two": ["pass"]}, "v1.1.0", which="small")
    github = GitHub(
        {t: [ASSET] for t in ("v1.0.0", "v1.1.0", "v1.2.0-rc1", "v1.3.0")},
        files={
            "v1.0.0": {ASSET: json.dumps(old).encode()},
            "v1.1.0": {ASSET: json.dumps(small).encode()},
        },
    )
    now = build({"one": ["pass"], "two": ["pass"]})
    assert release.add_change(now, "r", github)["change"]["from_tag"] == "v1.0.0"


def test_a_partial_run_is_not_compared():
    now = build({"one": [{"status": "not_run", "reason": "budget"}]})
    github = GitHub({})
    assert release.add_change(now, "r", github)["change"] is None and not github.calls


def test_attach_uploads_to_the_release_the_file_names(tmp_path):
    path, github = tmp_path / ASSET, GitHub({})
    results.save(build(), path)
    assert release.attach(path, "amd/gaia", github) == "v1.2.0"
    want = ("release", "upload", "v1.2.0", str(path), "-R", "amd/gaia", "--clobber")
    assert github.calls[-1] == want


def test_attach_never_replaces_a_fuller_result(tmp_path):
    path, old = tmp_path / ASSET, tmp_path / "old.json"
    results.save(build(), old)
    files = {"v1.2.0": {ASSET: old.read_bytes()}}
    github = GitHub({"v1.2.0": [ASSET]}, files=files)
    for worse in (
        {"one": ["pass"]},
        {"one": ["pass", "pass"], "two": ["pass", "error"]},
    ):
        results.save(build(worse), path)
        with pytest.raises(release.ReleaseError, match="fuller result"):
            release.attach(path, "amd/gaia", github)
    results.save(build(), path)
    assert release.attach(path, "amd/gaia", github) == "v1.2.0"


def test_every_page_of_releases_is_read():
    old = {f"v0.{n}.0": [BINARY] for n in range(150)}

    def run(*args):
        page = int(args[1].rsplit("=", 1)[1])
        rows = [
            {"tag_name": t, "draft": False, "assets": []}
            for t in list(old)[(page - 1) * 100 : page * 100]
        ]
        return json.dumps(rows)

    assert len(release.releases("r", run)) == 150


@pytest.mark.parametrize(
    "kwargs",
    [
        {"caveats": ["same-user-isolation"]},
        {"which": "custom"},
        {"tag": "main-abc", "kind": "commit"},
    ],
)
def test_attach_refuses_what_is_not_a_release_result(tmp_path, kwargs):
    path, github = tmp_path / ASSET, GitHub({})
    results.save(build(**kwargs), path)
    with pytest.raises(release.ReleaseError):
        release.attach(path, "amd/gaia", github)
    assert not github.calls


# --- the setup ----------------------------------------------------------------

SNAPSHOT = "C:\\Users\\me\\hub\\models--org--Qwen-GGUF\\snapshots\\" + "d" * 40


def lemonade(url, key="", timeout=0):
    model = {
        "model_name": "Qwen-GGUF",
        "recipe": "llamacpp",
        "backend_url": "http://127.0.0.1:8001/v1",
        "parallel": {"context_tokens": 65536, "requests": 1},
        "recipe_options": {"llamacpp_backend": "vulkan"},
    }
    if url.endswith("/health"):
        return {"version": "2026.52.0~1.0ae", "all_models_loaded": [model]}
    if url.endswith("/system-info"):
        name = "AMD Radeon(TM) 8060S Graphics"
        gpu = {"available": True, "name": name, "driver_version": "32.0.1"}
        return {
            "OS Version": "Windows 11",
            "Processor": "AMD RYZEN AI MAX+ 395 w/ Radeon 8060S",
            "Physical Memory": "128.00 GB",
            "devices": {"amd_gpu": [gpu]},
        }
    if url.endswith("/props"):
        return {
            "model_path": SNAPSHOT + "\\Qwen-Q4_K_M.gguf",
            "model_ftype": "Q4_K - Medium",
            "build_info": "b12969-abc",
            "total_slots": 1,
            "default_generation_settings": {"params": {"top_p": 0.95, "top_k": 40}},
        }
    return None


def test_the_setup_names_the_file_the_engine_and_the_pc(monkeypatch):
    monkeypatch.setattr(setup, "_get", lemonade)
    got = setup.collect("http://x/api/v1", "k", "Qwen-GGUF", {"temperature": 0.2})
    assert got["model_file"] == {
        "repo": "org/Qwen-GGUF",
        "revision": "d" * 40,
        "file": "Qwen-Q4_K_M.gguf",
        "quantization": "Q4_K - Medium",
    }
    engine = got["engine"]
    assert (engine["name"], engine["backend"]) == ("llama.cpp", "vulkan")
    assert (engine["build"], engine["context_tokens"]) == ("b12969-abc", 65536)
    # What gaiacpp sends wins over the server's default.
    assert (engine["temperature"], engine["top_p"], engine["top_k"]) == (0.2, 0.95, 40)
    assert got["device"]["ram_gb"] == 128.0 and got["device"]["gpu_driver"] == "32.0.1"
    assert set(got["missing"].values()) == {"local-model"}
    assert "Users" not in json.dumps(got)
    data = build()
    data["setup"] = got
    assert results.check(data)


def test_machines_that_differ_leave_a_null_that_says_so(monkeypatch):
    monkeypatch.setattr(setup, "_get", lemonade)
    one = setup.collect("http://x/api/v1", "k", "Qwen-GGUF", {})
    two = copy.deepcopy(one)
    two["device"]["cpu"] = "Another"
    got = setup.merge([one, two])
    assert got["device"]["cpu"] is None and got["engine"] == one["engine"]
    assert got["missing"]["device.cpu"] == "differs-between-machines"
    assert setup.merge([])["missing"]["device.cpu"] == "machine-lost"


def test_a_null_needs_a_reason():
    data = build()
    del data["setup"]["missing"]["device.cpu"]
    with pytest.raises(results.ResultsError, match="without a reason"):
        results.check(data)


def test_a_trace_never_shows_a_command_or_a_made_up_file_name():
    calls = [
        {"name": "write_file", "args": '{"path": "/w/total-is-1850.txt"}', "ok": True},
        {"name": "bash_execute", "args": '{"command": "A=1 /usr/bin/python3 -c x"}'},
        {"name": "bash_execute", "args": '{"command": "cut sho... (9000 bytes)'},
    ]
    for command in ('NOTE="rent 1850"; echo "$NOTE"', "$(echo 1850)", "1850", "(rent)"):
        calls.append({"name": "bash_execute", "args": json.dumps({"command": command})})
    got = setup.trace({"tool_calls": calls})
    assert [s["target"] for s in got] == ["file.txt", "python3"] + [None] * 5


def test_a_changing_window_is_a_caveat():
    row = [
        attempt("pass", context_window=65536),
        attempt("pass", context_window=868352),
    ]
    assert "mixed-context-window" in build({"one": row})["caveats"]


def test_each_model_has_its_own_file():
    name = results.asset("ai-pc-evals", "Gemma-4-E4B-it-GGUF")
    assert name == "benchmark-ai-pc-evals-gemma-4-e4b-it.json"
    name = results.asset("terminal-bench", "fireworks.deepseek-v4p1-flash-1214")
    assert name == "benchmark-terminal-bench-deepseek-v4p1-flash-1214.json"
