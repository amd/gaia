# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The once-per-update What's new list: when it is due, and the notes it shows."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.ui import whats_new as wn

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import release_highlights as rh  # noqa: E402


@pytest.fixture
def state(tmp_path):
    return tmp_path / "whats_new.json"


@pytest.fixture
def lists(tmp_path):
    """A bundled list for whatever version a test runs."""

    def write(version):
        path = tmp_path / f"highlights_{version}.json"
        path.write_text(
            json.dumps(
                {"version": version, "url": "u", "new": ["A"], "fixed": [], "more": 0}
            ),
            encoding="utf-8",
        )
        return path

    return write


def _start(state, lists, version):
    """One app start on *version*; the list is shown when it is due."""
    status = wn.status(path=state, version=version, highlights_path=lists(version))
    if status["due"]:
        assert wn.mark_shown(path=state, version=version)
    return status["due"]


# -- When it is due ----------------------------------------------------------


def test_a_fresh_install_shows_nothing_and_remembers_the_version(state, lists):
    assert _start(state, lists, "0.28.0") is False
    assert json.loads(state.read_text())["seen"] == "0.28.0"
    assert _start(state, lists, "0.28.0") is False


def test_an_update_to_a_final_shows_once(state, lists):
    _start(state, lists, "0.27.1")
    status = wn.status(path=state, version="0.28.0", highlights_path=lists("0.28.0"))
    assert status["due"] is True
    assert status["highlights"]["version"] == "0.28.0"
    assert wn.mark_shown(path=state, version="0.28.0") is True
    assert _start(state, lists, "0.28.0") is False


@pytest.mark.parametrize("rc", ["0.28.0rc3", "0.28.0-rc3", "0.28.0.dev0", "0.28.0b1"])
def test_an_update_to_a_prerelease_shows_nothing(state, lists, rc):
    _start(state, lists, "0.27.1")
    assert _start(state, lists, rc) is False
    assert wn.mark_shown(path=state, version=rc) is False


def test_an_rc_then_its_final_shows_the_finals_list(state, lists):
    _start(state, lists, "0.27.1")
    assert _start(state, lists, "0.28.0rc1") is False
    assert _start(state, lists, "0.28.0rc2") is False
    status = wn.status(path=state, version="0.28.0", highlights_path=lists("0.28.0"))
    assert status["due"] is True
    assert status["highlights"]["version"] == "0.28.0"


def test_a_list_not_shown_yet_waits_for_the_next_start(state, lists):
    _start(state, lists, "0.27.1")
    for _ in range(2):  # Never a quiet moment: nothing recorded.
        wn.status(path=state, version="0.28.0", highlights_path=lists("0.28.0"))
    assert _start(state, lists, "0.28.0") is True


def test_going_back_to_an_older_version_shows_nothing(state, lists):
    _start(state, lists, "0.27.1")
    assert _start(state, lists, "0.28.0") is True
    assert _start(state, lists, "0.27.1") is False
    assert _start(state, lists, "0.28.0") is False  # Already shown once.


def test_only_one_window_gets_to_show_it(state, lists):
    _start(state, lists, "0.27.1")
    wn.status(path=state, version="0.28.0", highlights_path=lists("0.28.0"))
    assert wn.mark_shown(path=state, version="0.28.0") is True
    assert wn.mark_shown(path=state, version="0.28.0") is False


def test_a_broken_state_file_is_an_error_not_a_reset(state, lists):
    state.write_text("{not json", encoding="utf-8")
    with pytest.raises(wn.WhatsNewError, match="Delete it"):
        wn.status(path=state, version="0.28.0", highlights_path=lists("0.28.0"))


def test_a_list_for_another_version_is_an_error(state, lists):
    _start(state, lists, "0.27.1")
    with pytest.raises(wn.WhatsNewError, match="release_versions.py --stamp"):
        wn.status(path=state, version="0.28.0", highlights_path=lists("0.27.9"))


