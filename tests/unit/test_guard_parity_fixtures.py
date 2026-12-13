# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The write guard, its shell side and the web address screen agree with gaiacpp.

gaiacpp runs the same three fixtures (cpp/tests/test_parity_guards.cpp and
cpp/tests/test_web_fetch_limits.cpp), so a rule changed on one side fails the
other side's test until the fixture and both agents agree again.
"""

import json
import os
import platform
from pathlib import Path

import pytest

import gaia.security as security
from gaia.agents.tools.shell_tools import _hard_target
from gaia.security import PathValidator
from gaia.web.client import WebClient

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_WRITE = json.loads((_FIXTURES / "write_guard_cases.json").read_text(encoding="utf-8"))
_SHELL = json.loads(
    (_FIXTURES / "shell_write_guard_cases.json").read_text(encoding="utf-8")
)
_WEB = json.loads((_FIXTURES / "web_address_cases.json").read_text(encoding="utf-8"))
_THIS_OS = "windows" if platform.system() == "Windows" else "posix"
_WRITE_CASES = [c for c in _WRITE["cases"] if c.get("os", _THIS_OS) == _THIS_OS]
_SHELL_CASES = [c for c in _SHELL["cases"] if c.get("os", _THIS_OS) == _THIS_OS]


def _expand(text: str, home: Path) -> str:
    windir = os.environ.get("WINDIR", r"C:\Windows")
    return text.replace("{home}", str(home)).replace("{windir}", windir)


@pytest.fixture
def guarded_home(tmp_path, monkeypatch):
    """A temporary home with the fixture's relocations, and the guard's lists rebuilt for it."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name, value in _WRITE["env"].items():
        monkeypatch.setenv(name, _expand(value, home))
    monkeypatch.setattr(
        security,
        "BLOCKED_DIRECTORIES",
        security._with_resolved_forms(security._get_blocked_directories()),
    )
    monkeypatch.setattr(
        security,
        "GAIA_STATE_DIRECTORIES",
        security._with_resolved_forms(security._gaia_state_dirs()),
    )
    monkeypatch.setattr(security, "SECRET_DIRECTORIES", security._secret_directories())
    return home


def test_the_write_fixture_covers_this_os():
    assert any(c["blocked"] for c in _WRITE_CASES)
    assert any(not c["blocked"] for c in _WRITE_CASES)
    assert any("os" in c for c in _WRITE_CASES)


@pytest.mark.parametrize("case", _WRITE_CASES, ids=[c["path"] for c in _WRITE_CASES])
def test_write_guard_matches_the_shared_fixture(guarded_home, case):
    path = _expand(case["path"], guarded_home)
    validator = PathValidator(allowed_paths=[str(guarded_home)])

    blocked, reason = validator.is_write_blocked(path)

    assert blocked == case["blocked"], f"{path}: {reason or 'allowed'}"


def test_the_shell_fixture_covers_this_os():
    assert any(c["protected"] for c in _SHELL_CASES)
    assert any(not c["protected"] for c in _SHELL_CASES)
    assert any("os" in c for c in _SHELL_CASES)


@pytest.mark.parametrize("case", _SHELL_CASES, ids=[c["command"] for c in _SHELL_CASES])
def test_shell_guard_matches_the_shared_fixture(guarded_home, monkeypatch, case):
    work = guarded_home / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")).as_posix()
    command = (
        case["command"]
        .replace("{home}", guarded_home.as_posix())
        .replace("{windir}", windir)
    )

    target = _hard_target(command)

    assert bool(target) == case["protected"], f"{command}: {target or 'not protected'}"


def _url(address: str, port: int | None = None) -> str:
    host = f"[{address}]" if ":" in address else address
    return f"http://{host}/" if port is None else f"http://{host}:{port}/"


def _refusal(url: str, *, allow_private: bool) -> str:
    try:
        WebClient().validate_url(url, allow_private=allow_private)
    except ValueError as e:
        return str(e)
    return ""


@pytest.mark.parametrize(
    "case", _WEB["addresses"], ids=[c["address"] for c in _WEB["addresses"]]
)
def test_address_screen_matches_the_shared_fixture(monkeypatch, case):
    monkeypatch.delenv("GAIA_WEB_ALLOWED_HOSTS", raising=False)
    url = _url(case["address"])

    plain = _refusal(url, allow_private=False)
    opted_in = _refusal(url, allow_private=True)

    assert bool(plain) == case["blocked"], plain or "allowed"
    assert bool(opted_in) == case["blocked_with_private_opt_in"], (
        opted_in or "allowed under the opt-in"
    )


@pytest.mark.parametrize(
    "case", _WEB["ports"], ids=[str(c["port"]) for c in _WEB["ports"]]
)
@pytest.mark.parametrize("allow_private", [False, True])
def test_port_list_matches_the_shared_fixture(case, allow_private):
    url = _url(_WEB["port_probe_address"], case["port"])

    refusal = _refusal(url, allow_private=allow_private)

    assert bool(refusal) == case["blocked"], refusal or "allowed"
    if case["blocked"]:
        assert refusal == f"Blocked port: {case['port']}"


@pytest.mark.skipif(os.name == "nt", reason="macOS /private paths are POSIX paths")
def test_user_content_stays_open_when_gaia_home_is_reached_through_private(
    monkeypatch,
):
    """macOS resolves /var to /private/var; GAIA's state dir may be listed either way."""
    state = "/private/var/gaia-test-home/.gaia"
    monkeypatch.setattr(security, "BLOCKED_DIRECTORIES", {state})
    monkeypatch.setattr(security, "GAIA_STATE_DIRECTORIES", {state})
    monkeypatch.setattr(security, "SECRET_DIRECTORIES", set())

    assert security.protected_directory_of(f"{state}/documents/note.txt") is None
    assert security.protected_directory_of(f"{state}/config.json") == state
