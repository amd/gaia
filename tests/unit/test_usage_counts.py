# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Usage counts: opt-in, no identifier, and exactly the disclosed message."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

from gaia import usage_counts
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.ui.server import create_app

REPO = Path(__file__).resolve().parents[2]
WEBUI = REPO / "src/gaia/apps/webui/src"
API = "/api/settings/usage-counts"
UI = {"X-Gaia-UI": "1"}
TODAY = date(2026, 12, 22)
RELEASE = {"version": "0.28.2", "kind": "release", "rc": None, "commit": None}
_ENV = ("DO_NOT_TRACK", "GAIA_NO_USAGE_COUNTS", "CI", "GITHUB_ACTIONS")
_REAL_BLOCKED_BY = usage_counts.blocked_by


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    gaia_home.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    return gaia_home


@pytest.fixture
def sent(home, monkeypatch):
    """A published build on TODAY; the messages it would have sent."""
    messages = []
    monkeypatch.setattr(usage_counts, "_build", lambda: RELEASE)
    monkeypatch.setattr(usage_counts, "blocked_by", lambda: None)
    monkeypatch.setattr(usage_counts, "_today", lambda: TODAY)
    monkeypatch.setattr(usage_counts, "_tried_on", None)
    monkeypatch.setattr(usage_counts, "_post", messages.append)
    monkeypatch.setattr(usage_counts, "_send_soon", usage_counts.send_if_due)
    return messages


def _on(day, monkeypatch):
    monkeypatch.setattr(usage_counts, "_today", lambda: day)


# ── The message ─────────────────────────────────────────────────────────


def test_the_message_has_exactly_the_disclosed_keys(sent):
    usage_counts.set_enabled(True)
    assert sent == [
        {
            "v": 1,
            "app": "desktop",
            "version": "0.28.2",
            "os": usage_counts._os_name(),
            "first": ["day", "week", "month"],
            "age": "new",
        }
    ]
    assert tuple(sent[0]) == usage_counts.PAYLOAD_KEYS


def test_the_apps_list_names_the_same_keys():
    source = (WEBUI / "types/usageCounts.ts").read_text(encoding="utf-8")
    listed = re.search(r"USAGE_COUNT_FIELDS = \[([^\]]+)\]", source).group(1)
    assert tuple(re.findall(r"'(\w+)'", listed)) == usage_counts.PAYLOAD_KEYS
    for locale in ("en", "de", "es-419", "pt-BR", "ar"):
        text = (WEBUI / f"i18n/locales/{locale}.ts").read_text(encoding="utf-8")
        for key in usage_counts.PAYLOAD_KEYS:
            assert f"'usageCounts.{key}':" in text, (locale, key)


def test_the_guide_and_the_server_name_the_same_keys():
    guide = (REPO / "docs/guides/privacy.mdx").read_text(encoding="utf-8")
    assert (
        tuple(re.findall(r"^\| `(\w+)` \|", guide, re.M)) == usage_counts.PAYLOAD_KEYS
    )
    worker = (REPO / "workers/agent-hub/src/usage.ts").read_text(encoding="utf-8")
    accepted = re.search(r"const KEYS = \[([^\]]+)\]", worker).group(1)
    assert tuple(re.findall(r'"(\w+)"', accepted)) == usage_counts.PAYLOAD_KEYS


@pytest.mark.allow_network  # a server on this PC
def test_what_goes_over_the_wire(monkeypatch):
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["headers"] = {k.lower(): v for k, v in self.headers.items()}
            seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(seen.get("answer", 204))
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(
            usage_counts, "URL", f"http://127.0.0.1:{server.server_port}/usage"
        )
        payload = {"v": 1, "first": ["day"]}
        usage_counts._post(payload)
        assert seen["body"] == b'{"v":1,"first":["day"]}'
        assert set(seen["headers"]) <= {
            "host",
            "content-type",
            "content-length",
            "user-agent",
            "accept-encoding",
        }
        assert seen["headers"]["user-agent"] == "gaia-usage-counts"
        assert seen["headers"]["content-type"] == "application/json"
        for answer in (200, 302, 307, 400, 503):  # only 204 counts, no redirects
            seen["answer"] = answer
            with pytest.raises(requests.RequestException):
                usage_counts._post(payload)
    finally:
        server.shutdown()
        server.server_close()


def test_the_address_is_https():
    assert usage_counts.URL == "https://hub.amd-gaia.ai/usage"


# ── When nothing is sent ────────────────────────────────────────────────


@pytest.mark.parametrize("answer", [None, False])
def test_nothing_is_sent_or_kept_without_a_yes(sent, home, answer):
    assert GaiaConfig().usage_counts is None
    if answer is not None:
        GaiaConfig.save_key("usage_counts", answer)
    assert usage_counts.send_if_due() is False
    assert sent == []
    assert not usage_counts.state_path().exists()


