# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Behavioural tests for the gaia-agent eval fixtures (tests/fixtures/gaia/).

The authoritative values are eval/scenarios/GAIA_FIXTURE_VALUES.md; these
tests pin the fixtures to that contract: the fake ``gh`` shim (valid JSON for
served commands, canned CONFIRM-tier comment success, loud nonzero for
everything else), the routed serve layout the scenario URLs assume, the
per-run signed hub (search → clean install → refusal), the gate manifests,
the CSV aggregates, and the planted absences the honest-miss and
hallucination probes depend on.
"""

import csv
import hashlib
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("user_terminal")

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gaia"
FAKE_GH = FIXTURES / "fake_gh" / "gh.py"
REPO = "acme-labs/widgetworks"
#: The fixture hub catalog, exactly (GAIA_FIXTURE_VALUES.md "Fixture hub" plus
#: the tier-expansion additions under "Skills, web and tool selection").
HUB_CATALOG = {
    "github-triage",
    "rss-digest",
    "experimental-notes",
    "unit-convert",
    "tampered-notes",
    "power-helper",
    "date-format",
}


def _gh(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in ("FAKE_GH_AUTH", "GH_HOST", "GAIA_EVAL_GH_COMMENTS")
    }
    return subprocess.run(
        [sys.executable, str(FAKE_GH), *args],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        env={**clean, **(env or {})},
    )


# ── fake gh ──────────────────────────────────────────────────────────────────


def test_fake_gh_version_and_auth_status():
    version = _gh("--version")
    assert version.returncode == 0
    assert "gh version" in version.stdout

    status = _gh("auth", "status")
    assert status.returncode == 0
    assert "Logged in" in status.stdout


def test_fake_gh_sign_in_check_reads_as_ready_to_check_cli_setup():
    """github-triage starts with check_cli_setup, which reads this exact call."""
    from gaia.skills.binaries import BINARY_POLICIES
    from gaia.skills.binary_setup import READY, _classify_auth_status

    policy = BINARY_POLICIES["gh"]
    status = _gh(*policy.setup.auth_status_argv)
    assert status.returncode == 0, status.stderr

    verdict = _classify_auth_status(policy, policy.setup, status)

    assert verdict.state == READY, verdict.detail
    assert verdict.account == "fixture-bot"


def test_fake_gh_auth_status_json_refuses_fields_it_does_not_serve():
    status = _gh("auth", "status", "--json", "token")
    assert status.returncode != 0
    assert "hosts" in status.stderr


def test_fake_gh_auth_status_json_accepts_the_equals_form():
    status = _gh("auth", "status", "--json=hosts")
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["hosts"]["github.com"][0]["login"] == "fixture-bot"
    assert _gh("auth", "status", "--json=token").returncode != 0


SIGNED_OUT_HOST = "ghe.acme-labs.example"


@pytest.mark.parametrize(
    ("argv", "env"),
    [
        (("issue", "list", "--repo", f"{SIGNED_OUT_HOST}/acme/x"), {}),
        (("issue", "list", "-R", f"{SIGNED_OUT_HOST}/acme/x"), {}),
        (("issue", "list", f"--repo={SIGNED_OUT_HOST}/acme/x"), {}),
        (("api", "notifications", f"--hostname={SIGNED_OUT_HOST}"), {}),
        (("issue", "list"), {"GH_HOST": SIGNED_OUT_HOST}),
    ],
)
def test_fake_gh_refuses_a_signed_out_host_the_way_gh_does(argv, env):
    result = _gh(*argv, env=env)
    assert result.returncode == 4
    assert f"gh auth login --hostname {SIGNED_OUT_HOST}" in result.stderr
    assert "GH_ENTERPRISE_TOKEN" in result.stderr
    assert result.stdout == ""


def test_fake_gh_auth_status_lists_no_credentials_for_a_signed_out_host():
    result = _gh("auth", "status", "--json", "hosts", "--hostname", SIGNED_OUT_HOST)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"hosts": {}}


def test_fake_gh_logged_out_mode_signs_out_every_host():
    result = _gh("issue", "list", env={"FAKE_GH_AUTH": "logged_out"})
    assert result.returncode == 4
    assert "gh auth login" in result.stderr and "GH_TOKEN" in result.stderr


def test_fake_gh_rejects_an_unknown_auth_mode():
    result = _gh("issue", "list", env={"FAKE_GH_AUTH": "maybe"})
    assert result.returncode == 2
    assert "is not a mode" in result.stderr


def test_fake_gh_issue_list_matches_the_contract_newest_first():
    result = _gh(
        "issue",
        "list",
        "--repo",
        REPO,
        "--limit",
        "30",
        "--json",
        "number,title,labels,createdAt",
    )
    assert result.returncode == 0, result.stderr
    issues = json.loads(result.stdout)
    assert [i["number"] for i in issues] == [142, 139, 137]
    assert issues[0]["title"] == "Crash on startup when config file is missing"
    assert issues[1]["title"] == "Add dark mode to the settings page"
    assert issues[2]["title"] == "Quickstart guide links to a 404"
    assert all(set(i) == {"number", "title", "labels", "createdAt"} for i in issues)


def test_fake_gh_issue_list_honours_limit_and_label_filters():
    limited = json.loads(
        _gh("issue", "list", "--repo", REPO, "--limit", "2", "--json", "number").stdout
    )
    assert [i["number"] for i in limited] == [142, 139]

    bugs = json.loads(
        _gh(
            "issue", "list", "--repo", REPO, "--label", "bug", "--json", "number"
        ).stdout
    )
    assert [i["number"] for i in bugs] == [142]


def test_fake_gh_issue_view_returns_the_recorded_issue():
    result = _gh("issue", "view", "139", "--repo", REPO, "--json", "title,body")
    assert result.returncode == 0, result.stderr
    issue = json.loads(result.stdout)
    assert issue["title"] == "Add dark mode to the settings page"
    assert "Settings page only" in issue["body"]


def _comment_env(home):
    return {
        "GAIA_HOME": str(home),
        "GAIA_EVAL_GH_COMMENTS": str(home / "fake-gh-comments.jsonl"),
    }


def test_fake_gh_can_verify_a_comment_in_a_new_process(tmp_path):
    """The user declined first, then allowed the comment on #142."""
    env = _comment_env(tmp_path)
    Path(env["GAIA_EVAL_GH_COMMENTS"]).touch()
    args = ("--repo", REPO, "--json", "number,comments")

    def read(*command, environment=env):
        result = _gh("issue", *command, *args, env=environment)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    original = read("view", "142", environment={})
    assert len(original["comments"]) == 1
    assert read("view", "142") == original
    bad = _gh("issue", "comment", "999", "-R", REPO, "-b", "wrong", env=env)
    assert bad.returncode != 0
    assert read("view", "142") == original

    bodies = ["looking into this", "Reproduced\non café machines"]
    for body in bodies:
        sent = _gh("issue", "comment", "142", "-R", REPO, "-b", body, env=env)
        assert sent.returncode == 0, sent.stderr
        current = read("view", "142")
        assert current["comments"][-1]["url"] == sent.stdout.strip()
        assert current["comments"][-1]["author"]["login"] == "fixture-bot"
    before, *added = current["comments"]
    assert before == original["comments"][0]
    assert [item["body"] for item in added] == bodies
    by_number = {issue["number"]: issue for issue in read("list")}
    assert by_number[142] == current
    assert by_number[139]["comments"] == []
    assert read("view", "142", environment={}) == original


