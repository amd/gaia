# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Native package helper delegates only audited operations."""

import base64
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from gaia.skill_service import SkillService
from gaia.skills import hub, install

_REMOVED_LABEL = re.compile(r"\b(?:hub|catalog)\b", re.IGNORECASE)


@pytest.fixture
def packages(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(tmp_path / "work"))
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return SkillService()


def test_service_refuses_other_methods_and_offline_fetches(packages, tmp_path):
    params = {"args": {}, "online": False, "cwd": str(tmp_path)}
    with pytest.raises(ValueError, match="Unsupported"):
        packages.dispatch("load_skill", params)
    with pytest.raises(PermissionError, match="Internet"):
        packages.dispatch("search_skill_hub", params)
    with pytest.raises(ValueError, match="whitespace"):
        packages.dispatch("remove_skill", {**params, "args": {"name": "notes "}})
    params["args"] = {"source": "https://example.org/skill"}
    with pytest.raises(PermissionError, match="Internet"):
        packages.dispatch("capture_skill", params)
    params["args"] = {"source": str(tmp_path)}
    result = packages.dispatch("capture_skill", params)
    assert result["status"] == "error" and "GAIA_ALLOWED_PATHS" in result["error"]


@pytest.mark.parametrize("tool", ["search_skill_hub", "install_skill", "remove_skill"])
def test_skill_descriptions_use_the_names_users_see(packages, tool):
    description = packages._tools[tool]["description"].lower()
    assert "skill" in description
    assert not _REMOVED_LABEL.search(description)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (None, "connection refused"),
        (b"{", "invalid JSON"),
        (b"{}", "missing its 'name'"),
        (b'{"name":"example"}', "no published versions"),
        (b'{"name":"example","versions":{"1.0.0":{}}}', "cannot be verified"),
    ],
)
def test_install_reports_manifest_failures_in_chat(packages, monkeypatch, body, reason):
    server = "https://skills.invalid"
    monkeypatch.setenv("GAIA_HUB_URL", server)
    get = Mock(return_value=Mock(content=body))
    if body is None:
        get.side_effect = requests.ConnectionError(reason)
    monkeypatch.setattr(requests, "get", get)

    failed = packages.dispatch(
        "install_skill", {"args": {"name": "example"}, "online": True}
    )
    get.assert_called_once()
    assert get.call_args.args[0] == f"{server}/skills/example/manifest.json"
    assert failed["status"] == "error"
    message = failed["error"]
    assert "example" in message and reason in message
    assert not _REMOVED_LABEL.search(message)
    if body is None:
        assert "GAIA_HUB_URL" in message


def test_catalog_offline_warning_and_install_verification(packages, monkeypatch):
    monkeypatch.setattr(
        hub,
        "search_skills",
        lambda query: SimpleNamespace(
            entries=[{"id": "example", "latest_version": "1.2.0"}],
            offline=True,
            generated_at="2026-01-02",
        ),
    )
    params = {"args": {"query": "example"}, "online": True}
    found = packages.dispatch("search_skill_hub", params)
    assert "offline" in found["warning"]
    assert "2026-01-02" in found["warning"]
    assert not _REMOVED_LABEL.search(found["warning"])
    assert found["results"][0]["version"] == "1.2.0"

    def refuse(reference, manager, confirm):
        assert reference == "example@1.2.0"
        assert not confirm("Grant dangerous permission")
        raise hub.SkillChecksumError("invalid checksum")

    monkeypatch.setattr(install, "install_skill", refuse)
    params["args"] = {"name": "example", "version": "1.2.0"}
    failed = packages.dispatch("install_skill", params)
    assert failed["status"] == "error"
    assert "invalid checksum" in failed["error"]
    assert "GAIA hub" not in failed["error"]
    assert "must not be obtained any other way" in failed["error"]
    assert "example" in packages._skills_failed_verification[1]


def call_tool(service, params):
    """One call as the native app makes it: checked, approved, run."""
    checked = service.dispatch("prepare_skill_tool", params)
    if "refused" in checked:
        return checked["refused"]
    return service.dispatch("run_skill_tool", {})


@pytest.fixture
def installed_tool(packages, tmp_path):
    from gaia.skills.drift import relock

    root = packages.skill_manager.user_root
    directory = root / "test-ledger"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        """---
name: test-ledger
description: Read a ledger
version: 1.0.0
metadata:
  gaia:
    tools:
      - name: check_ledger
        description: Check a ledger
        parameters:
          file_path:
            type: string
            required: true
---
Check a ledger.
""",
        encoding="utf8",
    )
    (directory / "tools.py").write_text(
        """from pathlib import Path
from gaia.agents.base.tools import tool
from gaia.skills.context import check_read
Path("imported").write_text("yes")
@tool
def check_ledger(file_path: str):
    return {"value": check_read(file_path).read_text()}
""",
        encoding="utf8",
    )
    relock(root)
    work = tmp_path / "work"
    (work / "ledger").write_text("confirmed")
    return {
        "args": {
            "skill": "test-ledger",
            "tool": "check_ledger",
            "arguments": {"file_path": "ledger"},
        },
        "online": True,
        "cwd": str(work),
        "directory": str(directory),
        "roots": [str(work)],
    }


