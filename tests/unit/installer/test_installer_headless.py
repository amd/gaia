# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The helpers behind .github/workflows/test_installers_headless.yml.

Only the pure parts run here: naming, timing records, the threshold gate, the
fake model server and the threshold maths. The journey scripts install and
remove real software and refuse to run outside CI; this checks that they refuse.
"""

from __future__ import annotations

import email.utils
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
HEADLESS = REPO / "installer" / "headless"
WORKFLOW = REPO / ".github" / "workflows" / "test_installers_headless.yml"
THRESHOLDS = REPO / "installer" / "install_time_thresholds.json"
FIXTURE = REPO / "tests" / "fixtures" / "github" / "releases.json"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"headless_{name}", HEADLESS / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HEADLESS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(HEADLESS))
    return mod


resolve = _load("resolve_release")
journey = _load("journey")
fake = _load("fake_model_server")
propose = _load("propose_thresholds")
mirror = _load("release_mirror")


def _journey(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
    return subprocess.run(
        [sys.executable, str(HEADLESS / "journey.py"), *args],
        capture_output=True,
        text=True,
        env=env,
        check=check,
    )


# ── release naming ───────────────────────────────────────────────────────────


class TestReleaseNaming:
    def test_asset_and_pip_versions(self):
        assert resolve.asset_version("v0.25.1-rc2") == "0.25.1-rc.2"
        assert resolve.asset_version("v0.25.1") == "0.25.1"
        assert resolve.pep440("v0.25.1-rc2") == "0.25.1rc2"
        assert resolve.core_version("v0.25.1-rc2") == "0.25.1"

    @pytest.mark.parametrize(
        "bad", ["0.25.1", "v0.25", "v0.25.1-beta1", "v0.25.1-rc", "latest"]
    )
    def test_rejects_non_release_tags(self, bad):
        with pytest.raises(ValueError):
            resolve.parse_tag(bad)

    def test_final_sorts_after_its_candidates(self):
        tags = ["v0.25.1", "v0.25.1-rc10", "v0.25.0", "v0.25.1-rc2"]
        assert sorted(tags, key=resolve.sort_key) == [
            "v0.25.0",
            "v0.25.1-rc2",
            "v0.25.1-rc10",
            "v0.25.1",
        ]

    @staticmethod
    def _rel(tag, pre, complete=True):
        names = resolve.expected_assets(tag)
        ids = resolve.required(tag)
        if not complete:
            ids = ids[1:]
        return {
            "tag_name": tag,
            "prerelease": pre,
            "assets": [{"name": names[i]} for i in ids],
        }

    def test_default_is_newest_prerelease_unless_a_final_is_newer(self):
        rel = self._rel
        assert (
            resolve.pick_default([rel("v0.25.0", False), rel("v0.25.1-rc2", True)])
            == "v0.25.1-rc2"
        )
        assert (
            resolve.pick_default([rel("v0.25.1", False), rel("v0.25.1-rc2", True)])
            == "v0.25.1"
        )

    def test_default_skips_a_release_still_being_attached(self, capsys):
        rels = [
            self._rel("v0.25.1-rc2", True),
            self._rel("v0.25.1-rc3", True, complete=False),
        ]
        assert resolve.pick_default(rels) == "v0.25.1-rc2"
        assert "skipping v0.25.1-rc3" in capsys.readouterr().out

    def test_no_complete_release_is_an_error(self):
        with pytest.raises(
            SystemExit, match="no amd/gaia release carries a complete set"
        ):
            resolve.pick_default([self._rel("v0.25.1-rc3", True, complete=False)])

    def test_previous_stable_skips_candidates_of_the_same_version(self):
        rels = [
            {"tag_name": "v0.24.1", "prerelease": False},
            {"tag_name": "v0.25.0", "prerelease": False},
            {"tag_name": "v0.25.1-rc1", "prerelease": True},
        ]
        assert resolve.previous_stable(rels, "v0.25.1-rc2")["tag_name"] == "v0.25.0"
        assert resolve.previous_stable(rels, "v0.25.0")["tag_name"] == "v0.24.1"

    PACKAGES = {"tui-deb", "tui-rpm", "tui-pkg-darwin-arm64", "tui-pkg-darwin-x64"}

    def test_candidates_need_sidecars_and_finals_need_packages(self):
        assert "tui-deb" not in resolve.required("v0.25.1-rc2")
        assert "sidecar-linux-x64" in resolve.required("v0.25.1-rc2")
        assert self.PACKAGES <= set(resolve.required("v0.25.1"))

    @pytest.mark.parametrize("tag", ["v0.25.1-rc4", "v0.25.1-rc10", "v0.26.0-rc1"])
    def test_candidates_since_rc4_must_carry_their_own_packages(self, tag):
        # Required, so a tag-triggered run waits for them instead of falling
        # back to rebuilding ("rebuilt" rows) when it catches them mid-upload.
        assert self.PACKAGES <= set(resolve.required(tag))

    @pytest.mark.parametrize("tag", ["v0.25.1-rc1", "v0.25.1-rc3", "v0.25.0-rc9"])
    def test_older_candidates_still_rebuild_theirs(self, tag):
        assert not self.PACKAGES & set(resolve.required(tag))

    def test_the_raw_terminal_binaries_go_by_what_the_release_carries(self):
        """gaia-cli-<platform>, except on a release from before that name."""
        assert resolve.expected_assets("v1.2.3")["tui-bin-linux-x64"] == (
            "gaia-cli-linux-amd64"
        )
        both = ["gaia-linux-amd64", "gaia-cli-linux-amd64"]
        assert resolve.expected_assets("v1.2.3", both)["tui-bin-linux-x64"] == (
            "gaia-cli-linux-amd64"
        )
        before = resolve.expected_assets("v0.25.0", ["gaia-windows-amd64.exe"])
        assert before["tui-bin-win-x64"] == "gaia-windows-amd64.exe"
        assert before["tui-bin-darwin-x64"] == "gaia-cli-darwin-amd64"

    def test_a_candidate_names_its_packages_with_its_own_version(self):
        names = resolve.expected_assets("v0.25.1-rc4")
        assert names["tui-deb"] == "gaia_0.25.1-rc.4_amd64.deb"
        assert names["tui-rpm"] == "gaia-0.25.1-rc.4.x86_64.rpm"
        assert names["tui-pkg-darwin-arm64"] == "gaia-0.25.1-rc.4-darwin-arm64.pkg"
        assert names["tui-pkg-darwin-x64"] == "gaia-0.25.1-rc.4-darwin-x64.pkg"

    def test_terminal_package_names_match_the_build_table(self):
        """The names this waits for are the ones installer/tui/artifacts.py builds."""
        sys.path.insert(0, str(REPO / "installer" / "tui"))
        try:
            spec = importlib.util.spec_from_file_location(
                "tui_artifacts", REPO / "installer" / "tui" / "artifacts.py"
            )
            artifacts = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(artifacts)
        finally:
            sys.path.remove(str(REPO / "installer" / "tui"))
        names = resolve.expected_assets("v1.2.3")
        built = {
            key: name
            for p in artifacts.ARTIFACTS
            for name, key in artifacts.artifacts_for(p, "1.2.3")
        }
        assert names["tui-deb"] == built["linux-x64-deb"]
        assert names["tui-rpm"] == built["linux-x64-rpm"]
        assert names["tui-pkg-darwin-arm64"] == built["darwin-arm64-pkg"]
        assert names["tui-pkg-darwin-x64"] == built["darwin-x64-pkg"]
        assert names["win-setup"] == built["win-x64-setup"]


# ── releases API retries ─────────────────────────────────────────────────────


RETRY_URL = "https://api.github.com/repos/amd/gaia/releases?per_page=100&page=1"


def _http_error(status: int, headers=None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(RETRY_URL, status, "error", headers or {}, None)


class _JsonResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class TestResolveReleaseRetries:
    URL = RETRY_URL

    @pytest.fixture(autouse=True)
    def _isolate_env(self, monkeypatch):
        for name in ("GITHUB_FETCH_RETRIES", "GH_TOKEN", "GITHUB_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        self.sleeps = []
        self.requests = []
        monkeypatch.setattr(resolve.time, "sleep", self.sleeps.append)

    def _urlopen(self, monkeypatch, *responses):
        """urlopen returning or raising each response in turn."""
        pending = list(responses)

        def fake(req, timeout):
            self.requests.append(req)
            item = pending.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        monkeypatch.setattr(resolve.urllib.request, "urlopen", fake)

    def test_retries_a_403_then_returns_the_json(self, monkeypatch):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "2")
        self._urlopen(
            monkeypatch,
            _http_error(403, {"Retry-After": "1"}),
            _JsonResponse(b'[{"tag_name": "v1.0.0"}]'),
        )

        assert resolve._get(self.URL) == [{"tag_name": "v1.0.0"}]
        assert len(self.requests) == 2
        assert self.sleeps == [1.0]

    def test_retries_a_429(self, monkeypatch):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "1")
        self._urlopen(
            monkeypatch,
            _http_error(429, {"Retry-After": "0"}),
            _JsonResponse(b"[]"),
        )

        assert resolve._get(self.URL) == []
        assert len(self.requests) == 2

    def test_exhausted_retries_name_the_url_status_attempts_and_setting(
        self, monkeypatch
    ):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "2")
        monkeypatch.setenv("GH_TOKEN", "test-token")
        self._urlopen(
            monkeypatch,
            *[_http_error(403, {"Retry-After": "0"}) for _ in range(3)],
        )

        with pytest.raises(RuntimeError) as caught:
            resolve._get(self.URL)
        message = str(caught.value)
        assert self.URL in message
        assert "HTTP 403" in message
        assert "3 attempt" in message
        assert "GITHUB_FETCH_RETRIES=2" in message
        assert "hourly quota" in message
        assert isinstance(caught.value.__cause__, urllib.error.HTTPError)
        assert len(self.requests) == 3
        assert self.sleeps == [0.0, 0.0]

    def test_default_is_no_retry_and_the_original_error_propagates(self, monkeypatch):
        error = _http_error(403)
        self._urlopen(monkeypatch, error)

        with pytest.raises(urllib.error.HTTPError) as caught:
            resolve._get(self.URL)
        assert caught.value is error
        assert len(self.requests) == 1
        assert self.sleeps == []

    def test_a_500_is_not_retried(self, monkeypatch):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "3")
        error = _http_error(500)
        self._urlopen(monkeypatch, error)

        with pytest.raises(urllib.error.HTTPError) as caught:
            resolve._get(self.URL)
        assert caught.value is error
        assert len(self.requests) == 1
        assert self.sleeps == []

    @pytest.mark.parametrize("value", ["not-a-number", "3.5", "-1", "6"])
    def test_invalid_retry_limit_is_rejected(self, monkeypatch, value):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", value)
        with pytest.raises(SystemExit, match="GITHUB_FETCH_RETRIES"):
            resolve._retry_limit()

    def test_a_wait_that_lands_exactly_on_the_budget_is_allowed(self, monkeypatch):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "1")
        self._urlopen(
            monkeypatch,
            _http_error(403, {"Retry-After": "30"}),
            _JsonResponse(b"[]"),
        )

        assert resolve._get(self.URL) == []
        assert self.sleeps == [30.0]
        assert len(self.requests) == 2

    def test_the_total_wait_cannot_be_pushed_past_the_budget(self, monkeypatch):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "3")
        self._urlopen(
            monkeypatch,
            _http_error(403, {"Retry-After": "20"}),
            _http_error(403, {"Retry-After": "10"}),
            _http_error(403, {"Retry-After": "1"}),
        )

        with pytest.raises(RuntimeError, match="wait budget"):
            resolve._get(self.URL)
        assert sum(self.sleeps) == 30.0
        assert len(self.requests) == 3

    @pytest.mark.parametrize(
        "env, expected",
        [
            ({"GITHUB_TOKEN": "g"}, "Bearer g"),
            ({"GH_TOKEN": "h"}, "Bearer h"),
            ({"GH_TOKEN": "h", "GITHUB_TOKEN": "g"}, "Bearer h"),
            ({}, None),
        ],
    )
    def test_token_header(self, monkeypatch, env, expected):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        self._urlopen(monkeypatch, _JsonResponse(b"[]"))

        resolve._get(self.URL)
        assert self.requests[0].get_header("Authorization") == expected

    def test_delay_prefers_retry_after_seconds(self):
        assert resolve._retry_delay(_http_error(403, {"Retry-After": "5"}), 1) == 5.0

    def test_delay_accepts_retry_after_as_an_http_date(self):
        when = email.utils.formatdate(time.time() + 5, usegmt=True)
        delay = resolve._retry_delay(_http_error(403, {"Retry-After": when}), 1)
        assert 3.0 <= delay <= 5.0

    def test_delay_uses_the_rate_limit_reset_epoch(self):
        reset = str(int(time.time()) + 10)
        delay = resolve._retry_delay(_http_error(403, {"X-RateLimit-Reset": reset}), 1)
        assert 8.0 <= delay <= 10.0

    def test_delay_falls_back_and_caps_at_30_seconds(self):
        assert resolve._retry_delay(_http_error(403), 1) == 0.5
        assert resolve._retry_delay(_http_error(403), 3) == 2.0
        assert resolve._retry_delay(_http_error(403, {"Retry-After": "600"}), 1) == 30.0


class _Body:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, *args):
        return self._body

    def close(self):
        pass


def _limit_error(status, headers, message="", url=RETRY_URL):
    body = json.dumps({"message": message}).encode() if message else b""
    return urllib.error.HTTPError(url, status, "error", headers, _Body(body))


class _LimitClock:
    """A fake clock and stubbed reads for the rate-limit tests."""

    TAG = "v1.0.0"

    @pytest.fixture(autouse=True)
    def _clock(self, monkeypatch):
        for name in ("GITHUB_FETCH_RETRIES", resolve.FIXTURE_ENV):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
        self.now = 0.0
        self.sleeps = []

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.now += seconds

        monkeypatch.setattr(resolve.time, "sleep", sleep)
        monkeypatch.setattr(resolve.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(resolve, "list_releases", lambda: [])

    def _complete(self):
        names = resolve.expected_assets(self.TAG)
        return {
            names[i]: f"https://example/{names[i]}" for i in resolve.required(self.TAG)
        }

    def _reads(self, monkeypatch, *results):
        pending = list(results)

        def fake(tag):
            item = pending.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        monkeypatch.setattr(resolve, "release_assets", fake)
        return pending

    def _run(self, tmp_path, wait_minutes):
        return resolve.main(
            [
                "--tag",
                self.TAG,
                "--wait-minutes",
                str(wait_minutes),
                "--out",
                str(tmp_path / "r.json"),
            ]
        )


class TestWaitRidesOutRateLimits(_LimitClock):
    """A rate-limited read during the asset wait is "not ready yet", not a failure."""

    def test_secondary_limit_waits_then_succeeds(self, monkeypatch, tmp_path, capsys):
        pending = self._reads(
            monkeypatch,
            None,
            _limit_error(
                403,
                {"X-RateLimit-Remaining": "4000"},
                "You have exceeded a secondary rate limit.",
            ),
            self._complete(),
        )
        assert self._run(tmp_path, 300) == 0
        assert pending == []
        assert self.sleeps == [60, 60.0]
        assert "secondary rate limit" in capsys.readouterr().out

    def test_exhausted_quota_waits_until_its_reset(self, monkeypatch, tmp_path):
        reset = str(int(time.time()) + 1800)
        self._reads(
            monkeypatch,
            _limit_error(
                403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}
            ),
            self._complete(),
        )
        assert self._run(tmp_path, 300) == 0
        assert 1790 <= self.sleeps[0] <= 1802

    def test_a_limit_wrapped_by_get_retries_is_still_recognised(
        self, monkeypatch, tmp_path
    ):
        cause = _limit_error(429, {"Retry-After": "45"})
        wrapped = RuntimeError("returned HTTP 429 after 2 attempt(s)")
        wrapped.__cause__ = cause
        self._reads(monkeypatch, wrapped, self._complete())
        assert self._run(tmp_path, 300) == 0
        assert self.sleeps == [45.0]

    def test_a_limit_past_the_deadline_fails_loudly(
        self, monkeypatch, tmp_path, capsys
    ):
        reset = str(int(time.time()) + 3600)
        self._reads(
            monkeypatch,
            _limit_error(
                403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}
            ),
        )
        assert self._run(tmp_path, 10) == 1
        out = capsys.readouterr().out
        assert "rate-limiting" in out and "X-RateLimit-Remaining=0" in out
        assert "Nothing was tested" in out
        assert self.sleeps == []

    def test_a_plain_forbidden_is_not_waited_on(self, monkeypatch, tmp_path, capsys):
        error = _limit_error(
            403,
            {"X-RateLimit-Remaining": "4000"},
            "Resource not accessible by integration",
        )
        self._reads(monkeypatch, error)
        with pytest.raises(urllib.error.HTTPError) as caught:
            self._run(tmp_path, 300)
        assert caught.value is error
        assert self.sleeps == []
        # GitHub's own reason is on record, so the next failure is diagnosable.
        out = capsys.readouterr().out
        assert "not a GitHub rate limit" in out
        assert "Resource not accessible by integration" in out
        assert "X-RateLimit-Remaining=4000" in out

    def test_a_forbidden_hidden_behind_get_retries_is_still_explained(
        self, monkeypatch, tmp_path, capsys
    ):
        cause = _limit_error(403, {}, "Must have admin rights to Repository.")
        wrapped = RuntimeError("returned HTTP 403 after 4 attempt(s)")
        wrapped.__cause__ = cause
        self._reads(monkeypatch, wrapped)
        with pytest.raises(RuntimeError) as caught:
            self._run(tmp_path, 300)
        assert caught.value is wrapped
        assert self.sleeps == []
        assert "Must have admin rights" in capsys.readouterr().out

    def test_a_404_still_means_not_published_yet(self, monkeypatch, tmp_path, capsys):
        self._reads(monkeypatch, None, self._complete())
        assert self._run(tmp_path, 300) == 0
        assert "not a GitHub rate limit" not in capsys.readouterr().out

    def test_a_server_error_is_not_waited_on(self, monkeypatch, tmp_path):
        error = _limit_error(500, {"Retry-After": "5"})
        self._reads(monkeypatch, error)
        with pytest.raises(urllib.error.HTTPError):
            self._run(tmp_path, 300)
        assert self.sleeps == []

    def test_an_unrelated_runtime_error_propagates(self, monkeypatch, tmp_path):
        self._reads(monkeypatch, RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            self._run(tmp_path, 300)


class TestReleaseListingRidesOutRateLimits(_LimitClock):
    """The first call, listing releases, waits out a rate limit like the asset wait.

    Other workflows can spend the shared token quota before this job starts, so
    the listing used to 403 before anything was tested (v0.27.0-rc6..rc8).
    """

    def _listings(self, monkeypatch, *results):
        pending = list(results)

        def fake():
            item = pending.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        monkeypatch.setattr(resolve, "list_releases", fake)
        return pending

    def _run_limited(self, tmp_path, wait_minutes, limit_minutes, tag=None):
        args = ["--wait-minutes", str(wait_minutes), "--out", str(tmp_path / "r.json")]
        if limit_minutes is not None:
            args += ["--rate-limit-minutes", str(limit_minutes)]
        return resolve.main(["--tag", tag or self.TAG, *args])

    def _exhausted(self, seconds):
        reset = str(int(time.time()) + seconds)
        return _limit_error(
            403,
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset},
            "API rate limit exceeded for installation.",
        )

    def test_a_limited_listing_waits_for_the_reset_then_resolves(
        self, monkeypatch, tmp_path, capsys
    ):
        pending = self._listings(monkeypatch, self._exhausted(1800), [])
        self._reads(monkeypatch, self._complete())
        assert self._run_limited(tmp_path, 0, 65) == 0
        assert pending == []
        assert len(self.sleeps) == 1 and 1790 <= self.sleeps[0] <= 1802
        assert "the release list: GitHub API rate limit" in capsys.readouterr().out

    def test_a_limit_wrapped_by_get_retries_is_recognised_on_the_listing(
        self, monkeypatch, tmp_path
    ):
        wrapped = RuntimeError("returned HTTP 403 after 2 attempt(s)")
        wrapped.__cause__ = self._exhausted(600)
        self._listings(monkeypatch, wrapped, [])
        self._reads(monkeypatch, self._complete())
        assert self._run_limited(tmp_path, 0, 65) == 0
        assert len(self.sleeps) == 1

    def test_repeated_limits_share_one_window(self, monkeypatch, tmp_path, capsys):
        # Two 40-min resets don't fit a 65-min window: the second fails.
        self._listings(monkeypatch, self._exhausted(2400), self._exhausted(2400))
        self._reads(monkeypatch, self._complete())
        assert self._run_limited(tmp_path, 0, 65) == 1
        assert len(self.sleeps) == 1
        out = capsys.readouterr().out
        assert "::error::the release list" in out and "Nothing was tested" in out

    def test_a_limit_past_the_window_fails_loudly_without_waiting(
        self, monkeypatch, tmp_path, capsys
    ):
        self._listings(monkeypatch, self._exhausted(3600 * 3))
        assert self._run_limited(tmp_path, 0, 65) == 1
        out = capsys.readouterr().out
        assert "::error::the release list" in out
        assert "API rate limit exceeded for installation" in out
        assert "X-RateLimit-Remaining=0" in out
        assert self.sleeps == []

    def test_without_a_window_a_dispatch_still_fails_at_once(
        self, monkeypatch, tmp_path
    ):
        self._listings(monkeypatch, self._exhausted(60))
        assert self._run_limited(tmp_path, 0, None) == 1
        assert self.sleeps == []

    def test_a_plain_forbidden_listing_is_not_waited_on(
        self, monkeypatch, tmp_path, capsys
    ):
        error = _limit_error(
            403,
            {"X-RateLimit-Remaining": "4000"},
            "Resource not accessible by integration",
        )
        self._listings(monkeypatch, error)
        with pytest.raises(urllib.error.HTTPError) as caught:
            self._run_limited(tmp_path, 0, 65)
        assert caught.value is error
        assert self.sleeps == []
        out = capsys.readouterr().out
        assert "not a GitHub rate limit" in out
        assert "Resource not accessible by integration" in out

    def test_a_listing_server_error_is_not_waited_on(self, monkeypatch, tmp_path):
        self._listings(monkeypatch, _limit_error(502, {"Retry-After": "5"}))
        with pytest.raises(urllib.error.HTTPError):
            self._run_limited(tmp_path, 0, 65)
        assert self.sleeps == []

    def test_the_window_also_covers_a_dispatch_asset_read(self, monkeypatch, tmp_path):
        self._listings(monkeypatch, [])
        self._reads(monkeypatch, self._exhausted(900), self._complete())
        assert self._run_limited(tmp_path, 0, 65) == 0
        assert len(self.sleeps) == 1

    def test_the_window_does_not_extend_the_asset_wait(
        self, monkeypatch, tmp_path, capsys
    ):
        # A dispatch (wait 0) with a missing asset still fails at once.
        self._listings(monkeypatch, [])
        self._reads(monkeypatch, None)
        assert self._run_limited(tmp_path, 0, 65) == 1
        assert self.sleeps == []
        assert "has no GitHub release yet" in capsys.readouterr().out

    def test_the_workflow_passes_a_rate_limit_window(self):
        text = (REPO / ".github/workflows/test_installers_headless.yml").read_text(
            encoding="utf-8"
        )
        assert "--rate-limit-minutes 65" in text


# ── checked-in release fixture ────────────────────────────────────────────────


class TestResolveReleaseFixture:
    @pytest.fixture(autouse=True)
    def _fixture(self, monkeypatch):
        for name in (
            "GITHUB_FETCH_RETRIES",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GITHUB_OUTPUT",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("GAIA_GITHUB_FIXTURE", str(FIXTURE))

        def no_network(*args, **kwargs):
            raise AssertionError("fixture reads must not call the network")

        monkeypatch.setattr(resolve.urllib.request, "urlopen", no_network)

    def test_list_releases_comes_from_the_fixture(self):
        releases = resolve.list_releases()
        assert [release["tag_name"] for release in releases] == [
            "v0.26.1-rc2",
            "v0.26.0",
        ]

    def test_pick_default_and_previous_stable_use_the_fixture(self):
        releases = resolve.list_releases()
        tag = resolve.pick_default(releases)
        assert tag == "v0.26.1-rc2"
        assert resolve.previous_stable(releases, tag)["tag_name"] == "v0.26.0"

    def test_release_assets_come_from_the_fixture(self):
        assets = resolve.release_assets("v0.26.1-rc2")
        assert assets is not None
        assert "gaia-0.26.1-rc.2-win-x64-setup.exe" in assets
        assert resolve.release_assets("v9.9.9") is None

    def test_main_writes_the_fixture_release_without_network(self, tmp_path):
        out = tmp_path / "release.json"
        assert resolve.main(["--out", str(out)]) == 0
        info = json.loads(out.read_text(encoding="utf-8"))
        assert info["tag"] == "v0.26.1-rc2"
        assert info["prev_tag"] == "v0.26.0"
        assert info["missing"] == {}
        assert info["core_published"] is True
        assert info["urls"]
        for name, url in info["urls"].items():
            assert url == (
                f"https://github.com/amd/gaia/releases/download/{info['tag']}/{name}"
            )
        assert info["prev_urls"]
        for name, url in info["prev_urls"].items():
            assert url == (
                "https://github.com/amd/gaia/releases/download/"
                f"{info['prev_tag']}/{name}"
            )

    def test_fixture_matches_the_live_transformations(self, monkeypatch):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        by_tag = {release["tag_name"]: release for release in data["releases"]}

        def fake_get(url):
            if "/tags/" in url:
                return by_tag[url.rsplit("/", 1)[-1]]
            return data["releases"]

        monkeypatch.delenv("GAIA_GITHUB_FIXTURE", raising=False)
        monkeypatch.setattr(resolve, "_get", fake_get)
        live_releases = resolve.list_releases()
        live_tag = resolve.pick_default(live_releases)
        live_assets = resolve.release_assets(live_tag)

        monkeypatch.setenv("GAIA_GITHUB_FIXTURE", str(FIXTURE))
        fixture_releases = resolve.list_releases()
        fixture_tag = resolve.pick_default(fixture_releases)
        fixture_assets = resolve.release_assets(fixture_tag)

        assert fixture_releases == live_releases
        assert fixture_tag == live_tag
        assert fixture_assets == live_assets

    def test_main_rejects_invalid_retries_even_with_a_fixture(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("GITHUB_FETCH_RETRIES", "not-a-number")
        with pytest.raises(SystemExit, match="must be an integer"):
            resolve.main(["--out", str(tmp_path / "release.json")])

    def test_a_missing_fixture_fails_loudly(self, monkeypatch, tmp_path):
        missing = tmp_path / "missing.json"
        monkeypatch.setenv("GAIA_GITHUB_FIXTURE", str(missing))
        with pytest.raises(SystemExit, match="could not read GAIA_GITHUB_FIXTURE"):
            resolve.list_releases()

    def test_a_malformed_fixture_fails_loudly(self, monkeypatch, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"releases": [{"assets": []}]}), encoding="utf-8")
        monkeypatch.setenv("GAIA_GITHUB_FIXTURE", str(bad))
        with pytest.raises(SystemExit, match="without a string tag_name"):
            resolve.list_releases()


# ── phase records and the gate ───────────────────────────────────────────────


@pytest.fixture
def results(tmp_path):
    r = tmp_path / "row.json"
    _journey(
        "init",
        "--results",
        str(r),
        "--row",
        "demo-row",
        "--title",
        "Demo",
        "--os-label",
        "X",
        "--installer",
        "k",
        "--release",
        "v9.9.9",
        "--source",
        "release",
        check=True,
    )
    return r


def _thresholds(tmp_path, rows):
    t = tmp_path / "thresholds.json"
    t.write_text(
        json.dumps(
            {
                "gated_metrics": [
                    "install",
                    "launch_to_healthy",
                    "upgrade",
                    "uninstall",
                ],
                "rows": rows,
            }
        )
    )
    return t


def _phase_script(tmp_path, behaviours):
    """A stand-in phase command: per phase, (exit code, output, finding or None)."""
    script = tmp_path / "phase.py"
    script.write_text(
        "import json, os, subprocess, sys\n"
        f"B = {behaviours!r}\n"
        "code, out, finding = B.get(sys.argv[1], (0, '', None))\n"
        "print(out)\n"
        "if finding:\n"
        f"    subprocess.check_call([sys.executable, {str(HEADLESS / 'journey.py')!r}, 'finding',\n"
        "        '--results', os.environ['RESULTS'], '--phase', sys.argv[1],\n"
        "        '--known', os.environ['KNOWN'], '--text', finding])\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script), "{phase}"]


def _known(tmp_path, entries):
    k = tmp_path / "known.json"
    k.write_text(json.dumps({"entries": entries}))
    return k


def _run(results, tmp_path, phases, behaviours, known=(), thresholds=None, skip=()):
    k = _known(tmp_path, list(known))
    env = {k_: v for k_, v in os.environ.items() if k_ != "GITHUB_STEP_SUMMARY"}
    env.update(RESULTS=str(results), KNOWN=str(k))
    args = [
        sys.executable,
        str(HEADLESS / "journey.py"),
        "run",
        "--results",
        str(results),
        "--phases",
        " ".join(phases),
        "--known",
        str(k),
        "--thresholds",
        str(thresholds or _thresholds(tmp_path, {})),
    ]
    for s in skip:
        args += ["--skip", s]
    args += ["--", *_phase_script(tmp_path, behaviours)]
    out = subprocess.run(args, capture_output=True, text=True, env=env)
    return out, json.loads(results.read_text())


class TestJourney:
    def test_run_times_each_phase_and_stops_at_the_first_failure(
        self, results, tmp_path
    ):
        out, data = _run(
            results,
            tmp_path,
            ["install", "launch", "health"],
            {"launch": (7, "boom", None)},
        )
        assert out.returncode == 1
        p = data["phases"]
        assert p["install"]["status"] == "pass" and p["install"]["seconds"] >= 0
        assert p["launch"]["status"] == "fail" and p["launch"]["exit_code"] == 7
        assert p["health"]["status"] == "skipped"

    def test_a_known_failure_shows_its_issue_and_the_journey_continues(
        self, results, tmp_path
    ):
        known = [
            {
                "issue": 1234,
                "rows": ["demo-row"],
                "phase": "health",
                "kind": "failure",
                "signature": "GLIBC_2.38' not found",
            }
        ]
        out, data = _run(
            results,
            tmp_path,
            ["health", "uninstall"],
            {"health": (1, "version `GLIBC_2.38' not found", None)},
            known,
        )
        assert out.returncode == 0, out.stdout
        assert data["phases"]["health"] == {
            **data["phases"]["health"],
            "status": "known",
            "issue": 1234,
        }
        assert data["phases"]["uninstall"]["status"] == "pass"
        assert "known #1234" in out.stdout

    def test_a_known_entry_does_not_excuse_a_different_failure(self, results, tmp_path):
        known = [
            {
                "issue": 1234,
                "rows": ["demo-row"],
                "phase": "health",
                "kind": "failure",
                "signature": "GLIBC_2.38' not found",
            }
        ]
        out, data = _run(
            results,
            tmp_path,
            ["health"],
            {"health": (1, "something else", None)},
            known,
        )
        assert out.returncode == 1
        assert data["phases"]["health"]["status"] == "fail"

    def test_a_known_bug_that_stops_reproducing_fails_the_row(self, results, tmp_path):
        known = [
            {
                "issue": 1234,
                "rows": ["demo-row"],
                "phase": "health",
                "kind": "failure",
                "signature": "GLIBC_2.38' not found",
            }
        ]
        out, _ = _run(results, tmp_path, ["health"], {}, known)
        assert out.returncode == 1
        assert "known bug #1234 no longer reproduces" in out.stdout

    def test_a_blocking_known_failure_skips_the_rest_without_failing(
        self, results, tmp_path
    ):
        known = [
            {
                "issue": 99,
                "rows": ["demo-row"],
                "phase": "install",
                "kind": "failure",
                "signature": "Failed to build `cryptography",
                "blocks": True,
            }
        ]
        out, data = _run(
            results,
            tmp_path,
            ["install", "launch"],
            {"install": (1, "error: Failed to build `cryptography==50.0.2`", None)},
            known,
        )
        assert out.returncode == 0, out.stdout
        assert data["phases"]["launch"] == {
            **data["phases"]["launch"],
            "status": "skipped",
            "issue": 99,
        }

    def test_a_new_finding_fails_the_row_but_not_the_phases_after_it(
        self, results, tmp_path
    ):
        out, data = _run(
            results,
            tmp_path,
            ["install", "launch"],
            {"install": (0, "", "gaia-ui is not on PATH")},
        )
        assert out.returncode == 1
        assert data["phases"]["launch"]["status"] == "pass"
        assert data["findings"] == ["gaia-ui is not on PATH"]

    def test_a_known_finding_is_reported_and_does_not_fail(self, results, tmp_path):
        known = [
            {
                "issue": 5,
                "rows": ["demo-row"],
                "phase": "install",
                "kind": "finding",
                "signature": "not on PATH",
            }
        ]
        out, data = _run(
            results,
            tmp_path,
            ["install"],
            {"install": (0, "", "`gaia-ui` is not on PATH")},
            known,
        )
        assert out.returncode == 0, out.stdout
        assert data.get("findings") is None
        assert data["known_findings"][0]["issue"] == 5

    def test_skip_records_not_applicable(self, results, tmp_path):
        out, data = _run(
            results,
            tmp_path,
            ["download", "install"],
            {},
            skip=["download=rebuilt in this run"],
        )
        assert out.returncode == 0
        assert data["phases"]["download"] == {
            "status": "n/a",
            "reason": "rebuilt in this run",
        }

    def test_a_phase_over_its_threshold_fails_naming_row_phase_and_numbers(
        self, results, tmp_path
    ):
        data = json.loads(results.read_text())
        data["phases"]["install"] = {"status": "pass", "seconds": 300.0}
        results.write_text(json.dumps(data))
        t = _thresholds(
            tmp_path, {"demo-row": {"metrics": {"install": {"threshold": 120}}}}
        )
        out = _journey("finish", "--results", str(results), "--thresholds", str(t))
        assert out.returncode == 1
        assert "demo-row / install: took 300s, over its 120s threshold" in out.stdout
        assert "install_time_thresholds.json" in out.stdout

    def test_no_threshold_is_a_warning_not_a_pass_or_a_failure(self, results, tmp_path):
        data = json.loads(results.read_text())
        data["phases"]["install"] = {"status": "pass", "seconds": 30.0}
        results.write_text(json.dumps(data))
        out = _journey(
            "finish",
            "--results",
            str(results),
            "--thresholds",
            str(_thresholds(tmp_path, {})),
        )
        assert out.returncode == 0
        assert "::warning::demo-row / install: no threshold yet" in out.stdout

    def test_download_is_never_gated(self):
        r = {"row": "x", "phases": {"download": {"status": "pass", "seconds": 999.0}}}
        t = {
            "gated_metrics": ["install"],
            "rows": {"x": {"metrics": {"download": {"threshold": 1}}}},
        }
        assert journey.check_thresholds(r, t) == ([], [])

    def test_launch_to_healthy_is_launch_plus_health(self):
        r = {
            "phases": {
                "launch": {"status": "pass", "seconds": 10.0},
                "health": {"status": "pass", "seconds": 50.0},
                "install": {"status": "known", "seconds": 3.0},
            }
        }
        assert journey.metrics_of(r) == {"launch_to_healthy": 60.0}

    def test_bounded_kills_a_command_that_overruns(self):
        out = _journey(
            "bounded",
            "--seconds",
            "1",
            "--",
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        )
        assert out.returncode == 124

    def test_a_phase_whose_output_the_console_cannot_encode_still_passes(
        self, results, tmp_path
    ):
        # The phase writes UTF-8 bytes, as gaia-cli does; only the relay's own
        # console is cp1252, as on a Windows runner.
        script = tmp_path / "utf8_phase.py"
        script.write_text(
            "import sys\n" "sys.stdout.buffer.write('\\u274c failed\\n'.encode())\n",
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
        env["PYTHONIOENCODING"] = "cp1252"
        out = subprocess.run(
            [
                sys.executable,
                str(HEADLESS / "journey.py"),
                "run",
                "--results",
                str(results),
                "--phases",
                "health",
                "--thresholds",
                str(_thresholds(tmp_path, {})),
                "--",
                sys.executable,
                str(script),
                "{phase}",
            ],
            capture_output=True,
            text=True,
            encoding="cp1252",
            errors="replace",
            env=env,
        )
        assert "Traceback" not in out.stderr, out.stderr
        assert out.returncode == 0, out.stdout + out.stderr
        assert json.loads(results.read_text())["phases"]["health"]["status"] == "pass"

    def test_summarize_fails_when_any_row_failed(self, tmp_path):
        d = tmp_path / "res"
        d.mkdir()
        (d / "a.json").write_text(
            json.dumps(
                {
                    "row": "a",
                    "release": "v1",
                    "phases": {"install": {"status": "pass", "seconds": 1}},
                }
            )
        )
        (d / "b.json").write_text(
            json.dumps(
                {
                    "row": "b",
                    "release": "v1",
                    "phases": {"install": {"status": "fail", "seconds": 1}},
                }
            )
        )
        out = _journey(
            "summarize", "--dir", str(d), "--out", str(tmp_path / "all.json")
        )
        assert out.returncode == 1
        assert "| `a` |" in out.stdout and "| `b` |" in out.stdout
        assert len(json.loads((tmp_path / "all.json").read_text())["results"]) == 2


class TestKnownFailuresFile:
    def test_every_entry_names_an_issue_a_row_a_phase_and_a_signature(self):
        data = json.loads(
            (HEADLESS / "known_failures.json").read_text(encoding="utf-8")
        )
        rows = _workflow_rows()
        for e in data["entries"]:
            assert isinstance(e["issue"], int) and e["issue"] > 0
            assert e["phase"] in journey.PHASES and e["kind"] in ("failure", "finding")
            assert e["signature"].strip()
            for row in e["rows"]:
                assert row in rows, f"#{e['issue']} names unknown row {row}"
                assert (
                    e["phase"] in rows[row]["phases"].split()
                ), f"{row} has no {e['phase']} phase"


class TestKnownFailureSchedule:
    ENTRY = {"issue": 5527}

    @staticmethod
    def _issue(state="OPEN", reason=None, milestone="v0.25.5 — Critical bugs"):
        return {
            "state": state,
            "stateReason": reason,
            "milestone": {"title": milestone} if milestone else None,
        }

    def test_an_open_issue_on_an_unshipped_milestone_may_stay(self):
        assert journey.unscheduled_known(self.ENTRY, self._issue(), False) is None

    def test_a_fixed_issue_stays_until_its_release_ships(self):
        issue = self._issue("CLOSED", "COMPLETED")
        assert journey.unscheduled_known(self.ENTRY, issue, False) is None

    def test_an_entry_past_its_shipped_milestone_fails(self):
        # #5527 at v0.25.2: still milestoned v0.25.2, released, journeys still green.
        issue = self._issue(milestone="v0.25.2 — Polish & security")
        assert "has shipped" in journey.unscheduled_known(self.ENTRY, issue, True)

    @pytest.mark.parametrize("milestone", [None, "Backlog"])
    def test_an_entry_without_a_release_milestone_fails(self, milestone):
        issue = self._issue(milestone=milestone)
        assert "no release milestone" in journey.unscheduled_known(
            self.ENTRY, issue, False
        )

    def test_an_issue_closed_unfixed_fails(self):
        issue = self._issue("CLOSED", "NOT_PLANNED")
        assert "without a fix" in journey.unscheduled_known(self.ENTRY, issue, False)


# ── the fake model server ────────────────────────────────────────────────────


@pytest.fixture
def server():
    fake._lemonade_version = "1.2.3"
    fake._loaded.clear()
    httpd = fake.LoopbackServer(("127.0.0.1", 0), fake.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _call(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.read().decode()


@pytest.mark.allow_network  # loopback only: the server under test
class TestFakeModelServer:
    def test_health_reports_version_and_whatever_was_loaded(self, server):
        _call(
            f"{server}/api/v1/load",
            {"model_name": "Some-Model-GGUF", "ctx_size": 32768},
        )
        health = json.loads(_call(f"{server}/api/v1/health"))
        assert health["status"] == "ok" and health["version"] == "1.2.3"
        assert health["all_models_loaded"][0]["recipe_options"]["ctx_size"] == 32768
        models = json.loads(_call(f"{server}/v1/models"))["data"]
        assert [m["id"] for m in models] == ["Some-Model-GGUF"] and models[0][
            "downloaded"
        ] is True

    def test_chat_answers_streamed_and_not(self, server):
        plain = json.loads(
            _call(f"{server}/api/v1/chat/completions", {"model": "m", "messages": []})
        )
        assert plain["choices"][0]["message"]["content"] == fake.ANSWER
        streamed = _call(
            f"{server}/api/v1/chat/completions",
            {"model": "m", "messages": [], "stream": True},
        )
        assert streamed.rstrip().endswith("data: [DONE]")
        text = "".join(
            json.loads(line[6:])["choices"][0]["delta"].get("content", "")
            for line in streamed.splitlines()
            if line.startswith("data: {")
        )
        assert text == fake.ANSWER

    def test_embeddings_are_unit_vectors_one_per_input(self, server):
        out = json.loads(
            _call(f"{server}/api/v1/embeddings", {"model": "e", "input": ["a", "b"]})
        )
        assert len(out["data"]) == 2
        vec = out["data"][0]["embedding"]
        assert len(vec) == fake.EMBED_DIM and abs(sum(v * v for v in vec) - 1.0) < 1e-6

    def test_unknown_endpoints_404_rather_than_pretend(self, server):
        with pytest.raises(urllib.error.HTTPError) as err:
            _call(f"{server}/api/v1/nonsense")
        assert err.value.code == 404


# ── thresholds ───────────────────────────────────────────────────────────────


class TestThresholds:
    def test_formula(self):
        assert propose.threshold(10) == 70  # +60 s floor dominates small phases
        assert propose.threshold(300) == 450  # x1.5 dominates slow ones
        assert propose.p95([10, 20, 30]) == pytest.approx(29.0)

    def test_build_records_counts_and_sources(self):
        samples = {"r": {"install": [10.0, 12.0, 14.0], "download": [5.0, 50.0, 8.0]}}
        meta = {"r": {"runner_images": {"win25/1"}, "runs": [1, 2, 3]}}
        out = propose.build(samples, meta, [1, 2, 3], "v0.25.1-rc2")
        m = out["rows"]["r"]["metrics"]
        assert m["install"]["samples"] == 3 and m["install"][
            "threshold"
        ] == propose.threshold(m["install"]["p95"])
        assert "threshold" not in m["download"]
        assert out["rows"]["r"]["source_runs"] == [1, 2, 3]

    def test_checked_in_thresholds_trace_to_real_runs(self):
        data = json.loads(THRESHOLDS.read_text())
        assert data["gated_metrics"] == propose.GATED
        assert "download" not in data["gated_metrics"]
        rows = _workflow_rows()
        for row, entry in data["rows"].items():
            assert row in rows, f"{row} has a threshold but no row in the workflow"
            assert entry["source_runs"], f"{row} has no source runs"
            for metric, e in entry["metrics"].items():
                if "threshold" in e:
                    assert (
                        e["samples"] >= 3
                    ), f"{row}/{metric}: threshold from {e['samples']} samples"
                    assert e["threshold"] == propose.threshold(
                        e["p95"]
                    ), f"{row}/{metric} does not follow the formula"


# ── the workflow and the scripts agree ───────────────────────────────────────


def _workflow_rows():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    rows = {}
    for job in ("windows", "posix"):
        for entry in wf["jobs"][job]["strategy"]["matrix"]["include"]:
            rows[entry["row"]] = entry
    return rows


class TestWorkflow:
    def test_every_row_uses_known_phases(self):
        for row, entry in _workflow_rows().items():
            phases = entry["phases"].split()
            assert phases and set(phases) <= set(journey.PHASES), row
            assert phases == [
                p for p in journey.PHASES if p in phases
            ], f"{row}: phases out of journey order"

    def test_every_kind_has_a_script_branch(self):
        posix = (HEADLESS / "posix-journey.sh").read_text(encoding="utf-8")
        windows = (HEADLESS / "windows-journey.ps1").read_text(encoding="utf-8")
        for row, entry in _workflow_rows().items():
            script = windows if row.startswith("win-") else posix
            assert (
                entry["kind"] in script
            ), f"{row}: kind {entry['kind']} unknown to its script"

    def test_windows_uninstall_waits_for_the_deferred_venv_delete(self):
        # gaia uninstall hands the venv to a helper that runs after it exits;
        # checking leftovers straight away races it.
        windows = (HEADLESS / "windows-journey.ps1").read_text(encoding="utf-8")
        step = windows[windows.index("'uninstall' {") : windows.index("'leftovers' {")]
        run = step.index('gaia.exe" uninstall --purge')
        wait = step.index(
            'while (((Test-Path "$gaiaHome\\venv") -or (Test-Path "$gaiaHome\\bin"))'
        )
        assert run < wait < step.index("} else {", wait)
        assert "gaia-uninstall-*-*.log" in step
        uninstall_src = (
            REPO / "src" / "gaia" / "installer" / "uninstall_command.py"
        ).read_text(encoding="utf-8")
        assert 'f"gaia-uninstall-{venv.name}-{os.getpid()}.log"' in uninstall_src

    def test_pull_request_trigger_has_no_base_branch_filter(self):
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        assert "branches" not in wf[True]["pull_request"]

    def test_resolve_step_passes_tokens_retries_and_the_pr_fixture(self):
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        step = next(s for s in wf["jobs"]["resolve"]["steps"] if s.get("id") == "r")
        assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
        assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
        retries = step["env"]["GITHUB_FETCH_RETRIES"]
        assert "github.event_name != 'pull_request'" in retries
        assert "'3'" in retries
        fixture = step["env"]["GAIA_GITHUB_FIXTURE"]
        assert "github.event_name == 'pull_request'" in fixture
        assert "tests/fixtures/github/releases.json" in fixture


class TestScriptsRefuseOutsideCi:
    @pytest.mark.skipif(
        os.name == "nt", reason="bash script; the Windows twin is checked below"
    )
    def test_posix_journey_refuses_without_github_actions(self, tmp_path):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "WORK": str(tmp_path / "w"),
        }
        out = subprocess.run(
            ["bash", str(HEADLESS / "posix-journey.sh"), "install"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert out.returncode != 0
        assert "refusing to run outside GitHub Actions" in out.stderr
        assert not (tmp_path / "w").exists()

    def test_both_scripts_check_ci_before_touching_anything(self):
        posix = (HEADLESS / "posix-journey.sh").read_text(encoding="utf-8")
        windows = (HEADLESS / "windows-journey.ps1").read_text(encoding="utf-8")
        assert posix.index("refusing to run outside GitHub Actions") < posix.index(
            "mkdir -p"
        )
        assert windows.index("refusing to run outside GitHub Actions") < windows.index(
            "New-Item"
        )
        assert "RUNNER_TEMP" in posix and "RUNNER_TEMP" in windows


def _posix_function(name: str) -> str:
    script = (HEADLESS / "posix-journey.sh").read_text(encoding="utf-8")
    start = script.index(f"\n{name}() {{\n") + 1
    return script[start : script.index("\n}\n", start) + 3]


@pytest.mark.skipif(os.name == "nt", reason="bash script")
class TestLaunchWaitsForTheMainLog:
    """A cold AppImage can open electron-main.log just past the 10s check."""

    def _wait(self, tmp_path, app: str, writer: str, seconds: int):
        log = tmp_path / "electron-main.log"
        body = (
            "set -u\n"
            f"LOGS={str(tmp_path)!r}\n"
            f"LOG={str(log)!r}\n"
            ': > "$LOGS/app.err"\n'
            'die() { echo "DIE: $*" >&2; exit 1; }\n'
            + _posix_function("wait_for_main_log")
            + f"{app}\n"
            "trap 'kill $pid 2>/dev/null' EXIT\n"
            f"{writer}\n"
            f'wait_for_main_log "$pid" "$LOG" {seconds}\n'
        )
        return subprocess.run(
            ["bash", "-c", body], capture_output=True, text=True, timeout=60
        )

    def test_a_log_written_after_the_check_starts_passes(self, tmp_path):
        out = self._wait(tmp_path, "sleep 30 & pid=$!", '(sleep 2; : > "$LOG") &', 10)
        assert out.returncode == 0, out.stderr

    def test_a_running_app_that_never_writes_the_log_fails(self, tmp_path):
        out = self._wait(tmp_path, "sleep 30 & pid=$!", ":", 2)
        assert out.returncode == 1
        assert "is running but wrote no" in out.stderr
        assert "within 12s of launch" in out.stderr

    def test_an_app_that_exits_first_fails_at_once(self, tmp_path):
        out = self._wait(tmp_path, "true & pid=$!; wait $pid", ":", 30)
        assert out.returncode == 1
        assert "the app exited without writing" in out.stderr

    def test_launch_uses_the_wait_not_a_one_shot_check(self):
        launch = _posix_function("launch_agent_ui")
        assert "wait_for_main_log" in launch
        assert '[ -f "${GAIA_HOME}/electron-main.log" ] ||' not in launch


# ── one copy of the release files on pull requests ───────────────────────────

MIRROR_TAG = "v0.26.1-rc2"
RELEASES_PAGE = "https://github.com/amd/gaia/releases"
MIRROR_ACTION = REPO / ".github" / "actions" / "release-mirror" / "action.yml"
MIRROR_CACHE = REPO / ".github" / "workflows" / "release_mirror_cache.yml"
EVAL = REPO / ".github" / "workflows" / "eval_flagship.yml"
PLATFORMS = ("linux-x64", "win32-x64", "darwin-arm64", "darwin-x64")


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _mirror_release(**files: bytes):
    return {
        "tag": MIRROR_TAG,
        "assets": {
            name: {
                "name": name,
                "browser_download_url": f"{RELEASES_PAGE}/download/{MIRROR_TAG}/{name}",
                "digest": "sha256:" + hashlib.sha256(body).hexdigest(),
            }
            for name, body in files.items()
        },
    }


class TestReleaseMirror:
    @pytest.fixture(autouse=True)
    def _offline(self, monkeypatch):
        monkeypatch.setenv("GAIA_GITHUB_FIXTURE", str(FIXTURE))
        self.urls = []
        self.served = {}

        def fake_download(url, dest):
            self.urls.append(url)
            dest.write_bytes(self.served[url.rsplit("/", 1)[-1]])

        monkeypatch.setattr(mirror, "download", fake_download)

    def test_every_fixture_asset_has_a_digest(self):
        for release in json.loads(FIXTURE.read_text(encoding="utf-8"))["releases"]:
            for asset in release["assets"]:
                assert mirror._DIGEST_RE.match(asset["digest"]), asset["name"]

    def test_the_script_files_are_the_ones_the_release_carries(self):
        release = mirror.load_release()
        assert release["tag"] == MIRROR_TAG
        names = mirror.wanted(release, [f"scripts:{p}" for p in PLATFORMS])
        # Three binaries a platform, and four small files shared by all of them.
        assert len(names) == len(set(names)) == 3 * 4 + 4
        assert "gaia-core-win32-x64.tar.gz" in names
        assert "gaia-agent-win32-x64.exe" in names
        assert "gaia-cli-darwin-amd64" in names

    def test_a_release_with_gaiacpp_brings_it_too(self):
        # Without it install.sh would carry on, and test an install with no gaiacpp.
        published = {"gaiacpp-SHA256SUMS.txt": {}}
        files = {p: mirror.script_files(p, published) for p in PLATFORMS}
        assert "gaiacpp-windows-x64.exe" in files["win32-x64"]
        assert "gaiacpp-linux-x64" in files["linux-x64"]
        assert "gaiacpp-darwin-arm64" in files["darwin-arm64"]
        assert not any("gaiacpp" in name for name in files["darwin-x64"])

    def test_the_names_are_the_ones_the_install_scripts_ask_for(self):
        sh = (REPO / "installer/scripts/install.sh").read_text(encoding="utf-8")
        ps1 = (REPO / "installer/scripts/install.ps1").read_text(encoding="utf-8")
        for name in mirror.script_files("win32-x64", {"gaiacpp-SHA256SUMS.txt": {}}):
            # install.ps1 builds the agent's name; gaia-agent.yaml is the app's own.
            if name not in ("gaia-agent-win32-x64.exe", "gaia-agent.yaml"):
                assert name in ps1, name
        for name in ("gaia-core-SHA256SUMS.txt", "gaia-tui-SHA256SUMS.txt"):
            assert name in sh
        assert "gaia-agent-release.json" in sh

    @pytest.mark.parametrize("want", ["nope", "scripts:beos"])
    def test_an_unknown_request_is_an_error(self, want):
        with pytest.raises(SystemExit, match="expected"):
            mirror.wanted(mirror.load_release(), [want])

    def test_a_good_copy_is_not_downloaded_again(self, tmp_path):
        self.served = {"a": b"alpha", "b": b"beta"}
        release = _mirror_release(**self.served)
        assert mirror.fill(tmp_path, release, ["a", "b"]) == ["a", "b"]
        assert mirror.fill(tmp_path, release, ["a", "b"]) == []
        assert self.urls == [
            f"{RELEASES_PAGE}/download/{MIRROR_TAG}/{name}" for name in ("a", "b")
        ]
        assert (tmp_path / "download" / MIRROR_TAG / "a").read_bytes() == b"alpha"

    def test_a_bad_cached_copy_is_replaced_and_says_so(self, tmp_path, capsys):
        self.served = {"a": b"alpha"}
        release = _mirror_release(**self.served)
        mirror.fill(tmp_path, release, ["a"])
        cached = tmp_path / "download" / MIRROR_TAG / "a"
        cached.write_bytes(b"tampered")
        assert mirror.fill(tmp_path, release, ["a"]) == ["a"]
        assert cached.read_bytes() == b"alpha"
        assert "::warning::the cached a has SHA-256" in capsys.readouterr().out

    def test_a_bad_download_fails_and_leaves_nothing(self, tmp_path):
        release = _mirror_release(a=b"alpha")
        self.served = {"a": b"not alpha"}
        with pytest.raises(SystemExit, match="the downloaded a has SHA-256"):
            mirror.fill(tmp_path, release, ["a"])
        assert [p for p in tmp_path.rglob("*") if p.is_file()] == []

    def test_an_asset_without_a_digest_is_refused(self, tmp_path):
        release = _mirror_release(a=b"alpha")
        del release["assets"]["a"]["digest"]
        with pytest.raises(SystemExit, match="no sha256 digest for a"):
            mirror.fill(tmp_path, release, ["a"])
        assert self.urls == []

    def test_a_row_never_downloads(self, tmp_path):
        self.served = {"a": b"alpha", "b": b"beta"}
        release = _mirror_release(**self.served)
        mirror.fill(tmp_path / "all", release, ["a"])
        mirror.pick(tmp_path / "all", tmp_path / "row", release, ["a"])
        assert mirror.check(tmp_path / "row", release) == ["a"]
        with pytest.raises(SystemExit, match="b in .* is missing"):
            mirror.pick(tmp_path / "all", tmp_path / "row", release, ["b"])
        (tmp_path / "row" / "download" / MIRROR_TAG / "a").write_bytes(b"tampered")
        with pytest.raises(SystemExit, match="a in .* has SHA-256"):
            mirror.check(tmp_path / "row", release)
        assert len(self.urls) == 1

    def test_check_refuses_an_empty_folder_and_a_stray_file(self, tmp_path):
        release = _mirror_release(a=b"alpha")
        with pytest.raises(SystemExit, match="holds no release files"):
            mirror.check(tmp_path, release)
        (tmp_path / "stray").write_bytes(b"x")
        with pytest.raises(SystemExit, match="is not a file of"):
            mirror.check(tmp_path, release)


class TestReleaseMirrorDownload:
    """The network step: what is retried, and what fails at once."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        monkeypatch.setattr(mirror.time, "sleep", lambda seconds: None)

    def _serve(self, monkeypatch, *results):
        queue = list(results)

        def fake(url, timeout):
            result = queue.pop(0)
            if isinstance(result, Exception):
                raise result
            return _JsonResponse(result)

        monkeypatch.setattr(mirror.urllib.request, "urlopen", fake)
        monkeypatch.setattr(
            mirror.shutil, "copyfileobj", lambda src, dst, n: dst.write(src.read())
        )
        return queue

    def test_a_dropped_connection_is_retried(self, monkeypatch, tmp_path):
        self._serve(monkeypatch, ConnectionResetError("reset"), b"alpha")
        mirror.download("https://example.test/a", tmp_path / "a")
        assert (tmp_path / "a").read_bytes() == b"alpha"

    def test_a_404_fails_at_once_naming_the_url(self, monkeypatch, tmp_path):
        left = self._serve(monkeypatch, _http_error(404), b"alpha")
        with pytest.raises(SystemExit, match="could not download https://example"):
            mirror.download("https://example.test/a", tmp_path / "a")
        assert left == [b"alpha"]

    def test_it_gives_up_loudly(self, monkeypatch, tmp_path):
        self._serve(monkeypatch, *[TimeoutError("slow")] * mirror.ATTEMPTS)
        with pytest.raises(SystemExit, match=f"attempt {mirror.ATTEMPTS}"):
            mirror.download("https://example.test/a", tmp_path / "a")