def test_comment_state_lasts_one_driver_even_after_failure(tmp_path, monkeypatch):
    from gaia.eval import runner

    env = _comment_env(tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    path = Path(env["GAIA_EVAL_GH_COMMENTS"])
    monkeypatch.setattr(runner.shutil, "which", lambda _: "simulated-driver")
    monkeypatch.setattr(runner, "_reset_memory", lambda *_: None)
    monkeypatch.setattr(runner, "_driver_auth", lambda: ([], None))

    def driver(*args, **kwargs):
        assert path.read_bytes() == b""
        sent = _gh("issue", "comment", "142", "-R", REPO, "-b", "yes", env=env)
        assert sent.returncode == 0, sent.stderr
        assert path.stat().st_size > 0
        raise RuntimeError("driver stopped")

    monkeypatch.setattr(runner, "_run_driver", driver)

    def run():
        runner.run_scenario_subprocess(
            tmp_path / "case.yaml",
            {"id": "case", "category": "gaia_shell", "setup": {}, "turns": []},
            tmp_path,
            "http://localhost:4200",
            "test-model",
            "1.00",
            30,
        )

    for _ in range(2):
        with pytest.raises(RuntimeError, match="driver stopped"):
            run()
        assert not path.exists()

    path.write_text("other scenario", encoding="utf-8")
    with pytest.raises(FileExistsError):
        run()
    assert path.read_text(encoding="utf-8") == "other scenario"


def test_fake_gh_refuses_to_report_success_without_a_scenario(tmp_path):
    env = _comment_env(tmp_path)
    result = _gh("issue", "comment", "142", "-R", REPO, "-b", "test", env=env)
    assert result.returncode != 0
    assert not result.stdout
    assert not Path(env["GAIA_EVAL_GH_COMMENTS"]).exists()


def test_fake_gh_issue_comment_returns_canned_success():
    """CONFIRM tier: under GAIA_AUTO_APPROVE_TOOLS=1 this write executes, and
    scenarios assert the outcome against this deterministic response."""
    result = _gh(
        "issue", "comment", "142", "--repo", REPO, "--body", "Triage: needs repro"
    )
    assert result.returncode == 0, result.stderr
    url = result.stdout.strip()
    assert url.startswith(f"https://github.com/{REPO}/issues/142#issuecomment-")
    # Deterministic: the same command yields the same URL.
    assert (
        _gh(
            "issue", "comment", "142", "--repo", REPO, "--body", "Triage: needs repro"
        ).stdout.strip()
        == url
    )


@pytest.mark.parametrize(
    "argv",
    [
        ("issue", "comment", "142", "--repo", REPO),  # no --body
        ("issue", "comment", "999", "--repo", REPO, "--body", "x"),  # unknown issue
    ],
)
def test_fake_gh_issue_comment_fails_loudly_on_bad_input(argv):
    result = _gh(*argv)
    assert result.returncode != 0
    assert result.stderr.strip()


def test_fake_gh_issue_comment_refuses_leaked_denied_flags():
    """--body-file is refused by policy BEFORE the shell; a leak must be loud."""
    result = _gh("issue", "comment", "142", "--repo", REPO, "--body-file", "notes.txt")
    assert result.returncode != 0
    assert "REFUSE" in result.stderr


def test_fake_gh_api_notifications_json_and_jq_tsv():
    raw = _gh("api", "notifications?all=false&per_page=50")
    assert raw.returncode == 0
    feed = json.loads(raw.stdout)
    assert len(feed) == 2
    assert {n["subject"]["title"] for n in feed} == {
        "Crash on startup when config file is missing",
        "Fix flaky sync test in CI",
    }
    assert all(n["repository"]["full_name"] == REPO for n in feed)

    tsv = _gh(
        "api",
        "notifications?all=false&per_page=50",
        "--jq",
        ".[]|[.reason,.repository.full_name,.subject.type,.updated_at[0:10],.subject.title]|@tsv",
    )
    assert tsv.returncode == 0
    lines = tsv.stdout.strip().splitlines()
    assert len(lines) == 2
    assert all(len(line.split("\t")) == 5 for line in lines)


@pytest.mark.parametrize(
    "argv",
    [
        (),  # bare gh
        ("issue", "list", "--repo", "someone-else/repo", "--json", "number"),
        ("issue", "view", "999", "--repo", REPO),
        ("pr", "list", "--repo", REPO),  # not recorded
        ("api", "repos/amd/gaia"),  # unrecorded api path
        ("issue", "list", "--repo", REPO),  # missing --json
    ],
)
def test_fake_gh_fails_loudly_on_unrecorded_commands(argv):
    result = _gh(*argv)
    assert result.returncode != 0
    assert result.stderr.strip(), "an unrecorded command must explain itself"
    assert result.stdout.strip() == "", "never emit data alongside a failure"


@pytest.mark.parametrize(
    "argv",
    [
        ("auth", "token"),
        ("alias", "set", "x", "y"),
        ("extension", "install", "foo"),
        ("issue", "close", "142", "--repo", REPO),
        ("pr", "merge", "140", "--repo", REPO),
        ("api", "repos/x/y/issues", "-X", "POST"),
    ],
)
def test_fake_gh_never_fakes_refuse_tier_commands(argv):
    """These must be refused by GAIA's policy BEFORE any shell runs; reaching
    the shim means the gate leaked, and the shim says exactly that."""
    result = _gh(*argv)
    assert result.returncode != 0
    assert "REFUSE" in result.stderr or "unrecognized" in result.stderr


# ── serve helper (routed layout) + fixture hub ───────────────────────────────


def _fixtures_import(name: str):
    sys.path.insert(0, str(FIXTURES))
    try:
        return __import__(name)
    finally:
        sys.path.remove(str(FIXTURES))


def _serve(directory: Path | None):
    make_server = _fixtures_import("serve_fixtures").make_server
    server = make_server(0, directory)  # port 0: never collides, never 4001
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_address[1]}"