def test_skill_tool_uses_bound_workspace_and_audited_bytes(packages, installed_tool):
    response = call_tool(packages, installed_tool)
    assert response == {
        "status": "success",
        "skill_tool": "test-ledger/check_ledger",
        "result": {"value": "confirmed"},
        "uncertain": [],
    }
    assert Path("imported").exists()


@pytest.fixture
def helper_tool(installed_tool):
    """The ledger skill, reading through a package it ships beside tools.py."""
    from gaia.skills.drift import relock

    directory = Path(installed_tool["directory"])
    package = directory / "ledgerkit"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "first.py").write_text("NAME = 'first'\n")
    (package / "second.py").write_text("NAME = 'second'\n")
    (directory / "tools.py").write_text(
        """import ledgerkit
from gaia.agents.base.tools import tool
@tool
def check_ledger(file_path: str):
    if file_path == "ledger":
        from ledgerkit import first as part
    elif file_path == "second":
        from ledgerkit import second as part
    else:
        raise ValueError("no such ledger")
    return {"value": part.NAME}
""",
        encoding="utf8",
    )
    relock(directory.parent)
    return installed_tool


def _read(service, params, file_path):
    params["args"]["arguments"]["file_path"] = file_path
    return call_tool(service, params)["result"]["value"]


def test_each_call_imports_the_skills_current_helpers(packages, helper_tool):
    from gaia.skills.drift import relock

    assert _read(packages, helper_tool, "ledger") == "first"
    assert _read(packages, helper_tool, "second") == "second"
    directory = Path(helper_tool["directory"])
    (directory / "ledgerkit" / "first.py").write_text("NAME = 'updated'\n")
    relock(directory.parent)
    assert _read(packages, helper_tool, "ledger") == "updated"


def _starter_params(params):
    folder = Path(params["directory"])
    bundle = {}
    for path in folder.rglob("*"):
        if path.is_file():
            encoded = base64.b64encode(path.read_bytes()).decode()
            bundle[path.relative_to(folder).as_posix()] = encoded
    return {**params, "starter": bundle}


@pytest.mark.parametrize("elsewhere", [False, True])
@pytest.mark.parametrize("ending", ["success", "tool", "import", "cancel"])
def test_a_call_leaves_no_helpers_loaded(
    packages, helper_tool, monkeypatch, ending, elsewhere
):
    from gaia.skills.drift import relock
    from gaia.skills.errors import SkillValidationError

    if elsewhere:
        # Loaded from another folder: the call must not use it, nor lose it.
        for name in ("ledgerkit", "ledgerkit.first"):
            other = ModuleType(name)
            other.NAME = "elsewhere"
            monkeypatch.setitem(sys.modules, name, other)
        sys.modules["ledgerkit"].first = sys.modules["ledgerkit.first"]
    names = ("ledgerkit", "ledgerkit.first", "gaia_skill_test_ledger_tools")
    before = [sys.modules.get(name) for name in names]

    if ending == "success":
        assert _read(packages, helper_tool, "ledger") == "first"
    elif ending == "tool":
        with pytest.raises(ValueError, match="no such ledger"):
            _read(packages, helper_tool, "missing")
    elif ending == "import":
        directory = Path(helper_tool["directory"])
        with (directory / "tools.py").open("a") as tools:
            tools.write("raise RuntimeError('broken skill')\n")
        relock(directory.parent)
        with pytest.raises(SkillValidationError, match="broken skill"):
            _read(packages, helper_tool, "ledger")
    else:
        packages.dispatch("prepare_skill_tool", _starter_params(helper_tool))
        assert "gaia-skill-call-" in sys.modules["ledgerkit"].__file__
        packages.dispatch("cancel_skill_tool", {})

    assert [sys.modules.get(name) for name in names] == before
    assert not [
        name
        for name, module in list(sys.modules.items())
        if "gaia-skill-call-" in str(getattr(module, "__dict__", {}).get("__file__"))
    ]


def test_installed_code_waits_for_the_yes(packages, installed_tool):
    assert packages.dispatch("prepare_skill_tool", installed_tool) == {"asks": True}
    assert not Path("imported").exists()
    with pytest.raises(PermissionError, match="not checked"):
        SkillService().dispatch("run_skill_tool", {})


