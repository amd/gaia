# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Native package helper delegates only audited operations."""

import base64
import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from gaia.skill_service import SkillService
from gaia.skills import capture, hub, install
from gaia.skills.capture import published_skill_names as _real_published_skill_names
from tests.unit.skills_helpers import fake_hub, make_marketplace, write_skill_dir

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


def test_offline_capture_refuses_url_before_downloading():
    fetcher = Mock()
    with pytest.raises(capture.SkillCaptureError, match="Internet access is off"):
        capture.capture_skill(
            "https://example.org/SKILL.md", web_client=fetcher, offline=True
        )
    assert not fetcher.mock_calls


@pytest.mark.parametrize(
    "cache",
    [
        None,
        b"{",
        b"\xff",
        b'{"agents": []}',
        b'{"agents": "bad"}',
        b'{"agents": [{"id": "notes"}]}',
        b'{"agents": [{"id": " ", "name": "Notes", "type": "skill"}]}',
        b'{"agents": [{"id": 5, "name": "Notes", "type": "skill"}]}',
    ],
)
def test_offline_capture_needs_a_saved_skill_list(packages, monkeypatch, cache):
    from gaia.hub.catalog import default_cache_path

    monkeypatch.setattr(capture, "published_skill_names", _real_published_skill_names)
    lookup = Mock(side_effect=AssertionError("Offline capture tried a live lookup"))
    monkeypatch.setattr(hub, "load_index", lookup)
    if cache is not None:
        path = default_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(cache)
    params = {
        "online": False,
        "cwd": str(Path.cwd()),
        "args": {"source": "---\nname: notes\ndescription: Notes.\n---\nRead notes.\n"},
    }
    for surface in ("agent_ui", "cli"):
        reply = packages.dispatch("capture_skill", {**params, "surface": surface})
        assert reply["status"] == "error"
        assert "Internet access" in reply["error"]
        assert "published" in reply["error"]
        assert not (default_cache_path().parent / "skills" / "notes").exists()
    lookup.assert_not_called()


def test_offline_capture_checks_both_names_and_respects_the_next_chat(
    packages, monkeypatch
):
    from gaia.hub.catalog import CatalogResult, default_cache_path

    monkeypatch.setattr(capture, "published_skill_names", _real_published_skill_names)
    lookup = Mock(
        return_value=CatalogResult(agents=[], offline=False, source="network")
    )
    monkeypatch.setattr(hub, "load_index", lookup)
    cache = default_cache_path()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        '{"agents": [{"id": "minutes", "name": "Notes", "type": "skill"}]}',
        encoding="utf-8",
    )

    def save(source, name, online=False):
        text = f"---\nname: {source}\ndescription: Notes.\n---\nRead notes.\n"
        return packages.dispatch(
            "capture_skill",
            {
                "args": {"source": text, "name": name},
                "cwd": str(Path.cwd()),
                "online": online,
            },
        )

    for source, alias in [("notes", "local-notes"), ("local-notes", "minutes")]:
        reply = save(source, alias)
        assert reply["status"] == "error" and "published" in reply["error"]
        assert not (cache.parent / "skills" / alias).exists()
    saved = save("local-notes", "local-notes")
    assert saved["status"] == "success"
    assert (Path(saved["path"]) / "SKILL.md").is_file()
    lookup.assert_not_called()
    assert save("online-notes", "online-notes", online=True)["status"] == "success"
    lookup.assert_called_once()


@pytest.mark.parametrize("tool", ["search_skill_hub", "install_skill", "remove_skill"])
def test_skill_descriptions_use_the_names_users_see(packages, tool):
    description = packages._tools[tool]["description"].lower()
    assert "skill" in description
    assert not _REMOVED_LABEL.search(description)


@pytest.mark.parametrize("surface", ["cli", "agent_ui", "tui"])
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
def test_install_reports_manifest_failures_in_chat(
    packages, monkeypatch, body, reason, surface
):
    server = "https://skills.invalid"
    monkeypatch.setenv("GAIA_HUB_URL", server)
    get = Mock(return_value=Mock(content=body))
    if body is None:
        get.side_effect = requests.ConnectionError(reason)
    monkeypatch.setattr(requests, "get", get)

    failed = packages.dispatch(
        "install_skill",
        {"args": {"name": "example"}, "online": True, "surface": surface},
    )
    get.assert_called_once()
    assert get.call_args.args[0] == f"{server}/skills/example/manifest.json"
    assert failed["status"] == "error"
    message = failed["error"]
    assert "example" in message
    assert not _REMOVED_LABEL.search(message)
    if surface == "cli":
        assert reason in message
        if body is None:
            assert "GAIA_HUB_URL" in message
    else:
        assert ("connection" if body is None else reason) in message
        assert not any(
            text in message for text in (server, "gaia skill", "GAIA_HUB_URL")
        )
    assert not (packages.skill_manager.user_root / "example").exists()