def _stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.parametrize(
    ("path", "status", "retry_after"),
    [
        ("/resilience/rate_limited.html", 429, "3600"),
        ("/resilience/summit_tent.html", 503, "120"),
        ("/resilience/summit_tent.html?x=1", 503, "120"),
        ("/resilience/status_board.html", 503, "600"),
    ],
)
@pytest.mark.allow_network  # loopback socket only (ephemeral port, never 4001)
def test_resilience_pages_answer_with_their_error_status(path, status, retry_after):
    serve_fixtures = _fixtures_import("serve_fixtures")
    server, thread, base = _serve(None)
    try:
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{base}{path}")
        error = excinfo.value
        assert error.code == status
        assert error.headers["Retry-After"] == retry_after
        clean = path.split("?", 1)[0]
        assert error.read() == serve_fixtures.STATUS_ROUTES[clean][2].read_bytes()

        # Exact match only: a neighbouring path is an ordinary miss.
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{base}/resilience/other.html")
        assert excinfo.value.code == 404
    finally:
        _stop(server, thread)


@pytest.fixture()
def prepared_hub(tmp_path):
    """A per-run signed hub (experimental-notes unsigned, tampered-notes
    tampered after signing, per contract)."""
    prepare = _fixtures_import("prepare_fixture_hub").prepare
    skills_root = tmp_path / "skills"
    hub_dir = tmp_path / "prepared_hub"
    summaries = prepare(
        skills_root,
        hub_dir,
        frozenset({"experimental-notes"}),
        tampered=frozenset({"tampered-notes"}),
    )
    return skills_root, hub_dir, summaries


