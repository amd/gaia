# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""util/run_eval_lane.py sets a local run up the way eval_flagship.yml does.

The two drifts worth a test are the harmful ones: a gaia_* lane with the real
gh on PATH while tool calls are auto-approved, and a backend started from the
checkout instead of the staged fixtures the scenarios name.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "util"))
_spec = importlib.util.spec_from_file_location(
    "run_eval_lane", REPO_ROOT / "util" / "run_eval_lane.py"
)
run_eval_lane = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval_lane)


def test_a_gaia_lane_runs_the_fake_gh_from_the_staged_fixtures(tmp_path):
    p = run_eval_lane.plan(
        ["gaia_memory", "gaia_honesty"], tmp_path, 4200, tmp_path / "agent"
    )

    assert p["env"]["GAIA_AUTO_APPROVE_TOOLS"] == "1"
    first_on_path = p["env"]["PATH"].split(os.pathsep)[0]
    assert first_on_path == str(tmp_path / ".gaia-eval-bin")
    assert p["cwd"] == tmp_path / "gaia-eval"
    assert p["env"]["GAIA_EVAL_ROOT"] == str(tmp_path / "gaia-eval")
    assert p["env"]["GIT_CEILING_DIRECTORIES"] == str(tmp_path)
    assert p["extra_args"] == [
        "--exclude-tag",
        "live",
    ]
    assert p["env"]["GAIA_MEMORY_DISABLED"] == "0"


def test_a_plain_lane_gets_no_auto_approval_and_no_memory(tmp_path):
    p = run_eval_lane.plan(["tool_selection"], tmp_path, 4200, tmp_path / "agent")

    assert "GAIA_AUTO_APPROVE_TOOLS" not in p["env"]
    assert "PATH" not in p["env"]
    assert "GAIA_EVAL_ROOT" not in p["env"]
    assert p["cwd"] == tmp_path / "agent"
    assert p["env"]["GAIA_MEMORY_DISABLED"] == "1"
    assert not p["memory"]


def _fetch(url):
    import urllib.request

    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.status, resp.read()


@pytest.mark.allow_network
def test_two_runs_serve_their_own_hub_on_their_own_port(tmp_path):
    hubs = []
    for name in ("run-a", "run-b"):
        hub = tmp_path / name / "fixture-hub"
        hub.mkdir(parents=True)
        (hub / "index.json").write_text(json.dumps({"run": name}))
        hubs.append(hub)
    servers = [run_eval_lane.start_fixture_server(hub) for hub in hubs]
    try:
        ports = [server.server_address[1] for server in servers]
        assert len(set(ports)) == 2 and 8765 not in ports
        for name, port in zip(("run-a", "run-b"), ports):
            env = run_eval_lane.fixture_server_env(port)
            assert env["GAIA_EVAL_FIXTURE_PORT"] == str(port)
            status, body = _fetch(env["GAIA_HUB_URL"] + "/index.json")
            assert status == 200 and json.loads(body) == {"run": name}
            status, _ = _fetch(f"http://127.0.0.1:{port}/atlas.html")
            assert status == 200
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def test_every_ci_lane_resolves():
    # Read the lanes from the file so splitting or renaming one can't strand this test.
    lanes = [
        entry["lane"]
        for entry in json.loads(run_eval_lane.LANES_FILE.read_text(encoding="utf-8"))[
            "lanes"
        ]
    ]
    assert lanes
    for lane in lanes:
        assert run_eval_lane.lane_categories(lane)


def test_an_unknown_lane_names_the_real_ones():
    with pytest.raises(SystemExit, match="gaia-signal"):
        run_eval_lane.lane_categories("no-such-lane")


def test_each_category_gets_an_empty_home_with_the_staged_skills(tmp_path):
    staged = tmp_path / "_staged"
    (staged / "skills" / "word-count").mkdir(parents=True)
    (staged / "skills" / "trusted-keys.json").write_text("{}")

    env = run_eval_lane.category_home(tmp_path / "gaia_memory", staged)

    home = tmp_path / "gaia_memory"
    assert env["GAIA_HOME"] == str(home)
    assert env["GAIA_MEMORY_DB"] == str(home / "memory.db")
    assert env["GAIA_CONFIG_DIR"] == str(home)
    assert env["GAIA_DAEMON_HOME"] == str(home / "host")
    assert (home / "skills" / "trusted-keys.json").is_file()
    assert not (home / "memory.db").exists()