def _mirrored_row(tmp_path, asset_id: str, kind: str, body=b"the installer"):
    """A download phase's inputs, with the row's installer already mirrored."""
    temp = tmp_path / "temp"
    name = resolve.expected_assets(MIRROR_TAG)[asset_id]
    folder = temp / "release-mirror" / "download" / MIRROR_TAG
    folder.mkdir(parents=True)
    (folder / name).write_bytes(body)
    env = {k: v for k, v in os.environ.items() if k != "GAIA_GITHUB_FIXTURE"}
    release = tmp_path / "release.json"
    subprocess.run(
        [sys.executable, str(HEADLESS / "resolve_release.py"), "--out", str(release)],
        env={**env, "GAIA_GITHUB_FIXTURE": str(FIXTURE), "GITHUB_OUTPUT": ""},
        check=True,
        capture_output=True,
    )
    env.update(
        GITHUB_ACTIONS="true",
        CI="true",
        RUNNER_TEMP=str(temp),
        WORK=str(temp / "journey"),
        RELEASE_JSON=str(release),
        RELEASE_MIRROR=str(temp / "release-mirror"),
        KIND=kind,
        PYTHON=sys.executable,
    )
    return env, temp / "journey" / "dl" / name


class TestJourneysUseTheMirror:
    @pytest.mark.skipif(os.name == "nt", reason="bash script")
    def test_posix_download_copies_it_instead_of_fetching(self, tmp_path):
        env, dest = _mirrored_row(tmp_path, "tui-deb", "tui-deb")
        out = subprocess.run(
            ["bash", str(HEADLESS / "posix-journey.sh"), "download"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert out.returncode == 0, out.stderr
        assert "GET " not in out.stdout
        assert dest.read_bytes() == b"the installer"

    @pytest.mark.skipif(os.name != "nt", reason="Windows paths")
    def test_windows_download_copies_it_instead_of_fetching(self, tmp_path):
        env, dest = _mirrored_row(tmp_path, "win-setup", "win-setup")
        shell = shutil.which("pwsh") or shutil.which("powershell")
        script = str(HEADLESS / "windows-journey.ps1")
        out = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass"]
            + ["-File", script, "-Step", "download"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert out.returncode == 0, out.stdout + out.stderr
        assert "GET " not in out.stdout
        assert dest.read_bytes() == b"the installer"

    def test_both_scripts_point_the_installers_at_the_mirror(self):
        for name in ("posix-journey.sh", "windows-journey.ps1"):
            text = (HEADLESS / name).read_text(encoding="utf-8")
            for variable in ("GAIA_RELEASES_URL", "GAIA_RC_FLAGSHIP_URL"):
                assert variable in text, f"{name} does not set {variable}"


class TestPullRequestsDownloadOnce:
    wf = _yaml(WORKFLOW)

    def _rows(self):
        for job in ("windows", "posix"):
            yield from self.wf["jobs"][job]["strategy"]["matrix"]["include"]

    def test_the_mirror_jobs_run_on_pull_requests_only(self):
        for job in ("mirror-scripts", "mirror-installers"):
            assert "github.event_name == 'pull_request'" in self.wf["jobs"][job]["if"]
        for job in ("windows", "posix"):
            steps = [
                s
                for s in self.wf["jobs"][job]["steps"]
                if "release-mirror"
                in json.dumps({k: s.get(k) for k in ("with", "run")})
            ]
            assert len(steps) == 3
            for step in steps:
                assert step["if"].startswith("github.event_name == 'pull_request' &&")

    def test_rows_still_run_when_the_mirror_jobs_are_skipped(self):
        for job in ("windows", "posix"):
            assert {"mirror-scripts", "mirror-installers"} <= set(
                self.wf["jobs"][job]["needs"]
            )
            assert self.wf["jobs"][job]["if"] == (
                "${{ !cancelled() && needs.resolve.result == 'success' }}"
            )

    def test_every_shared_installer_is_mirrored(self):
        by_kind = {
            "win-setup": "win-setup",
            "win-setup-upgrade": "win-setup",
            "agent-ui-exe": "agent-ui-exe",
            "agent-ui-dmg": "agent-ui-dmg",
            "agent-ui-deb": "agent-ui-deb",
            "appimage": "agent-ui-appimage",
            "tui-deb": "tui-deb",
            "tui-deb-upgrade": "tui-deb",
            "tui-rpm": "tui-rpm",
        }
        used = [
            by_kind.get(r["kind"], f"{r['kind']}-{r.get('tui_platform')}")
            for r in self._rows()
            if "download" in r["phases"].split()
        ]
        shared = {i for i in used if used.count(i) > 1}
        matrix = self.wf["jobs"]["mirror-installers"]["strategy"]["matrix"]
        assert set(matrix["installer"]) == shared
        for row in self._rows():
            if by_kind.get(row["kind"]) in shared:
                assert row["mirror_installer"] == by_kind[row["kind"]], row["row"]
            else:
                assert "mirror_installer" not in row, row["row"]

    def test_rows_that_fetch_for_themselves_get_the_script_files(self):
        platform = {"macOS arm64": "darwin-arm64", "macOS x64": "darwin-x64"}
        for row in self._rows():
            installs = row["kind"] in ("install-sh", "install-ps1")
            desktop = row["kind"].startswith(("agent-ui", "appimage")) or (
                row["kind"].startswith("win-setup") and row.get("components") != "tui"
            )
            if installs or desktop or row["kind"] == "tui-rpm":
                default = "linux-x64" if "os_label" in row else "win32-x64"
                want = platform.get(row.get("os_label"), default)
                assert row.get("mirror_scripts") == want, row["row"]
            else:
                assert "mirror_scripts" not in row, row["row"]

    def test_every_artifact_a_row_names_is_uploaded(self):
        uploaded = {
            s["with"]["name"]
            for s in self.wf["jobs"]["mirror-scripts"]["steps"]
            if "upload-artifact" in s.get("uses", "")
        }
        assert uploaded == {f"release-mirror-{p}" for p in PLATFORMS}

    def test_the_update_check_is_off_on_pull_requests_only(self):
        for job in ("windows", "posix"):
            value = self.wf["jobs"][job]["env"]["GAIA_DISABLE_UPDATE"]
            assert value == "${{ github.event_name == 'pull_request' && '1' || '' }}"

    def test_no_row_probes_a_release_asset(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        assert "releases/download" not in text
        assert text.count('[ "${CORE_PUBLISHED}" = false ]') == 3

    def test_main_fills_the_same_cache_pull_requests_restore(self):
        """A cache one pull request saves is invisible to the next; main's is not."""
        use = "./.github/actions/release-mirror"
        cache = _yaml(MIRROR_CACHE)
        for wf, job in (
            (self.wf["jobs"], "mirror-scripts"),
            (cache["jobs"], "installers"),
        ):
            assert any(s.get("uses") == use for s in wf[job]["steps"])
        assert cache[True]["push"]["branches"] == ["main"]
        assert cache[True]["schedule"]
        run = " ".join(s.get("run", "") for s in _yaml(MIRROR_ACTION)["runs"]["steps"])
        for platform in PLATFORMS:
            assert f"scripts:{platform}" in run

    def test_the_eval_restores_the_gaiacpp_main_saved(self):
        def cache_step(steps, kind):
            step = next(s for s in steps if f"cache/{kind}" in s.get("uses", ""))
            return step["with"]

        saved = _yaml(MIRROR_CACHE)["jobs"]["gaiacpp"]["steps"]
        compare = _yaml(EVAL)["jobs"]["gaiacpp-release-compare"]["steps"]
        assert cache_step(saved, "restore") == cache_step(compare, "restore")
        assert (
            cache_step(saved, "save")["path"] == cache_step(compare, "restore")["path"]
        )
        assert cache_step(saved, "save")["enableCrossOsArchive"] is True


def test_thresholds_are_never_measured_on_pull_requests(monkeypatch):
    seen = []

    def fake_gh(*args):
        event = args[args.index("--event") + 1]
        seen.append(event)
        ids = {"push": [30, 10], "workflow_dispatch": [20]}[event]
        return json.dumps([{"databaseId": i} for i in ids])

    monkeypatch.setattr(propose, "_gh", fake_gh)
    assert propose.recent_run_ids(5, None) == [30, 20, 10]
    assert seen == ["push", "workflow_dispatch"]