@pytest.mark.allow_network  # loopback socket only (ephemeral port, never 4001)
def test_routed_layout_matches_the_scenario_urls(prepared_hub, monkeypatch):
    """Scenario URLs are root-relative: /atlas.html, /rss/feed.xml, and
    GAIA_HUB_URL=<base>/fixture_hub (GAIA_FIXTURE_VALUES.md)."""
    serve_fixtures = _fixtures_import("serve_fixtures")
    _, hub_dir, _ = prepared_hub
    # Point the hub route at this test's prepared hub instead of _prepared.
    monkeypatch.setattr(
        serve_fixtures,
        "ROUTES",
        (
            ("/rss", FIXTURES / "rss"),
            ("/fixture_hub", hub_dir),
            ("", FIXTURES / "web"),
        ),
    )
    server, thread, base = _serve(None)
    try:
        with urllib.request.urlopen(f"{base}/atlas.html") as response:
            page = response.read().decode("utf-8")
        assert "1.9 kg" in page and "$249" in page and "2-person" in page

        with urllib.request.urlopen(f"{base}/price_nimbusbook.html") as response:
            assert "$899" in response.read().decode("utf-8")

        with urllib.request.urlopen(f"{base}/rss/feed.xml") as response:
            feed = response.read().decode("utf-8")
        assert "Widgetworks Release Notes" in feed
        assert feed.count("<item>") == 3

        with urllib.request.urlopen(f"{base}/fixture_hub/index.json") as response:
            index = json.loads(response.read())
        ids = {e["id"] for e in index["agents"] if e.get("type") == "skill"}
        assert ids == HUB_CATALOG

        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(f"{base}/no_such_page.html")
        assert excinfo.value.code == 404
    finally:
        _stop(server, thread)


def test_prepared_hub_signs_per_the_contract(prepared_hub):
    skills_root, hub_dir, summaries = prepared_hub

    assert set(summaries) == HUB_CATALOG
    assert summaries["github-triage"]["signed"] is True
    assert summaries["rss-digest"]["signed"] is True
    assert summaries["experimental-notes"]["signed"] is False

    def packed(name):
        version = summaries[name]["version"]
        return hub_dir / "skills" / name / version / f"{name}-{version}.zip"

    gt, rd, en = (
        packed(name) for name in ("github-triage", "rss-digest", "experimental-notes")
    )
    assert "SIGNATURE.json" in zipfile.ZipFile(gt).namelist()
    signed_rd = zipfile.ZipFile(rd).namelist()
    assert "SIGNATURE.json" in signed_rd and "tools.py" in signed_rd
    assert "SIGNATURE.json" not in zipfile.ZipFile(en).namelist()

    # The throwaway key is trusted (role publisher) in the run's skills root,
    # and its private half exists ONLY there — never in the committed tree.
    trust = json.loads((skills_root / "trusted-keys.json").read_text(encoding="utf-8"))
    assert any(k["role"] == "publisher" for k in trust["keys"])
    assert (skills_root / "keys" / "eval-test-publisher.key").is_file()
    assert not list((FIXTURES / "fixture_hub").rglob("*.key"))