def test_agent_model_is_the_default_model_the_backend_resolves(tmp_path):
    import subprocess

    from gaia.llm.lemonade_client import GPT_OSS_20B_MODEL_NAME

    env = run_eval_lane.category_home(tmp_path / "gaia_core", tmp_path / "_staged")
    run_eval_lane.write_agent_model(tmp_path / "gaia_core", GPT_OSS_20B_MODEL_NAME)

    resolved = subprocess.run(
        [
            sys.executable,
            "-c",
            "from gaia.llm.lemonade_client import resolve_default_chat_model as r;"
            "print(r())",
        ],
        env={
            **{k: v for k, v in os.environ.items() if k != "GAIA_CONFIG_FILE"},
            **env,
            "PYTHONPATH": str(REPO_ROOT / "src"),
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert resolved == GPT_OSS_20B_MODEL_NAME


def test_a_category_home_that_already_exists_is_refused(tmp_path):
    # A reused home is exactly how one run's memory reaches the next.
    (tmp_path / "gaia_rag").mkdir()

    with pytest.raises(SystemExit, match="already exists"):
        run_eval_lane.category_home(tmp_path / "gaia_rag", tmp_path / "_staged")


def test_children_import_this_checkout_first():
    env = run_eval_lane.pin_checkout({"PYTHONPATH": "/elsewhere"})

    entries = env["PYTHONPATH"].split(os.pathsep)
    assert entries[0] == str(REPO_ROOT / "src")
    assert str(REPO_ROOT / "hub" / "agents" / "gaia" / "python") in entries
    assert entries[-1] == "/elsewhere"
    run_eval_lane.require_checkout_imports({**os.environ, **env})


def test_an_agent_package_from_another_checkout_is_refused(tmp_path):
    for name in run_eval_lane.ANCHOR_MODULES:
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text("")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    env.pop("GAIA_ALLOW_EXTERNAL_IMPORTS", None)

    with pytest.raises(SystemExit, match="gaiapy ->"):
        run_eval_lane.require_checkout_imports(env)

    run_eval_lane.require_checkout_imports({**env, "GAIA_ALLOW_EXTERNAL_IMPORTS": "1"})


def test_an_installed_copy_inside_the_checkout_is_not_the_source(tmp_path, monkeypatch):
    """A venv under the repo can carry an earlier GAIA release."""
    monkeypatch.setattr(run_eval_lane, "REPO_ROOT", tmp_path)
    installed = tmp_path / ".venv" / "site-packages"
    for name in run_eval_lane.ANCHOR_MODULES:
        (installed / name).mkdir(parents=True)
        (installed / name / "__init__.py").write_text("")
    env = {**os.environ, "PYTHONPATH": str(installed)}
    env.pop("GAIA_ALLOW_EXTERNAL_IMPORTS", None)

    with pytest.raises(SystemExit, match="gaia ->") as error:
        run_eval_lane.require_checkout_imports(env)
    assert "gaiapy ->" in str(error.value)


class _FakeSubprocess:
    """Stands in for ``subprocess`` in run_eval_lane: the eval writes a scorecard."""

    PIPE = STDOUT = None

    def __init__(self, run_dir, statuses):
        self.run_dir = run_dir
        self.statuses = statuses
        self.commands = []

    def run(self, cmd, **kwargs):
        self.commands.append(list(cmd))
        if cmd[:5] == [*run_eval_lane.GAIA_CLI, "eval", "agent"]:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            (self.run_dir / "scorecard.json").write_text(
                json.dumps(
                    {
                        "scenarios": [
                            {"scenario_id": f"s{i}", "status": status}
                            for i, status in enumerate(self.statuses)
                        ]
                    }
                )
            )
            kwargs["stdout"].write(f"Results: x\nOutput: {self.run_dir}\n")
        return type("Done", (), {"returncode": 0})()

    def Popen(self, *_args, **_kwargs):  # noqa: N802 - mirrors subprocess
        return type("Proc", (), {"pid": 1, "poll": lambda self: None})()


def _run_one_category(tmp_path, monkeypatch, statuses):
    category = "error_recovery"
    p = run_eval_lane.plan([category], tmp_path, 4200, tmp_path / "agent")
    homes = tmp_path / "out" / "gaia-homes"
    env = {
        **os.environ,
        **p["env"],
        **run_eval_lane.category_home(homes / category, homes / "_staged"),
    }
    (homes / category / "gaia_chat.db").write_text("chat history")
    health = iter([False, True])
    monkeypatch.setattr(run_eval_lane, "_get", lambda _url: next(health))
    monkeypatch.setattr(run_eval_lane, "_stop_tree", lambda _proc: None)
    monkeypatch.setattr(run_eval_lane, "_require_empty_memory", lambda *_a: None)
    fake = _FakeSubprocess(tmp_path / "results" / "eval-1", statuses)
    monkeypatch.setattr(run_eval_lane, "subprocess", fake)
    args = type(
        "Args", (), {"port": 4200, "judge_model": "m", "out": tmp_path / "out"}
    )()
    run_eval_lane._run_category(category, env, p, args)
    return homes / category, tmp_path / "out" / "kept-homes" / category, fake


def test_a_category_with_failures_keeps_its_gaia_home(tmp_path, monkeypatch):
    home, kept, _ = _run_one_category(tmp_path, monkeypatch, ["PASS", "TIMEOUT"])

    assert not home.exists()
    assert (kept / "gaia_chat.db").read_text() == "chat history"


def test_a_category_that_passed_cleans_its_gaia_home_up(tmp_path, monkeypatch):
    home, kept, _ = _run_one_category(
        tmp_path, monkeypatch, ["PASS", "SKIPPED_NO_DOCUMENT"]
    )

    assert not home.exists()
    assert not kept.exists()


def test_scenarios_are_routed_to_the_category_that_holds_them():
    found = run_eval_lane.scenarios_by_category(
        ["gaia_skills_tasks", "gaia_skills_selection"],
        ["task_rss_digest,select_none_fits"],
    )
    assert found == {
        "gaia_skills_tasks": ["task_rss_digest"],
        "gaia_skills_selection": ["select_none_fits"],
    }


def test_a_scenario_outside_the_selected_categories_fails_loudly():
    with pytest.raises(SystemExit, match="not in the selected categories"):
        run_eval_lane.scenarios_by_category(["gaia_skills_tasks"], ["select_none_fits"])


# ---------------------------------------------------------------- --harness


def test_no_harness_changes_nothing():
    assert run_eval_lane.harness_setup(None, None) == {}


def test_an_unknown_harness_names_the_real_ones():
    with pytest.raises(SystemExit) as e:
        run_eval_lane.harness_setup("rust", None)
    assert "gaiapy" not in str(e.value) and "gaiacpp" in str(e.value)


def test_a_native_harness_needs_its_program(tmp_path):
    with pytest.raises(SystemExit, match="--harness-binary"):
        run_eval_lane.harness_setup("gaiacpp", None)
    with pytest.raises(SystemExit, match="not a file"):
        run_eval_lane.harness_setup("gaiacpp", tmp_path / "missing")


@pytest.mark.parametrize("name", ["gaiacpp", "gaiapy"])
def test_gaiacpp_is_found_where_the_daemon_looks_first(tmp_path, name):
    binary = tmp_path / "gaiacpp"
    binary.write_bytes(b"")
    assert run_eval_lane.harness_setup(name, binary) == {
        "GAIA_GAIACPP_PATH": str(binary.resolve())
    }


def test_a_harness_not_yet_offered_is_named_for_the_eval_only():
    # gaiacode can't run in this checkout yet, so the lane says so instead of
    # quietly scoring another harness.
    with pytest.raises(SystemExit, match="can't start gaiacode yet"):
        run_eval_lane.harness_setup("gaiacode", None)


def test_the_harness_is_written_beside_the_agent_model(tmp_path):
    run_eval_lane.category_home(tmp_path / "gaia_code", tmp_path / "_staged")
    run_eval_lane.write_agent_model(tmp_path / "gaia_code", "Gemma-4-E4B-it-GGUF")
    run_eval_lane.write_config_keys(tmp_path / "gaia_code", flagship_agent="gaiacpp")

    saved = json.loads((tmp_path / "gaia_code" / "config.json").read_text())
    assert saved == {
        "default_model": "Gemma-4-E4B-it-GGUF",
        "flagship_agent": "gaiacpp",
    }


def test_provider_fault_proxy_requires_the_lemonade_url():
    env = {}
    with pytest.raises(SystemExit, match="LEMONADE_BASE_URL"):
        run_eval_lane.start_provider_fault_proxy(env)
    # No guessed upstream is written into the lane environment.
    assert "LEMONADE_BASE_URL" not in env
    assert "GAIA_PROVIDER_FAULT_URL" not in env


def test_provider_fault_proxy_rejects_a_blank_lemonade_url():
    with pytest.raises(SystemExit, match="LEMONADE_BASE_URL"):
        run_eval_lane.start_provider_fault_proxy({"LEMONADE_BASE_URL": "  "})


def test_provider_fault_proxy_uses_the_named_upstream(monkeypatch):
    started = {}

    class FakeProxy:
        url = "http://127.0.0.1:9999"
        upstream_origin = "http://127.0.0.1:13305"

        def __init__(self, upstream):
            started["upstream"] = upstream

        def start(self):
            pass

    fake_module = type(
        "FakeModule",
        (),
        {
            "ProviderFaultProxy": FakeProxy,
            "PROVIDER_FAULT_URL_ENV": "GAIA_PROVIDER_FAULT_URL",
        },
    )
    monkeypatch.setattr(run_eval_lane, "_load_provider_fault", lambda: fake_module)
    env = {"LEMONADE_BASE_URL": "http://127.0.0.1:13305"}
    proxy = run_eval_lane.start_provider_fault_proxy(env)
    assert started["upstream"] == "http://127.0.0.1:13305"
    assert env["LEMONADE_BASE_URL"] == proxy.url
    assert env["GAIA_PROVIDER_FAULT_URL"] == proxy.url


def test_the_eval_runs_the_checked_checkout_not_the_gaia_on_path(tmp_path, monkeypatch):
    # An installed GAIA earlier on PATH has no eval/ and fails every category.
    _home, _kept, fake = _run_one_category(tmp_path, monkeypatch, ["PASS"])

    gaia_calls = [cmd for cmd in fake.commands if "eval" in cmd or "daemon" in cmd]
    assert gaia_calls
    for cmd in gaia_calls:
        assert cmd[:3] == [sys.executable, "-m", "gaia.cli"]