def test_the_shipped_list_is_for_this_version():
    from gaia.version import __version__

    base = __version__.split("rc")[0]
    assert wn.load_highlights(base)["new"] or wn.load_highlights(base)["fixed"]


# -- Routes --------------------------------------------------------------------


@pytest.fixture
def client(mock_home, monkeypatch):
    from gaia.ui.server import create_app

    monkeypatch.setattr(wn, "_current_version", lambda: "0.28.0")
    monkeypatch.setattr(
        wn,
        "load_highlights",
        lambda version, path=None: {"version": version, "new": ["A"], "fixed": []},
    )
    return TestClient(create_app(db_path=":memory:"), headers={"X-Gaia-UI": "1"})


def test_routes_show_once_then_409(client, mock_home):
    wn.state_path().parent.mkdir(parents=True, exist_ok=True)
    wn.state_path().write_text(json.dumps({"seen": "0.27.1"}), encoding="utf-8")

    body = client.get("/api/whats-new").json()
    assert body["due"] is True and body["highlights"]["new"] == ["A"]
    assert client.post("/api/whats-new/shown").status_code == 200
    second = client.post("/api/whats-new/shown")
    assert second.status_code == 409
    assert second.json()["detail"]["status"] == "whats_new_settled"
    assert client.get("/api/whats-new").json()["due"] is False


def test_routes_on_a_fresh_install(client):
    assert client.get("/api/whats-new").json() == {
        "due": False,
        "version": "0.28.0",
        "highlights": None,
    }
    assert client.post("/api/whats-new/shown").status_code == 409


def test_route_reports_a_broken_state_file(client):
    wn.state_path().parent.mkdir(parents=True, exist_ok=True)
    wn.state_path().write_text("[]", encoding="utf-8")
    res = client.get("/api/whats-new")
    assert res.status_code == 500
    assert res.json()["detail"]["status"] == "whats_new_failed"


def test_marking_shown_needs_the_ui_header(client):
    res = client.post("/api/whats-new/shown", headers={"X-Gaia-UI": ""})
    assert res.status_code == 403


# -- From the release notes ----------------------------------------------------

_NOTES = """---
title: "v9.9.9"
---

## Summary

- **Not this one** — summary bullets are not listed.

## What's New

- **Choose `Local` or Cloud** — more. (PR [#1](https://x))
- **Ask [GAIA](https://y) about GAIA.** It answers.
- **Three**
- **Four**
- **Five**
- **Six**

## Bug Fixes

- **A leftover `%VAR%` no longer gates commands.** (PR [#2](https://x))
- **Two
  across lines** — joined.

## Contributors

- [@someone](https://github.com/someone) — not a fix.
"""


def test_highlights_take_each_bullets_bold_clause():
    data = rh.highlights(_NOTES, "9.9.9")
    assert data["url"] == "https://amd-gaia.ai/docs/releases/v9.9.9"
    assert data["new"] == [
        "Choose Local or Cloud",
        "Ask GAIA about GAIA",
        "Three",
        "Four",
        "Five",
    ]
    assert data["fixed"] == [
        "A leftover %VAR% no longer gates commands",
        "Two across lines",
    ]
    assert data["more"] == 1


def test_a_bullet_without_a_bold_clause_is_an_error():
    with pytest.raises(rh.HighlightsError, match="bold clause"):
        rh.highlights("## Bug Fixes\n\n- plain words\n", "9.9.9")


def test_notes_without_either_section_are_an_error():
    with pytest.raises(rh.HighlightsError, match="What's New"):
        rh.highlights("## Summary\n\n- **x**\n", "9.9.9")


def test_the_committed_list_matches_its_notes():
    from gaia.version import __version__

    base = __version__.split("rc")[0]
    want = rh.expected_text(REPO_ROOT, base)
    have = (REPO_ROOT / rh.HIGHLIGHTS_JSON).read_text(encoding="utf-8")
    assert have.replace("\r\n", "\n") == want