@pytest.mark.parametrize("name", _ENV)
def test_a_variable_stops_every_send(sent, monkeypatch, name):
    GaiaConfig.save_key("usage_counts", True)
    for other in _ENV:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "1")
    monkeypatch.setattr(usage_counts, "blocked_by", _REAL_BLOCKED_BY)
    assert usage_counts.blocked_by() == {"kind": "env", "name": name}
    assert usage_counts.send_if_due() is False
    assert usage_counts.start() is None
    assert sent == []


def _blocked_outside_pytest(monkeypatch, build):
    for name in (*_ENV, "PYTEST_CURRENT_TEST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(usage_counts, "_build", lambda: build)
    monkeypatch.setattr(usage_counts.sys, "modules", {})
    try:
        return usage_counts.blocked_by()
    finally:
        monkeypatch.undo()


@pytest.mark.parametrize(
    "version, kind, blocked",
    [
        ("0.28.2", "release", False),
        ("0.29.0rc3", "release_candidate", False),
        ("0.28.2", "source", True),
        ("0.28.2", "local", True),
        ("0.28.2.dev4", "release", True),
        ("0.28.2+gabc123", "release", True),
    ],
)
def test_only_a_published_build_is_counted(monkeypatch, version, kind, blocked):
    build = {"version": version, "kind": kind}
    expected = {"kind": "dev_build"} if blocked else None
    assert _blocked_outside_pytest(monkeypatch, build) == expected


@pytest.mark.parametrize("word", ["", "0", "false", "No", "off"])
def test_an_opt_out_variable_set_to_off_blocks_nothing(monkeypatch, word):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DO_NOT_TRACK", word)
    assert usage_counts.blocked_by() == {"kind": "test"}  # not {"kind": "env"}


def test_this_test_run_is_blocked():
    assert usage_counts.blocked_by() is not None


# ── Days, weeks, months and age ─────────────────────────────────────────


@pytest.mark.parametrize(
    "last, today, periods",
    [
        (None, "2026-12-22", ["day", "week", "month"]),
        ("2026-12-22", "2026-12-22", []),
        ("2026-12-23", "2026-12-22", []),  # the clock went back
        ("2026-12-21", "2026-12-22", ["day"]),
        ("2026-12-20", "2026-12-21", ["day", "week"]),  # Sunday to Monday
        ("2026-12-14", "2026-12-21", ["day", "week"]),
        ("2026-09-30", "2026-10-01", ["day", "month"]),  # Wednesday to Thursday
        ("2026-12-31", "2027-01-01", ["day", "month"]),  # one week, two years
        ("2025-12-22", "2026-12-22", ["day", "week", "month"]),
        ("2026-05-31", "2026-06-01", ["day", "week", "month"]),
    ],
)
def test_first_periods(last, today, periods):
    last = last and date.fromisoformat(last)
    assert usage_counts.first_periods(last, date.fromisoformat(today)) == periods


@pytest.mark.parametrize(
    "first, age",
    [
        (None, "new"),
        ("2026-12-22", "new"),
        ("2026-12-16", "new"),  # day 7
        ("2026-12-15", "month"),  # day 8
        ("2026-11-18", "month"),  # day 35
        ("2026-11-17", "older"),  # day 36
    ],
)
def test_install_age(first, age):
    first = first and date.fromisoformat(first)
    assert usage_counts.install_age(first, TODAY) == age


def test_one_count_a_day_and_the_next_day_is_only_a_day(sent, monkeypatch):
    usage_counts.set_enabled(True)
    assert usage_counts.send_if_due() is False
    _on(date(2026, 12, 23), monkeypatch)
    assert usage_counts.send_if_due() is True
    assert [m["first"] for m in sent] == [["day", "week", "month"], ["day"]]
    state = json.loads(usage_counts.state_path().read_text(encoding="utf-8"))
    assert state == {
        "first_counted": "2026-12-22",
        "last_sent": "2026-12-23",
        "last_payload": sent[-1],
    }


def test_a_failed_send_counts_nothing_and_waits_for_the_next_day(sent, monkeypatch):
    tries = []

    def fail(payload):
        tries.append(payload)
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(usage_counts, "_post", fail)
    usage_counts.set_enabled(True)
    assert usage_counts.send_if_due() is False
    assert len(tries) == 1
    assert not usage_counts.state_path().exists()

    _on(date(2026, 12, 23), monkeypatch)
    monkeypatch.setattr(usage_counts, "_post", sent.append)
    assert usage_counts.send_if_due() is True
    assert sent[0]["first"] == ["day", "week", "month"]


# ── Turning it off, and asking once ─────────────────────────────────────


def test_turning_it_off_deletes_the_record(sent):
    usage_counts.set_enabled(True)
    assert usage_counts.state_path().exists()
    usage_counts.set_enabled(False)
    assert not usage_counts.state_path().exists()
    assert GaiaConfig.load().usage_counts is False


def test_turning_it_off_from_the_command_line_deletes_the_record_too(sent):
    usage_counts.set_enabled(True)
    GaiaConfig.save_key("usage_counts", "false")
    assert usage_counts.send_if_due() is False
    assert not usage_counts.state_path().exists()


def test_turning_it_off_during_a_send_keeps_nothing(sent, monkeypatch):
    monkeypatch.setattr(
        usage_counts, "_post", lambda payload: usage_counts.set_enabled(False)
    )
    usage_counts.set_enabled(True)
    assert not usage_counts.state_path().exists()
    assert GaiaConfig.load().usage_counts is False


def test_asking_is_a_no_until_yes_and_happens_once(sent):
    assert usage_counts.mark_asked() is True
    assert GaiaConfig.load().usage_counts is False
    assert usage_counts.mark_asked() is False
    usage_counts.set_enabled(True)
    assert usage_counts.mark_asked() is False
    assert GaiaConfig.load().usage_counts is True


@pytest.mark.parametrize("bad", ["yes", 1, [], "true"])
def test_a_setting_that_is_not_true_or_false_is_refused(home, bad):
    (home / "config.json").write_text(json.dumps({"usage_counts": bad}))
    with pytest.raises(GaiaConfigError, match="usage_counts"):
        GaiaConfig.load()


def test_gaia_config_set_takes_words():
    config = GaiaConfig()
    config.set("usage_counts", "on")
    assert config.usage_counts is True
    with pytest.raises(GaiaConfigError):
        config.set("usage_counts", "maybe")


def test_a_damaged_record_sends_nothing_and_says_how_to_fix_it(sent):
    GaiaConfig.save_key("usage_counts", True)
    usage_counts.state_path().write_text("{oops", encoding="utf-8")
    assert usage_counts.send_if_due() is False
    assert sent == []
    assert "off and on again" in usage_counts.status()["error"]
    usage_counts.set_enabled(False)
    usage_counts.set_enabled(True)
    assert len(sent) == 1
    assert usage_counts.status()["error"] is None


# ── The routes Settings uses ────────────────────────────────────────────


@pytest.fixture
def client(sent):
    return TestClient(create_app(db_path=":memory:"), client=("127.0.0.1", 50000))


@pytest.mark.allow_network  # TestClient only
def test_the_routes_ask_once_and_switch_it(client, sent):
    first = client.get(API).json()
    assert first["enabled"] is None and first["last_payload"] is None
    assert tuple(first["example"]) == usage_counts.PAYLOAD_KEYS

    assert client.post(f"{API}/asked", headers=UI).json() == {"asked": True}
    again = client.post(f"{API}/asked", headers=UI)
    assert again.status_code == 409
    assert again.json()["detail"]["status"] == "usage_counts_asked"
    assert sent == []

    on = client.put(API, json={"enabled": True}, headers=UI).json()
    assert on["enabled"] is True and on["last_payload"] == sent[0]
    assert on["last_sent"] == "2026-12-22"
    off = client.put(API, json={"enabled": False}, headers=UI).json()
    assert off["enabled"] is False and off["last_payload"] is None


@pytest.mark.allow_network  # TestClient only
@pytest.mark.parametrize("body", [{}, {"enabled": None}, {"enabled": "yes"}])
def test_only_a_plain_yes_or_no_is_an_answer(client, body):
    assert client.put(API, json=body, headers=UI).status_code == 422
    assert GaiaConfig.load().usage_counts is None


# ── Nothing else reports usage ──────────────────────────────────────────

_TRACKERS = re.compile(
    r"posthog-(?:js|node)|i\.posthog\.com|app\.posthog\.com|import posthog"
    r"|google-analytics\.com|googletagmanager\.com|[\"']@sentry/|sentry[-_]sdk|sentry\.io"
    r"|mixpanel|amplitude\.com|@amplitude/|api\.segment\.io|@segment/|plausible\.io"
    r"|hotjar|bugsnag|datadoghq|applicationinsights|telemetrydeck|\bclarity\.ms/"
    r"|statsig|launchdarkly|heapanalytics|fullstory|rudderstack|matomo|umami\.is",
    re.IGNORECASE,
)


#: Lists tracker cookies so it can skip them.
_NAMES_TRACKERS = {"src/gaia/apps/webui/services/browser-pane/cookie-sites.cjs"}


def _sources():
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "src", "setup.py"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    kinds = {".py", ".ts", ".tsx", ".js", ".cjs", ".mjs", ".json", ".html", ".toml"}
    for name in listed:
        path = REPO / name
        if path.suffix in kinds and path.is_file():
            yield name, path.read_text(encoding="utf-8", errors="replace")


def test_no_analytics_kit_and_one_usage_address():
    trackers, senders, count = [], [], 0
    for name, text in _sources():
        count += 1
        found = _TRACKERS.search(text)
        if found and name not in _NAMES_TRACKERS:
            trackers.append(f"{name}: {found.group(0)}")
        if "hub.amd-gaia.ai/usage" in text:
            senders.append(name)
    assert count > 1000, "the scan found too little to check"
    assert trackers == [], "GAIA sends no analytics: see docs/plans/usage-counts.md"
    assert senders == ["src/gaia/usage_counts.py"]
