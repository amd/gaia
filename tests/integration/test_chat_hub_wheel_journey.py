# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Install core and the Hub wrapper without checkout imports, then run native chat.

The native build job supplies GAIA_TEST_GAIACPP. This exercises both a plain
core install and the active environment .pth produced by Hub installs (#2358).
Only the model server and the Hub download are simulated.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.hub import installer as hub_installer
from installer.core.smoke_test import Smoke
from tests.fixtures.wheel_builder import (
    build_fixture_wheel_bytes,
    build_wheel_fetcher,
    build_wheel_manifest,
)
from tests.integration.harness_contract.world import REPO, World, gaiacpp_binary


def _wheel(project, out):
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(project)],
        check=True,
        timeout=180,
    )
    (wheel,) = out.glob("*.whl")
    return wheel


@pytest.mark.integration
def test_clean_core_only_init_then_chat_journey(tmp_path, monkeypatch):
    binary = gaiacpp_binary()
    assert binary, "Build gaiacpp or set GAIA_TEST_GAIACPP to the native executable"
    world = World(tmp_path, source_agent=False)
    core = _wheel(REPO, tmp_path / "core")
    wrapper = _wheel(REPO / "hub/agents/gaia/python", tmp_path / "wrapper")
    venv = tmp_path / "env"
    subprocess.run(
        ["uv", "venv", "--python", sys.executable, str(venv)], check=True, timeout=60
    )
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    python = scripts / f"python{suffix}"
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), str(core)],
        check=True,
        timeout=300,
    )
    # Check the private service protocol before adding the wrapper or extras.
    services = Smoke(python, world.work)
    services.native_services(workbook=False)
    assert not services.failures, services.failures

    env = world.env(PYTHONPATH="", VIRTUAL_ENV=str(venv), GAIA_GAIACPP_PATH=str(binary))
    env["PATH"] = os.pathsep.join([str(scripts), env["PATH"]])

    def run(program, *args, stdin=""):
        result = subprocess.run(
            [scripts / (program + suffix), *args],
            env=env,
            input=stdin,
            cwd=world.work,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        return result.stdout

    # A missing package in setup.py is invisible to editable installs.
    purelib = Path(
        run(
            "python",
            "-I",
            "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))",
        ).strip()
    )
    run(
        "python",
        "-I",
        "-c",
        "import importlib.util; assert importlib.util.find_spec('gaiapy') is None",
    )
    run(
        "python",
        "-I",
        "-c",
        "from gaia.eval.retrieval.harness import agent_query_tool; "
        "assert agent_query_tool(None)('empty index')['status'] == 'no_documents'",
    )
    assert "query_documents" in run("gaia", "chat", "--list-tools")

    # The Hub wheel must be importable by a fresh interpreter via its .pth
    # alone, without manually adding the install directory to PYTHONPATH.
    data = wrapper.read_bytes()
    version = wrapper.name.split("-")[1]
    url = "https://hub.test"
    manifest, artifact = build_wheel_manifest(
        "gaia", version, data, dist_name="gaia-agent-gaia"
    )
    root = world.gaia_home / "agents"
    # --target resolves its own dependencies. Test the same core build even
    # before this version is available on PyPI.
    constraint = tmp_path / "core.txt"
    constraint.write_text(f"amd-gaia @ {core.as_uri()}\n", encoding="utf-8")
    monkeypatch.setenv("UV_CONSTRAINT", str(constraint))
    monkeypatch.setenv("PIP_CONSTRAINT", str(constraint))
    result = hub_installer.install(
        "gaia",
        manifest=manifest,
        base_url=url,
        fetcher=build_wheel_fetcher(url, artifact, data, "gaia"),
        install_root=root,
        active_env_site_packages=purelib,
    )
    assert result.hot_registered is False
    agent = root / "gaia/site-packages/gaiapy/agent.py"
    assert agent.is_file()
    # Use the same credential-free startup check as the frozen release gate.
    run(
        "python",
        "-I",
        "-c",
        "import runpy, sys; "
        "smoke = runpy.run_path(sys.argv[1]); "
        "assert smoke['check_claude_missing_key'](sys.executable, '-I', '-m', 'gaiapy')",
        str(REPO / "hub/agents/gaia/python/packaging/smoke_test.py"),
    )
    model = "Gemma-4-E4B-it-GGUF"
    world.play([{"when": "wheel journey", "then": "Installed engine answered."}])
    try:
        port = world.start_model_server(models=[model])
        env.update(
            LEMONADE_BASE_URL=f"http://127.0.0.1:{port}/api/v1",
            LEMONADE_API_KEY=world.api_key,
        )
        run("gaia", "init", "--profile", "chat", "--skip-models", "--yes", "--remote")
        assert agent.is_file()
        # Chat installs [rag], including openpyxl. Require the same dated
        # workbook reply here as in the frozen desktop distribution.
        services.native_services()
        assert not services.failures, services.failures
        assert "Installed engine answered." in run(
            "gaia",
            "chat",
            "-q",
            "wheel journey",
            "--model",
            model,
            "--no-lemonade-check",
        )
        run(
            "python",
            "-I",
            "-c",
            "import importlib.util, gaiapy, gaia.gaiacpp_client as client; "
            "assert importlib.util.find_spec('gaia_reference') is None; "
            "assert gaiapy.Session is client.Session; "
            "from gaia.agents.registry import AgentRegistry, flagship_factory; "
            "assert gaiapy.build_gaia().factory is flagship_factory; "
            "registry = AgentRegistry(); registry.discover_installed_agents(); "
            "assert isinstance(registry.create_agent('chat'), client.GaiaAgent); "
            f"result = gaiapy.run('wheel journey', model={model!r}, timeout=60); "
            "assert result.answer == 'Installed engine answered.', result.record",
        )
        events = run(
            "python",
            "-I",
            "-m",
            "gaiapy.entry",
            "--json-events",
            "--model",
            model,
            stdin=json.dumps({"gaia_control": "list_tools"}) + "\n",
        )
        assert any(
            "query_documents" in json.loads(line).get("tools_info", {})
            for line in events.splitlines()
        ), events
        assert len(world.chats()) >= 2
    finally:
        world.stop_model_server()


@pytest.mark.integration
def test_normal_upgrade_removes_legacy_agent(tmp_path):
    # Installing the candidate wheel by path forces a replacement even at
    # the same version. Users upgrading by name can keep the old Python loop.
    legacy = tmp_path / "gaia_agent_gaia-0.3.14-py3-none-any.whl"
    legacy.write_bytes(
        build_fixture_wheel_bytes(
            dist_name="gaia-agent-gaia",
            version="0.3.14",
            module_name="gaiapy",
            entry_point_group="gaia.agent",
            entry_point_name="gaia",
            entry_point_target="gaiapy:build_gaia",
            module_source="",
            extra_modules={"interactive.py": "# legacy Python loop"},
        )
    )
    binary = gaiacpp_binary()
    assert binary, "Build gaiacpp or set GAIA_TEST_GAIACPP to the native executable"
    world = World(tmp_path, source_agent=False)
    core = _wheel(REPO, tmp_path / "core")
    candidate = _wheel(REPO / "hub/agents/gaia/python", tmp_path / "wrapper")
    venv = tmp_path / "upgrade"
    subprocess.run(
        ["uv", "venv", "--python", sys.executable, str(venv)], check=True, timeout=60
    )
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    pip = ["uv", "pip", "install", "--python", str(python)]
    # Use the public wheel. A local 0.28.2 build can already contain the SDK.
    old = "amd-gaia==0.28.2"
    subprocess.run([*pip, old, str(legacy)], check=True, timeout=180)
    assert not list(venv.rglob("gaia/gaiacpp_client/__init__.py"))
    (agent,) = venv.rglob("gaiapy/interactive.py")

    rejected = subprocess.run(
        [*pip, "--dry-run", old, str(candidate)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert rejected.returncode != 0
    assert old in rejected.stderr and "amd-gaia>=" in rejected.stderr, rejected.stderr

    # The old wheel does not require packaging. Make the new dependency
    # available in the offline index without installing it into the old venv.
    # Otherwise the resolver can silently retain both old distributions.
    subprocess.run(
        [
            "uv",
            "tool",
            "run",
            "--from",
            "pip",
            "pip",
            "download",
            "--only-binary=:all:",
            "--no-deps",
            "--dest",
            str(core.parent),
            "packaging>=22.0",
        ],
        check=True,
        timeout=120,
    )

    # Ask for just the wrapper by name. Its dependency must force the core upgrade.
    subprocess.run(
        [
            *pip,
            "--upgrade-package",
            "gaia-agent-gaia",
            "--no-index",
            "--find-links",
            str(candidate.parent),
            "--find-links",
            str(core.parent),
            "gaia-agent-gaia",
        ],
        check=True,
        timeout=120,
    )
    assert not agent.exists()
    subprocess.run(
        ["uv", "pip", "check", "--python", str(python)], check=True, timeout=60
    )
    model = "Gemma-4-E4B-it-GGUF"
    world.play([{"when": "upgrade journey", "then": "Upgraded engine answered."}])
    try:
        port = world.start_model_server(models=[model])
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "from importlib.metadata import version\n"
                "from gaia.gaiacpp_client import Session\n"
                "import gaiapy\n"
                f"assert version('amd-gaia') == {core.name.split('-')[1]!r}\n"
                f"assert version('gaia-agent-gaia') == gaiapy.__version__ == {candidate.name.split('-')[1]!r}\n"
                "assert gaiapy.Session is Session\n"
                f"with gaiapy.Session(model={model!r}) as agent:\n"
                "    assert agent.ask('upgrade journey', timeout=60).answer == 'Upgraded engine answered.'",
            ],
            cwd=world.work,
            env=world.env(
                PYTHONPATH="",
                VIRTUAL_ENV=str(venv),
                GAIA_GAIACPP_PATH=str(binary),
                LEMONADE_BASE_URL=f"http://127.0.0.1:{port}/api/v1",
                LEMONADE_API_KEY=world.api_key,
            ),
            check=True,
            timeout=120,
        )
    finally:
        world.stop_model_server()