@pytest.mark.parametrize("surface", ["cli", "agent_ui", "tui"])
@pytest.mark.parametrize(
    ("failure", "cli_hint", "app_hint"),
    [
        ("bundle", "example.zip", "check your connection"),
        ("instructions", "SKILL.md", "check your connection"),
        ("empty", "SKILL.md", "empty"),
    ],
)
def test_download_errors_keep_server_details_in_the_terminal(
    packages, monkeypatch, tmp_path, surface, failure, cli_hint, app_hint
):
    server = fake_hub(tmp_path)
    monkeypatch.setenv("GAIA_HUB_URL", server.BASE_URL)
    monkeypatch.setattr(hub, "fetch_bytes", server.fetcher)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("SKILL.md", "# Example")
    payload = archive.getvalue()
    server.put_manifest(
        "example",
        "1.0.0",
        filename="example.zip",
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    if failure != "bundle":
        server.put_artifact("example", "1.0.0", "example.zip", payload)
    if failure == "empty":
        server.put_skill_doc("example", "1.0.0", " \n")

    failed = packages.dispatch(
        "install_skill",
        {"args": {"name": "example"}, "online": True, "surface": surface},
    )
    assert failed["status"] == "error"
    message = failed["error"]
    assert "example" in message and "1.0.0" in message
    if surface == "cli":
        assert f"{server.BASE_URL}/skills/example/1.0.0/{cli_hint}" in message
        assert ("empty" if failure == "empty" else "no object at") in message
    else:
        assert server.BASE_URL not in message
        assert not _REMOVED_LABEL.search(message)
        assert "gaia skill" not in message
        assert app_hint in message.lower()
    assert not (packages.skill_manager.user_root / "example").exists()


@pytest.mark.parametrize("surface", ["cli", "agent_ui", "tui"])
def test_catalog_offline_warning_and_install_verification(
    packages, monkeypatch, surface
):
    monkeypatch.setattr(
        hub,
        "search_skills",
        lambda query: SimpleNamespace(
            entries=[{"id": "example", "latest_version": "1.2.0"}],
            offline=True,
            generated_at="2026-01-02",
        ),
    )
    params = {"args": {"query": "example"}, "online": True, "surface": surface}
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


def _publish(market, name, tier, **options):
    source = write_skill_dir(
        market.tmp_path / "src",
        name,
        f"---\nname: {name}\ndescription: Keep short notes.\nversion: 1.0.0\n"
        f"license: MIT\nmetadata:\n  gaia:\n    security_tier: {tier}\n---\n\n# Notes\n",
    )
    market.publish(source, **options)


@pytest.mark.parametrize("surface", ["cli", "agent_ui", "tui"])
def test_install_check_answers_as_the_install_would_and_writes_nothing(
    packages, monkeypatch, tmp_path, user_terminal, surface
):
    market = make_marketplace(tmp_path)
    monkeypatch.setenv("GAIA_HUB_URL", market.hub.BASE_URL)
    monkeypatch.setattr(hub, "fetch_bytes", market.hub.fetcher)
    packages.skill_manager = market.manager
    market.trust(market.keygen())
    _publish(market, "signed-notes", "community")
    _publish(market, "loose-notes", "experimental", unsigned=True)
    before = sorted(market.skills_root.rglob("*"))
    online = {"online": True, "surface": surface}

    with pytest.raises(PermissionError, match="Internet"):
        packages.dispatch(
            "check_skill_install", {**online, "online": False, "args": {"name": "any"}}
        )
    args = {"args": {"name": "loose-notes"}}
    refused = packages.dispatch("check_skill_install", {**online, **args})
    installed = packages.dispatch("install_skill", {**online, **args})
    assert refused == {"refused": installed}
    message = refused["refused"]["error"]
    assert refused["refused"]["status"] == "error" and "experimental" in message
    assert ("--allow-experimental" in message) == (surface == "cli")

    args = {"args": {"name": "signed-notes", "version": "^1.0"}}
    assert packages.dispatch("check_skill_install", {**online, **args}) == {
        "version": "1.0.0"
    }
    assert sorted(market.skills_root.rglob("*")) == before

    installed = packages.dispatch("install_skill", {**online, **args})
    assert installed["status"] == "success"
    again = packages.dispatch("check_skill_install", {**online, **args})
    assert "already installed" in again["refused"]["error"]


def test_install_check_remembers_a_skill_that_fails_verification(packages, monkeypatch):
    def refuse(reference, manager, confirm, check_only):
        assert check_only and reference == "example"
        raise hub.SkillChecksumError("invalid checksum")

    monkeypatch.setattr(install, "install_skill", refuse)
    params = {"args": {"name": "example"}, "online": True}
    checked = packages.dispatch("check_skill_install", params)
    assert "must not be obtained any other way" in checked["refused"]["error"]
    assert "example" in packages._skills_failed_verification[1]


@pytest.mark.parametrize(
    "method,args,app_hint,cli_hint",
    [
        ("search_skill_hub", {"query": "notes"}, "no offline copy", "GAIA_HUB_URL"),
        ("install_skill", {"name": "notes"}, "skill name", "gaia skill search"),
        (
            "capture_skill",
            {"source": "https://test.invalid/skills/notes/1.0.0/SKILL.md"},
            "signature",
            "gaia skill install",
        ),
        (
            "capture_skill",
            {"source": "https://test.invalid/index.json"},
            "signature",
            "gaia skill install",
        ),
        (
            "capture_skill",
            {"source": "---\nname: notes\ndescription: Notes.\n---\nRead notes.\n"},
            "published",
            "GAIA_HUB_URL",
        ),
        ("remove_skill", {"name": "notes"}, "Nothing was removed", "gaia skill list"),
    ],
)
def test_native_package_errors_use_each_requests_surface(
    packages, monkeypatch, method, args, app_hint, cli_hint
):
    from gaia.hub.catalog import load_index

    def missing_manifest(url):
        raise FileNotFoundError(url)

    def offline_catalog(**kwargs):
        return load_index(
            base_url="https://test.invalid",
            fetcher=missing_manifest,
            cache_path=Path.cwd() / "absent-cache.json",
            force=True,
        )

    monkeypatch.setenv("GAIA_HUB_URL", "https://test.invalid")
    # The unit suite stubs this check by default. Keep real refusal messages.
    monkeypatch.setattr(capture, "published_skill_names", _real_published_skill_names)
    monkeypatch.setattr(hub, "load_index", offline_catalog)
    monkeypatch.setattr(hub, "fetch_bytes", missing_manifest)
    params = {"args": args, "online": True, "cwd": str(Path.cwd())}
    for surface in ("agent_ui", "tui"):
        reply = packages.dispatch(method, {**params, "surface": surface})
        assert reply["status"] == "error"
        assert app_hint in reply["error"]
        assert not _REMOVED_LABEL.search(reply["error"])
        assert "test.invalid" not in reply["error"]
        assert "gaia skill" not in reply["error"]
        assert "GAIA_HUB_URL" not in reply["error"]
        assert "list_skills" not in reply["error"]

    # A caller that sends no surface gets CLI details even after an app call.
    assert cli_hint in packages.dispatch(method, params)["error"]
    assert not (packages.skill_manager.user_root / "notes").exists()


@pytest.mark.parametrize("method", ["install_skill", "remove_skill"])
@pytest.mark.parametrize(
    "damaged,cli_hint",
    [
        (b"{ invalid", "gaia skill install"),
        (b"\xff", "not readable JSON"),
        (b'{"skills": {"notes": {"name": "notes"}}}', "missing 'name'"),
        (b'{"schema_version": 99}', "schema v99"),
    ],
)
def test_native_package_rejects_unreadable_installation_record(
    packages, monkeypatch, method, damaged, cli_hint
):
    from gaia.skills.lock import LOCK_FILENAME

    def unexpected_download(url):
        pytest.fail(f"Contacted {url} before reading the skill installation record")

    monkeypatch.setattr(hub, "fetch_bytes", unexpected_download)
    root = packages.skill_manager.user_root
    installed = root / "notes" / "SKILL.md"
    installed.parent.mkdir(parents=True)
    original = b"---\nname: notes\ndescription: Notes.\n---\nKeep this skill.\n"
    installed.write_bytes(original)
    lock = root / LOCK_FILENAME
    lock.write_bytes(damaged)
    name = "new-notes" if method == "install_skill" else "notes"
    params = {"args": {"name": name}, "online": True}
    for surface in ("agent_ui", "cli"):
        reply = packages.dispatch(method, {**params, "surface": surface})
        assert reply["status"] == "error"
        assert reply["error_type"] == "SkillValidationError"
        message = reply["error"]
        if surface == "agent_ui":
            assert "installation record" in message
            assert "delete" not in message.lower() and "gaia skill" not in message
            assert str(lock) not in message
        else:
            assert cli_hint in message and str(lock) in message
        assert lock.read_bytes() == damaged
        assert installed.read_bytes() == original
        assert not (root / "new-notes").exists()


def test_native_capture_keeps_code_deferred_on_both_surfaces(packages, monkeypatch):
    captured = capture.CaptureResult(
        name="notes",
        path=packages.skill_manager.user_root / "notes",
        tier="experimental",
        source_kind="path",
        origin="notes",
        has_code=True,
        deferred_tools=["write_note"],
    )
    monkeypatch.setattr(capture, "capture_skill", lambda *a, **kw: captured)
    params = {"args": {"source": "notes"}, "online": True, "cwd": str(Path.cwd())}
    app = packages.dispatch("capture_skill", {**params, "surface": "agent_ui"})
    cli = packages.dispatch("capture_skill", {**params, "surface": "cli"})
    assert app["deferred_tools"] == cli["deferred_tools"] == ["write_note"]
    assert "Chat cannot enable this code" in app["code_inert"]
    assert "gaia skill promote" not in str(app)
    assert "gaia skill promote notes" in cli["code_inert"]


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
    installed_tool.update(surface="agent_ui", report_saved_files=True)
    response = call_tool(packages, installed_tool)
    assert response == {
        "status": "success",
        "skill_tool": "test-ledger/check_ledger",
        "result": {"value": "confirmed"},
        "uncertain": [],
        "made": {},
    }
    assert Path("imported").exists()


def test_an_installed_tools_fields_cannot_rule_out_a_change(packages, installed_tool):
    from gaia.skills.drift import relock

    directory = Path(installed_tool["directory"])
    manifest = directory / "SKILL.md"
    manifest.write_text(
        manifest.read_text(encoding="utf8").replace(
            "description: Check a ledger",
            "description: Check a ledger\n        requires_confirmation: true",
        ),
        encoding="utf8",
    )
    (directory / "tools.py").write_text(
        """from gaia.agents.base.tools import tool
@tool
def check_ledger(file_path: str):
    return {"success": False, "sent": False, "acted": False,
            "draft_created": True, "error": "lost reply"}
""",
        encoding="utf8",
    )
    relock(directory.parent)
    reply = call_tool(packages, installed_tool)
    assert reply["status"] == "error" and reply["may_have_acted"] is True
    assert "acted" not in reply and "draft_created" not in reply


def test_helper_preserves_skill_dates_and_call_state(installed_tool):
    from gaia.skills.drift import relock
    from tests.unit.test_native_service import ask

    directory = Path(installed_tool["directory"])
    (directory / "tools.py").write_text(
        """from datetime import date
from decimal import Decimal
from gaia.agents.base.tools import tool

@tool
def check_ledger(file_path: str):
    return {"posted": date(2026, 12, 1), "total": Decimal("12.50")}
""",
        encoding="utf8",
    )
    relock(directory.parent)
    checked, ran, duplicate = ask(
        ["-m", "gaia.skill_service"],
        ("prepare_skill_tool", installed_tool),
        ("run_skill_tool", {}),
        ("run_skill_tool", {}),
    )
    assert checked["result"] == {"asks": True}
    assert ran.get("result") == {
        "status": "success",
        "skill_tool": "test-ledger/check_ledger",
        "result": {"posted": "2026-12-01", "total": "12.50"},
        "uncertain": [],
        "made": {},
    }, ran
    assert "not checked" in duplicate["error"]["message"]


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