@pytest.mark.parametrize(
    "refusal",
    ["outside", "changed", "untracked", "deferred", "other", "undeclared", "offline"],
)
def test_skill_tool_refuses_before_import(packages, installed_tool, refusal, tmp_path):
    from gaia.skills.lock import SkillLock

    directory = Path(installed_tool["directory"])
    if refusal == "outside":
        installed_tool["args"]["arguments"]["file_path"] = str(tmp_path / "secret.txt")
    elif refusal == "changed":
        (directory / "new_file.py").write_text("changed")
    elif refusal in {"untracked", "deferred"}:
        lock = SkillLock.load(directory.parent)
        if refusal == "untracked":
            lock.forget("test-ledger")
        else:
            entry = lock.get("test-ledger")
            entry.captured = True
            entry.code_trusted = False
        lock.save()
    elif refusal == "other":
        installed_tool["directory"] = str(tmp_path)
    elif refusal == "undeclared":
        installed_tool["args"]["tool"] = "another_tool"
    elif refusal == "offline":
        installed_tool["online"] = False
    with pytest.raises((PermissionError, ValueError)):
        call_tool(packages, installed_tool)
    assert not Path("imported").exists()


def _declare(installed_tool, permission):
    from gaia.skills.drift import relock

    manifest = Path(installed_tool["directory"]) / "SKILL.md"
    manifest.write_text(
        manifest.read_text().replace(
            "    tools:", f"    permissions:\n      - {permission}\n    tools:"
        )
    )
    relock(manifest.parent.parent)


def test_mcp_skill_requires_flagship_activation_even_with_empty_scopes(
    packages, installed_tool
):
    from gaia.connectors.activations import activate_agent, deactivate_agent
    from gaia.connectors.context import current_agent_id

    _declare(installed_tool, "mcp:connect:mcp-tavily")
    activate_agent("mcp-tavily", "installed:other")
    with pytest.raises(PermissionError, match="Activate mcp-tavily"):
        call_tool(packages, installed_tool)
    assert current_agent_id() is None
    assert not Path("imported").exists()
    activate_agent("mcp-tavily", "installed:gaia")
    assert call_tool(packages, installed_tool)["status"] == "success"
    assert current_agent_id() is None
    deactivate_agent("mcp-tavily", "installed:gaia")
    with pytest.raises(PermissionError, match="Activate mcp-tavily"):
        call_tool(packages, installed_tool)


def test_named_connector_checks_agent_and_scopes_before_import(
    packages, installed_tool, monkeypatch
):
    from gaia.connectors import grants

    _declare(installed_tool, "network:read:google")
    with pytest.raises(PermissionError, match="grant for google"):
        call_tool(packages, installed_tool)
    assert not Path("imported").exists()
    monkeypatch.setattr(
        grants,
        "check_agent_grant",
        lambda connector, agent, scopes: (connector, agent, scopes)
        == ("google", "installed:gaia", ["read"]),
    )
    assert call_tool(packages, installed_tool)["status"] == "success"


def test_private_copy_retains_installed_tier(packages, installed_tool):
    from gaia.skills.lock import SOURCE_HUB, SkillLock
    from gaia.skills.permissions import SkillPermissionError

    _declare(installed_tool, "network:write:example.org")
    lock = SkillLock.load(Path(installed_tool["directory"]).parent)
    entry = lock.get("test-ledger")
    entry.source = SOURCE_HUB
    entry.installed_tier = "experimental"
    lock.save()
    with pytest.raises(SkillPermissionError, match="experimental"):
        call_tool(packages, installed_tool)
    assert not Path("imported").exists()


def test_rss_digest_uses_network_declaration_without_an_account(
    packages, tmp_path, monkeypatch
):
    from gaia.web import client

    source = Path(__file__).resolve().parents[2] / "hub" / "skills" / "rss-digest"
    work = tmp_path / "work"
    params = {
        "args": {
            "skill": "rss-digest",
            "tool": "fetch_rss",
            "arguments": {"url": "https://example.org/feed"},
        },
        "starter": {
            name: base64.b64encode((source / name).read_bytes()).decode()
            for name in ("SKILL.md", "tools.py")
        },
        "online": True,
        "cwd": str(work),
        "roots": [str(work)],
    }
    response = SimpleNamespace(
        content=b"<rss><channel><title>Local</title><item><title>First</title></item></channel></rss>",
        raise_for_status=lambda: None,
    )
    monkeypatch.setattr(
        client,
        "WebClient",
        lambda: SimpleNamespace(get=lambda url: response, close=lambda: None),
    )
    reply = call_tool(packages, params)
    assert reply["status"] == "success", reply
    assert reply["result"]["entries"][0]["title"] == "First"
    params["args"]["arguments"]["max_entries"] = 0
    invalid = call_tool(packages, params)
    assert invalid["status"] == "error"
    assert "max_entries" in invalid["error"]