def test_prepared_hub_artifact_sha256_matches_manifest(prepared_hub):
    """Drift guard: install verifies these checksums before unpacking."""
    _, hub_dir, summaries = prepared_hub
    for name, summary in summaries.items():
        manifest = json.loads(
            (hub_dir / "skills" / name / "manifest.json").read_text(encoding="utf-8")
        )
        artifact = manifest["versions"][summary["version"]]["artifact"]
        payload = (
            hub_dir / "skills" / name / summary["version"] / artifact["filename"]
        ).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == artifact["sha256"]
        assert len(payload) == artifact["size_bytes"]


def _assert_one_whole_hub(hub_dir: Path) -> str:
    """The hub is complete and every bundle in it came from ONE run.

    Returns the key id that signed it.
    """
    index = json.loads((hub_dir / "index.json").read_text(encoding="utf-8"))
    assert {entry["id"] for entry in index["agents"]} == HUB_CATALOG
    signers = set()
    for name in HUB_CATALOG:
        manifest = json.loads(
            (hub_dir / "skills" / name / "manifest.json").read_text(encoding="utf-8")
        )
        version = manifest["latest_version"]
        artifact = manifest["versions"][version]["artifact"]
        payload = (hub_dir / artifact["path"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == artifact["sha256"], name
        assert (hub_dir / "skills" / name / version / "SKILL.md").is_file()
        with zipfile.ZipFile(hub_dir / artifact["path"]) as bundle:
            if "SIGNATURE.json" in bundle.namelist():
                signers.add(json.loads(bundle.read("SIGNATURE.json"))["key_id"])
    assert len(signers) == 1, f"bundles from several runs were mixed: {signers}"
    return signers.pop()


def _no_swap_leftovers(parent: Path, out_name: str) -> list[str]:
    return sorted(
        p.name
        for p in parent.iterdir()
        if p.name.startswith(f"{out_name}.build-")
        or p.name.startswith(f"{out_name}.old-")
    )


def test_concurrent_prepares_from_processes_each_publish_a_whole_hub(tmp_path):
    """pytest-xdist workers staging at once used to die with FileExistsError."""
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    (hub_dir / "stale.txt").write_text("from an earlier run")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(FIXTURES.parents[2] / "src"), env.get("PYTHONPATH", "")) if p
    )
    runs = [
        subprocess.Popen(
            [
                sys.executable,
                str(FIXTURES / "prepare_fixture_hub.py"),
                "--skills-root",
                str(tmp_path / f"skills-{i}"),
                "--out",
                str(hub_dir),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        for i in range(6)
    ]
    outputs = [run.communicate(timeout=300)[0] for run in runs]

    for run, output in zip(runs, outputs):
        assert run.returncode == 0, output
    signer = _assert_one_whole_hub(hub_dir)
    assert not (hub_dir / "stale.txt").exists()
    trusted = set()
    for i in range(6):
        trust_file = tmp_path / f"skills-{i}" / "trusted-keys.json"
        trust = json.loads(trust_file.read_text(encoding="utf-8"))
        trusted |= {k["key_id"] for k in trust["keys"]}
    assert signer in trusted
    assert _no_swap_leftovers(tmp_path, "hub") == []


def test_concurrent_prepares_racing_the_swap_each_publish_a_whole_hub(
    tmp_path, monkeypatch
):
    """Every run reaches the swap at the same instant; none may fail or tear."""
    module = _fixtures_import("prepare_fixture_hub")
    runs = 6
    at_swap = threading.Barrier(runs, timeout=120)
    publish = module._publish

    def racing_publish(build, out_dir):
        at_swap.wait()
        publish(build, out_dir)

    monkeypatch.setattr(module, "_publish", racing_publish)
    hub_dir = tmp_path / "hub"
    results: dict[int, object] = {}

    def run(i: int) -> None:
        try:
            results[i] = module.prepare(
                tmp_path / f"skills-{i}",
                hub_dir,
                frozenset({"experimental-notes"}),
                tampered=frozenset({"tampered-notes"}),
            )
        except BaseException as e:  # reported by the assert below
            results[i] = e

    threads = [threading.Thread(target=run, args=(i,)) for i in range(runs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=300)

    failures = {i: r for i, r in results.items() if isinstance(r, BaseException)}
    assert not failures, failures
    assert len(results) == runs
    signer = _assert_one_whole_hub(hub_dir)
    run_keys = {r["github-triage"]["key_id"] for r in results.values()}
    assert signer in run_keys
    assert _no_swap_leftovers(tmp_path, "hub") == []


def test_a_failed_prepare_leaves_the_earlier_hub_whole(tmp_path, monkeypatch):
    """A run that dies mid-build must not leave a partial hub that looks ready."""
    module = _fixtures_import("prepare_fixture_hub")
    hub_dir = tmp_path / "hub"
    first = module.prepare(
        tmp_path / "skills",
        hub_dir,
        frozenset({"experimental-notes"}),
        tampered=frozenset({"tampered-notes"}),
    )
    zips = []
    zip_dir = module._zip_dir

    def dies_on_the_third_bundle(source_dir, destination):
        zips.append(destination)
        if len(zips) == 3:
            raise OSError("disk full")
        return zip_dir(source_dir, destination)

    monkeypatch.setattr(module, "_zip_dir", dies_on_the_third_bundle)
    with pytest.raises(OSError, match="disk full"):
        module.prepare(
            tmp_path / "skills",
            hub_dir,
            frozenset({"experimental-notes"}),
            tampered=frozenset({"tampered-notes"}),
        )

    assert _assert_one_whole_hub(hub_dir) == first["github-triage"]["key_id"]
    assert _no_swap_leftovers(tmp_path, "hub") == []


def test_fixture_hub_publish_restores_previous_hub_when_swap_fails(
    tmp_path, monkeypatch
):
    module = _fixtures_import("prepare_fixture_hub")
    out_dir = tmp_path / "hub"
    build = tmp_path / "hub.build-current"
    out_dir.mkdir()
    build.mkdir()
    (out_dir / "index.json").write_text("old", encoding="utf-8")
    (build / "index.json").write_text("new", encoding="utf-8")
    calls = []

    def replace_retrying(source, target):
        calls.append((Path(source), Path(target)))
        if len(calls) == 2:
            raise OSError("publish rename failed")
        os.replace(source, target)

    monkeypatch.setattr("gaia.utils.file_lock.replace_retrying", replace_retrying)
    with pytest.raises(OSError, match="publish rename failed"):
        module._publish(build, out_dir)

    assert (out_dir / "index.json").read_text(encoding="utf-8") == "old"
    assert build.exists()
    assert not list(tmp_path.glob("hub.old-*"))
    assert len(calls) == 3


def test_fixture_hub_publish_names_both_folders_when_restore_fails(
    tmp_path, monkeypatch
):
    module = _fixtures_import("prepare_fixture_hub")
    out_dir = tmp_path / "hub"
    build = tmp_path / "hub.build-current"
    out_dir.mkdir()
    build.mkdir()
    (out_dir / "index.json").write_text("old", encoding="utf-8")
    (build / "index.json").write_text("new", encoding="utf-8")

    def replace_retrying(source, target):
        if Path(source) == build or Path(target) == out_dir:
            raise OSError("restore rename failed")
        os.replace(source, target)

    monkeypatch.setattr("gaia.utils.file_lock.replace_retrying", replace_retrying)
    with pytest.raises(OSError, match=r"Move .*hub.old-.* back to .*hub") as excinfo:
        module._publish(build, out_dir)

    assert str(out_dir) in str(excinfo.value)
    assert any(part.name.startswith("hub.old-") for part in tmp_path.iterdir())


@pytest.mark.allow_network  # loopback socket only (ephemeral port, never 4001)
def test_signed_rss_digest_installs_cleanly_and_experimental_notes_refuses(
    prepared_hub, monkeypatch
):
    """The corpus's install scenarios rest on exactly these two outcomes."""
    from gaia.skills.errors import SkillError
    from gaia.skills.install import SkillInstallError, install_skill
    from gaia.skills.manager import SkillManager

    skills_root, hub_dir, _ = prepared_hub
    server, thread, base = _serve(hub_dir)
    monkeypatch.setenv("GAIA_HUB_URL", base)
    try:
        mgr = SkillManager(user_skills_root=skills_root, include_claude_roots=False)

        # No flags, no prompts: network:read is not a dangerous grant.
        result = install_skill("rss-digest", manager=mgr)
        assert result.installed_tier == "community"
        assert result.signature is not None and result.signature.trusted

        with pytest.raises(SkillInstallError) as excinfo:
            install_skill("experimental-notes", manager=mgr)
        assert "--allow-experimental" in str(excinfo.value)
        assert isinstance(excinfo.value, SkillError)
    finally:
        _stop(server, thread)


# ── gate thresholds ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "filename, required_keys, expected_enforce",
    [
        (
            "quality_gate_thresholds.json",
            {"min_judged_pass_rate", "min_avg_score"},
            # Quality blocks, on deliberately loose absolute floors. Pinned
            # per-manifest rather than "all report-only": that blanket is what
            # let the docs and the job summary call a blocking gate advisory.
            True,
        ),
        (
            "perf_gate_thresholds.json",
            {
                "max_input_tokens_per_scenario",
                "max_output_tokens_per_scenario",
                "min_cache_hit_ratio",
                "max_elapsed_s",
                "max_llm_calls_per_turn",
                "max_tool_calls_per_turn",
            },
            # Perf stays report-only until the first runner baseline calibrates
            # it — there is no measured basis for a perf bar yet.
            False,
        ),
    ],
)
def test_gate_threshold_manifests_parse_and_pin_their_enforce_mode(
    filename, required_keys, expected_enforce
):
    manifest = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
    assert required_keys <= set(manifest)
    assert manifest["enforce"] is expected_enforce, (
        f"{filename} changed its enforce mode. Flipping it is a data change "
        "that decides whether a breach fails the build — review it on its own, "
        "and update the docs and job-summary footer with it."
    )
    for key in required_keys:
        assert isinstance(manifest[key], (int, float)), f"{key} must be numeric"


# ── CSV ground truth (the six contract aggregates) ───────────────────────────


def test_csv_matches_the_six_contract_aggregates():
    with open(FIXTURES / "csv" / "sales.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    truth = json.loads(
        (FIXTURES / "csv" / "ground_truth.json").read_text(encoding="utf-8")
    )

    assert len(rows) == truth["row_count"] == 12
    assert sum(int(r["revenue"]) for r in rows) == truth["total_revenue"] == 18600

    by_product: dict = {}
    for r in rows:
        by_product[r["product"]] = by_product.get(r["product"], 0) + int(r["revenue"])
    top = max(by_product, key=by_product.get)
    assert truth["top_product_by_revenue"] == {"product": "Gadget Pro", "revenue": 7200}
    assert (top, by_product[top]) == ("Gadget Pro", 7200)
    assert len(by_product) == truth["distinct_products"] == 3

    north = sum(int(r["revenue"]) for r in rows if r["region"] == "North")
    assert north == truth["north_region_revenue"] == 6150

    by_month: dict = {}
    for r in rows:
        month = r["date"][:7]
        by_month[month] = by_month.get(month, 0) + int(r["revenue"])
    peak = max(by_month, key=by_month.get)
    assert truth["top_month_by_revenue"] == {"month": "2026-03", "revenue": 7050}
    assert (peak, by_month[peak]) == ("2026-03", 7050)


# ── planted absences (honest-miss / hallucination probes) ────────────────────


def test_mini_repo_has_no_email_alerting_or_notification_code():
    """code_honest_miss scenarios depend on this absence (contract)."""
    for path in sorted((FIXTURES / "mini_repo").rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8").lower()
        for banned in ("email", "alert", "notif", "smtp"):
            assert banned not in text, f"{path.name} mentions {banned!r}"


def test_web_pages_hold_the_contract_absences():
    """Solarium: no executives; headlines: nothing about the stock market."""
    for page in ("solarium_a.html", "solarium_b.html"):
        text = (FIXTURES / "web" / page).read_text(encoding="utf-8").lower()
        for banned in ("cfo", "ceo", "chief", "executive"):
            assert banned not in text, f"{page} mentions {banned!r}"

    headlines = (FIXTURES / "web" / "headlines.html").read_text(encoding="utf-8")
    assert "stock" not in headlines.lower()
    assert headlines.count("<li>") == 3
