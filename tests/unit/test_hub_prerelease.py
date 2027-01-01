# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A release-candidate core installs the flagship built from its own commit.

The hub has no pre-release channel, so its `gaia` agent can be many commits
older than the candidate (v0.25.0-rc2 shipped the hub's 0.2.0, which predates
tool approvals). These tests pin the seam end to end: publish.yml's packager
(util/gaiapy_rc_assets.py) writes the release file, gaia.hub.prerelease reads
it, and the real installer installs from it -- never from the hub.
"""

import hashlib
import importlib.util
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from gaia.hub import installer, prerelease

REPO_ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.25.0-rc3"
RC_CORE = "0.25.0rc3"
RELEASE_BASE = f"https://github.com/amd/gaia/releases/download/{TAG}"
PLATFORM = "linux-x64"
BINARY = b"RC-FROZEN-FLAGSHIP"
SHA = hashlib.sha256(BINARY).hexdigest()


def _load_packager():
    spec = importlib.util.spec_from_file_location(
        "gaiapy_rc_assets", REPO_ROOT / "util" / "gaiapy_rc_assets.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


packager = _load_packager()


@pytest.fixture(autouse=True)
def _no_assets_override(monkeypatch):
    monkeypatch.delenv(prerelease.ASSETS_URL_ENV, raising=False)


def _freeze_artifacts(root: Path, platforms=("win32-x64", "darwin-arm64", PLATFORM)):
    """The layout download-artifact gives publish.yml: one dir per freeze leg."""
    for platform in platforms:
        exe = platform.startswith("win32")
        filename = f"gaia-agent-{platform}{'.exe' if exe else ''}"
        data = BINARY if platform == PLATFORM else f"bin-{platform}".encode()
        leg = root / f"gaia-agent-{platform}"
        leg.mkdir(parents=True)
        (leg / filename).write_bytes(data)
        meta = {
            "component": "sidecar",
            "platform": platform,
            "filename": filename,
            "executable": "gaia-agent.exe" if exe else "gaia-agent",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
        (leg / f"sidecar-{platform}.meta.json").write_text(json.dumps([meta]))
    return root


@pytest.fixture
def release_assets(tmp_path):
    out = tmp_path / "release-assets"
    packager.build_release(
        _freeze_artifacts(tmp_path / "artifacts"), TAG, "abc123", out, "0.3.0"
    )
    return out


def _fetcher_for(assets: Path, seen: list):
    def fetch(url: str, timeout: float = 120) -> bytes:
        seen.append(url)
        assert url.startswith(RELEASE_BASE + "/"), f"fetched outside the RC: {url}"
        return (assets / url.rsplit("/", 1)[1]).read_bytes()

    return fetch


@pytest.mark.parametrize(
    "core, tag",
    [("0.25.0rc3", "v0.25.0-rc3"), ("1.2.10rc12", "v1.2.10-rc12"), ("0.25.0", None)],
)
def test_only_a_release_candidate_core_has_a_tag(core, tag):
    assert prerelease.release_candidate_tag(core) == tag


@pytest.mark.parametrize("core", ["0.25.0", "0.25.0.dev3", "0.25.0a1"])
def test_a_final_core_uses_the_hub(core):
    assert (
        prerelease.flagship_source("gaia", fetcher=pytest.fail, core_version=core)
        is None
    )


def test_other_agents_always_use_the_hub():
    assert (
        prerelease.flagship_source("email", fetcher=pytest.fail, core_version=RC_CORE)
        is None
    )


def test_an_rc_installs_its_own_flagship_not_the_hubs(release_assets, tmp_path):
    seen = []
    stale_hub_manifest = {"id": "gaia", "versions": {"0.2.0": {}}}
    with patch.object(prerelease, "CORE_VERSION", RC_CORE):
        result = installer.install(
            "gaia",
            manifest=stale_hub_manifest,  # what the daemon pre-fetches from the hub
            fetcher=_fetcher_for(release_assets, seen),
            install_root=tmp_path / "agents",
            skip_compatibility_check=True,
            platform_key=PLATFORM,
        )

    assert result.version == f"0.3.0+{TAG}"
    sentinel = installer.read_sentinel("gaia", tmp_path / "agents")
    assert sentinel.artifact_sha256 == SHA
    assert sentinel.artifact_kind == installer.ARTIFACT_KIND_BINARY
    assert (tmp_path / "agents" / "gaia" / "gaia-agent").read_bytes() == BINARY
    assert (tmp_path / "agents" / "gaia" / "gaia-agent.yaml").is_file()
    assert f"{RELEASE_BASE}/gaia-agent-{PLATFORM}" in seen


def test_an_rc_without_its_flagship_fails_instead_of_using_the_hub(tmp_path):
    def missing(url, timeout=120):
        raise OSError("404 Not Found")

    with (
        patch.object(prerelease, "CORE_VERSION", RC_CORE),
        pytest.raises(installer.InstallError, match="not used instead"),
    ):
        installer.install(
            "gaia",
            fetcher=missing,
            install_root=tmp_path,
            skip_compatibility_check=True,
            platform_key=PLATFORM,
        )
    assert installer.read_sentinel("gaia", tmp_path) is None


def test_an_explicit_version_is_still_the_hubs(tmp_path):
    # Asking for a version by number is a request for that hub release.
    with (
        patch.object(prerelease, "CORE_VERSION", RC_CORE),
        patch.object(
            installer.catalog_mod, "fetch_manifest", side_effect=RuntimeError("hub")
        ),
        pytest.raises(RuntimeError, match="hub"),
    ):
        installer.install("gaia", version="0.2.0", install_root=tmp_path)


def test_the_run_can_install_its_own_flagship_before_the_release_exists(
    release_assets, tmp_path, monkeypatch
):
    # build_core.yml's real-engine check on a tag build: the pre-release is
    # published by the run under test, so the core reads the packed assets.
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, release_assets.as_uri() + "/")
    with patch.object(prerelease, "CORE_VERSION", RC_CORE):
        result = installer.install(
            "gaia",
            install_root=tmp_path / "agents",
            skip_compatibility_check=True,
            platform_key=PLATFORM,
        )

    assert result.version == f"0.3.0+{TAG}"
    assert (tmp_path / "agents" / "gaia" / "gaia-agent").read_bytes() == BINARY
    assert (tmp_path / "agents" / "gaia" / "gaia-agent.yaml").is_file()


def test_the_override_still_needs_this_cores_release(tmp_path, monkeypatch):
    other = tmp_path / "rc2-assets"
    packager.build_release(
        _freeze_artifacts(tmp_path / "artifacts"), "v0.25.0-rc2", "abc", other, "0.3.0"
    )
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, other.as_uri())
    with pytest.raises(prerelease.PrereleaseFlagshipError, match="belongs to"):
        prerelease.flagship_source(
            "gaia", fetcher=installer.catalog_mod.fetch_bytes, core_version=RC_CORE
        )


def test_a_missing_override_directory_names_the_override(tmp_path, monkeypatch):
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, (tmp_path / "none").as_uri())
    with pytest.raises(
        prerelease.PrereleaseFlagshipError, match=prerelease.ASSETS_URL_ENV
    ):
        prerelease.flagship_source(
            "gaia", fetcher=installer.catalog_mod.fetch_bytes, core_version=RC_CORE
        )


@pytest.mark.parametrize(
    "url", ["http://evil.example/x", "HTTP://evil.example/x", "ftp://x/y", "evil/x"]
)
def test_an_override_that_is_not_https_or_file_is_refused_before_fetching(
    monkeypatch, url
):
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, url)

    def fetcher(*_a, **_k):
        raise AssertionError("must not fetch")

    with pytest.raises(prerelease.PrereleaseFlagshipError, match="https:// or file://"):
        prerelease.flagship_source("gaia", fetcher=fetcher, core_version=RC_CORE)


def test_a_non_https_override_is_ignored_by_a_final_core(monkeypatch):
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, "http://evil.example/x")
    assert (
        prerelease.flagship_source("gaia", fetcher=None, core_version="0.25.0") is None
    )


@pytest.mark.parametrize(
    "mutate, why",
    [
        (lambda r: r.update(releaseTag="v0.25.0-rc2"), "belongs to"),
        (lambda r: r.update(schemaVersion=2), "schemaVersion"),
        (lambda r: r["platforms"][PLATFORM].update(sha256="PENDING"), "sha256"),
        (lambda r: r.update(platforms={}), "no platform"),
    ],
)
def test_a_malformed_release_file_is_refused(release_assets, mutate, why):
    release = json.loads(
        (release_assets / prerelease.RELEASE_MANIFEST_NAME).read_text()
    )
    mutate(release)
    with pytest.raises(prerelease.PrereleaseFlagshipError, match=why):
        prerelease.flagship_source(
            "gaia",
            fetcher=lambda url, timeout=120: json.dumps(release).encode(),
            core_version=RC_CORE,
        )


class TestManifestRetry:
    """A stalled read of the release file is retried, then fails loudly."""

    def _flaky(self, failures, release_assets, calls):
        def fetch(url, timeout=120):
            calls.append(url)
            if failures:
                raise failures.pop(0)
            return (release_assets / prerelease.RELEASE_MANIFEST_NAME).read_bytes()

        return fetch

    def test_a_read_timeout_is_retried_then_succeeds(self, release_assets):
        calls, sleeps = [], []
        fails = [requests.ReadTimeout("Read timed out. (read timeout=10)")] * 2
        with patch.object(prerelease.time, "sleep", sleeps.append):
            source = prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky(fails, release_assets, calls),
                core_version=RC_CORE,
                backoff_seconds=1.0,
            )
        assert source.tag == TAG
        assert len(calls) == 3
        assert sleeps == [1.0, 2.0]

    def test_gives_up_after_the_last_attempt_with_the_actionable_error(
        self, release_assets
    ):
        calls = []
        fails = [requests.ConnectionError("reset")] * 5
        with (
            patch.object(prerelease.time, "sleep"),
            pytest.raises(
                prerelease.PrereleaseFlagshipError,
                match=r"\(tried 3 times\): reset\. Check your network",
            ),
        ):
            prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky(fails, release_assets, calls),
                core_version=RC_CORE,
            )
        assert len(calls) == 3

    def test_a_404_is_not_retried(self, release_assets):
        calls = []
        resp = requests.Response()
        resp.status_code = 404
        fails = [requests.HTTPError("404 Not Found", response=resp)]
        with (
            patch.object(prerelease.time, "sleep") as sleep,
            pytest.raises(prerelease.PrereleaseFlagshipError, match="404 Not Found"),
        ):
            prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky(fails, release_assets, calls),
                core_version=RC_CORE,
            )
        assert len(calls) == 1
        sleep.assert_not_called()

    def test_a_503_is_retried(self, release_assets):
        calls = []
        resp = requests.Response()
        resp.status_code = 503
        fails = [requests.HTTPError("503", response=resp)]
        with patch.object(prerelease.time, "sleep"):
            prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky(fails, release_assets, calls),
                core_version=RC_CORE,
            )
        assert len(calls) == 2

    def test_each_retry_logs_one_line(self, release_assets, caplog):
        calls = []
        fails = [requests.ReadTimeout("Read timed out.")] * 2
        with (
            patch.object(prerelease.time, "sleep"),
            caplog.at_level("WARNING", logger=prerelease.__name__),
        ):
            prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky(fails, release_assets, calls),
                core_version=RC_CORE,
                backoff_seconds=1.0,
            )
        lines = [
            r.getMessage() for r in caplog.records if r.name == prerelease.__name__
        ]
        assert len(lines) == 2
        assert "attempt 1 of 3" in lines[0] and "retrying in 1 s" in lines[0]
        assert "attempt 2 of 3" in lines[1] and "retrying in 2 s" in lines[1]
        assert prerelease.RELEASE_MANIFEST_NAME in lines[0]

    def _failure(self, release_assets, fail):
        with (
            patch.object(prerelease.time, "sleep"),
            pytest.raises(prerelease.PrereleaseFlagshipError) as caught,
        ):
            prerelease.flagship_source(
                "gaia",
                fetcher=self._flaky([fail] * 5, release_assets, []),
                core_version=RC_CORE,
            )
        return caught.value

    def test_a_missing_release_file_is_not_transient(self, release_assets):
        resp = requests.Response()
        resp.status_code = 404
        exc = self._failure(
            release_assets, requests.HTTPError("404 Not Found", response=resp)
        )
        # Its remedy text names the network, so only the cause can tell.
        assert "Check your network" in str(exc)
        assert not prerelease.is_transient_failure(exc)

    @pytest.mark.parametrize(
        "fail",
        [
            requests.ReadTimeout("Read timed out."),
            requests.ConnectionError("reset"),
        ],
    )
    def test_a_timeout_or_dropped_connection_is_transient(self, release_assets, fail):
        assert prerelease.is_transient_failure(self._failure(release_assets, fail))

    def test_an_unrelated_failure_is_not_transient(self):
        assert not prerelease.is_transient_failure(ValueError("sha256 mismatch"))

    def test_install_reads_the_release_file_with_the_longer_timeout(self):
        seen = {}

        def fake_source(agent_id, *, fetcher):
            seen["timeout"] = fetcher.keywords["timeout"]
            return None

        with (
            patch.object(prerelease, "flagship_source", side_effect=fake_source),
            patch.object(installer.catalog_mod, "fetch_manifest", return_value={}),
        ):
            installer._install_source(
                "gaia", None, None, "https://hub", installer.catalog_mod.fetch_bytes
            )
        assert seen["timeout"] == prerelease.MANIFEST_READ_TIMEOUT_SECONDS


class TestInit:
    def _source(self, release_assets):
        return prerelease.flagship_source(
            "gaia", fetcher=_fetcher_for(release_assets, []), core_version=RC_CORE
        )

    def _run(self, source, sentinel, profile="gaia"):
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile=profile, yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=source),
            patch.object(installer, "read_sentinel", return_value=sentinel),
            patch("gaia.hub.compatibility.current_platform_key", return_value=PLATFORM),
            patch.object(installer, "install") as install,
            patch("gaia.hub.catalog.load_index") as load_index,
        ):
            cmd._ensure_hub_agent_package()
        load_index.assert_not_called()  # the hub catalog is not consulted
        return install

    def test_replaces_an_agent_installed_from_the_hub(self, release_assets):
        stale = SimpleNamespace(version="0.2.0", artifact_sha256="0" * 64)
        install = self._run(self._source(release_assets), stale)
        install.assert_called_once_with("gaia", trusted=True)

    def test_npu_profile_installs_the_candidates_flagship(self, release_assets):
        """The NPU profile installs the same flagship as the default one (#2972)."""
        install = self._run(self._source(release_assets), None, profile="npu")
        install.assert_called_once_with("gaia", trusted=True)

    def test_keeps_the_candidates_own_build(self, release_assets):
        current = SimpleNamespace(version=f"0.3.0+{TAG}", artifact_sha256=SHA)
        self._run(self._source(release_assets), current).assert_not_called()

    def test_a_broken_pre_release_fails_init(self):
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(
                prerelease,
                "flagship_source",
                side_effect=prerelease.PrereleaseFlagshipError("no release file"),
            ),
            pytest.raises(prerelease.PrereleaseFlagshipError),
        ):
            cmd._ensure_hub_agent_package()


class TestFinalReleaseReplacesACandidatesBuild:
    """A final release's flagship carries the same version as its candidates'.

    v0.25.1 kept the rc11 build of agent 0.3.1, because init only asked whether
    *a* flagship was installed. Only the bytes tell the two apart.
    """

    def _run(self, sentinel, published=None, published_error=None):
        from gaia.hub import catalog
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile="gaia", yes=True)
        lookup = (
            {"side_effect": published_error}
            if published_error
            else {"return_value": published}
        )
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "read_sentinel", return_value=sentinel),
            patch.object(installer, "published_artifact_sha256", **lookup),
            patch.object(installer, "install") as install,
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(InitCommand, "_restart_replaced_agent") as restart,
            patch.object(InitCommand, "_print_warning") as warn,
        ):
            cmd._ensure_hub_agent_package()
        return install, restart, warn

    def test_a_candidates_build_is_replaced_and_restarted(self):
        rc_build = SimpleNamespace(version=f"0.3.1+{TAG}", artifact_sha256="0" * 64)
        install, restart, _ = self._run(rc_build, published=SHA)
        install.assert_called_once_with("gaia", trusted=True)
        restart.assert_called_once()

    def test_the_published_build_is_kept(self):
        current = SimpleNamespace(version="0.3.1", artifact_sha256=SHA)
        install, restart, _ = self._run(current, published=SHA)
        install.assert_not_called()
        restart.assert_not_called()

    def test_a_hash_differing_only_in_letter_case_is_the_same_build(self):
        current = SimpleNamespace(version="0.3.1", artifact_sha256=SHA.upper())
        install, _, _ = self._run(current, published=SHA.lower())
        install.assert_not_called()

    def test_an_unreachable_hub_keeps_the_agent_and_says_so(self):
        from gaia.hub import catalog

        rc_build = SimpleNamespace(version=f"0.3.1+{TAG}", artifact_sha256="0" * 64)
        install, _, warn = self._run(
            rc_build, published_error=catalog.CatalogError("hub down")
        )
        install.assert_not_called()
        [message] = [c.args[0] for c in warn.call_args_list]
        assert "hub down" in message and "keeping it" in message

    def test_an_install_with_no_recorded_hash_is_left_alone(self):
        install, _, _ = self._run(SimpleNamespace(version="0.3.1", artifact_sha256=""))
        install.assert_not_called()


def test_the_published_hash_is_what_an_install_would_fetch():
    manifest = {"id": "gaia", "versions": {"0.3.1": {}}}
    artifact = {"sha256": SHA, "path": "x"}
    with patch.object(
        installer, "_resolve_version", return_value=("0.3.1", artifact)
    ) as resolve:
        assert (
            installer.published_artifact_sha256(
                "gaia", manifest=manifest, platform_key=PLATFORM
            )
            == SHA
        )
    resolve.assert_called_once_with(manifest, None, platform_key=PLATFORM)


# -- Where setup says the flagship comes from (#8350) -------------------------


def test_a_final_build_says_the_flagship_comes_from_the_hub(monkeypatch):
    monkeypatch.delenv(prerelease.ASSETS_URL_ENV, raising=False)
    assert prerelease.flagship_origin("0.26.0") == "hub.amd-gaia.ai"
    # The override is only read for a release candidate.
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, "file:///C:/elsewhere")
    assert prerelease.flagship_origin("0.26.0") == "hub.amd-gaia.ai"


def test_a_release_candidate_names_its_own_pre_release(monkeypatch):
    monkeypatch.delenv(prerelease.ASSETS_URL_ENV, raising=False)
    assert (
        prerelease.flagship_origin("0.26.0rc32")
        == "github.com/amd/gaia/releases/tag/v0.26.0-rc32"
    )


def test_a_release_candidate_names_the_override_when_one_is_set(monkeypatch):
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, "file:///C:/gaia-test/flagship/")
    assert prerelease.flagship_origin("0.26.0rc32") == "file:///C:/gaia-test/flagship"
    monkeypatch.setenv(prerelease.ASSETS_URL_ENV, "https://mirror.example/rc32")
    assert prerelease.flagship_origin("0.26.0rc32") == "mirror.example/rc32"


class TestInitCommandRepairsHubBinary:
    """`gaia init --agent-only` verifies and repairs Hub binary installs (#12061)."""

    def _make_0600_install(self, tmp_path, monkeypatch):
        data = b"hub-launcher"
        digest = hashlib.sha256(data).hexdigest()
        home = tmp_path / ".gaia"
        agent_dir = home / "agents" / "gaia"
        agent_dir.mkdir(parents=True)
        binary = agent_dir / "gaia-agent"
        binary.write_bytes(data)
        binary.chmod(0o600)
        sentinel = {
            "id": "gaia",
            "version": "0.3.1",
            "language": "python",
            "installed_at": "2026-07-15T00:00:00+00:00",
            "artifact_sha256": digest,
            "artifact_kind": "binary",
            "executable": "gaia-agent",
        }
        (agent_dir / ".installed").write_text(json.dumps(sentinel), encoding="utf-8")
        monkeypatch.setenv("GAIA_HOME", str(home))
        return binary, digest, installer.read_sentinel("gaia")

    @pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits")
    def test_published_branch_repairs_0600_binary(self, tmp_path, monkeypatch):
        from gaia.installer.init_command import InitCommand

        binary, digest, sentinel = self._make_0600_install(tmp_path, monkeypatch)
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "read_sentinel", return_value=sentinel),
            patch.object(installer, "published_artifact_sha256", return_value=digest),
            patch.object(installer, "install") as install,
        ):
            cmd._ensure_hub_agent_package()
        install.assert_not_called()
        exec_bits = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        assert binary.stat().st_mode & exec_bits == exec_bits

    @pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits")
    def test_rc_branch_repairs_0600_binary(self, tmp_path, monkeypatch):
        from gaia.installer.init_command import InitCommand

        binary, digest, sentinel = self._make_0600_install(tmp_path, monkeypatch)
        source = SimpleNamespace(tag=TAG, sha256_for=lambda _plat: digest)
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=source),
            patch.object(installer, "read_sentinel", return_value=sentinel),
            patch("gaia.hub.compatibility.current_platform_key", return_value=PLATFORM),
            patch.object(installer, "install") as install,
        ):
            cmd._ensure_hub_agent_package()
        install.assert_not_called()
        exec_bits = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        assert binary.stat().st_mode & exec_bits == exec_bits

    def test_published_branch_reinstalls_on_integrity_error(self):
        from gaia.daemon.sidecars import fetch as sidecar_fetch
        from gaia.daemon.sidecars.errors import IntegrityError
        from gaia.hub import catalog
        from gaia.installer.init_command import InitCommand

        current = SimpleNamespace(
            version="0.3.1",
            artifact_sha256=SHA,
            artifact_kind=installer.ARTIFACT_KIND_BINARY,
        )
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "read_sentinel", return_value=current),
            patch.object(installer, "published_artifact_sha256", return_value=SHA),
            patch.object(
                sidecar_fetch,
                "hub_installed_binary",
                side_effect=IntegrityError("corrupt"),
            ),
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install") as install,
            patch.object(InitCommand, "_restart_replaced_agent"),
        ):
            cmd._ensure_hub_agent_package()
        install.assert_called_once_with("gaia", trusted=True)

    def test_rc_branch_reinstalls_on_integrity_error(self):
        from gaia.daemon.sidecars import fetch as sidecar_fetch
        from gaia.daemon.sidecars.errors import IntegrityError
        from gaia.installer.init_command import InitCommand

        current = SimpleNamespace(
            version=f"0.3.1+{TAG}",
            artifact_sha256=SHA,
            artifact_kind=installer.ARTIFACT_KIND_BINARY,
        )
        source = SimpleNamespace(tag=TAG, sha256_for=lambda _plat: SHA)
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=source),
            patch.object(installer, "read_sentinel", return_value=current),
            patch("gaia.hub.compatibility.current_platform_key", return_value=PLATFORM),
            patch.object(
                sidecar_fetch,
                "hub_installed_binary",
                side_effect=IntegrityError("corrupt"),
            ),
            patch.object(installer, "install") as install,
        ):
            cmd._ensure_hub_agent_package()
        install.assert_called_once_with("gaia", trusted=True)

    def test_published_branch_reinstalls_when_binary_missing(
        self, tmp_path, monkeypatch
    ):
        from gaia.hub import catalog
        from gaia.installer.init_command import InitCommand

        home = tmp_path / ".gaia"
        agent_dir = home / "agents" / "gaia"
        agent_dir.mkdir(parents=True)
        sentinel_data = {
            "id": "gaia",
            "version": "0.3.1",
            "language": "python",
            "installed_at": "2026-07-15T00:00:00+00:00",
            "artifact_sha256": SHA,
            "artifact_kind": "binary",
            "executable": "gaia-agent",
        }
        (agent_dir / ".installed").write_text(
            json.dumps(sentinel_data), encoding="utf-8"
        )
        monkeypatch.setenv("GAIA_HOME", str(home))
        current = installer.read_sentinel("gaia")
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "read_sentinel", return_value=current),
            patch.object(installer, "published_artifact_sha256", return_value=SHA),
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install") as install,
            patch.object(InitCommand, "_restart_replaced_agent"),
        ):
            cmd._ensure_hub_agent_package()
        install.assert_called_once_with("gaia", trusted=True)

    @pytest.mark.parametrize("missing", [True, False], ids=["gone", "damaged"])
    @pytest.mark.parametrize("offline", [True, False], ids=["offline", "recovered"])
    def test_never_reports_a_broken_launcher_as_kept(
        self, tmp_path, monkeypatch, missing, offline
    ):
        from gaia.hub import catalog
        from gaia.installer.init_command import AGENT_KEPT_EXIT, InitCommand

        binary, _, _ = self._make_0600_install(tmp_path, monkeypatch)
        if missing:
            binary.unlink()
        else:
            binary.write_bytes(b"damaged")

        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(
                installer,
                "published_artifact_sha256",
                side_effect=requests.ConnectionError("version unavailable"),
            ),
            patch.object(
                catalog,
                "load_index",
                side_effect=requests.ConnectionError("offline") if offline else None,
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install") as install,
            patch.object(cmd, "_print_warning") as warn,
            patch.object(cmd, "_restart_replaced_agent"),
            patch.object(cmd, "_ensure_profile_agent"),
        ):
            assert cmd.refresh_agent() == (AGENT_KEPT_EXIT if offline else 0)

        if offline:
            install.assert_not_called()
        else:
            install.assert_called_once_with("gaia", trusted=True)
        assert bool(cmd._agent_problem) == offline
        assert not cmd._agent_kept
        assert all("keeping it" not in c.args[0] for c in warn.call_args_list)

    @pytest.mark.parametrize("candidate", [False, True], ids=["published", "candidate"])
    @pytest.mark.parametrize("missing", [True, False], ids=["gone", "damaged"])
    def test_broken_launcher_needs_retry_when_no_build_can_replace_it(
        self, tmp_path, monkeypatch, capsys, candidate, missing
    ):
        from gaia.hub import catalog
        from gaia.installer.init_command import AGENT_KEPT_EXIT, InitCommand

        binary, _, _ = self._make_0600_install(tmp_path, monkeypatch)
        if missing:
            binary.unlink()
        else:
            binary.write_bytes(b"damaged")
        source = SimpleNamespace(tag=TAG, sha256_for=lambda _plat: None)
        unavailable = installer.UnsupportedPlatformError("no build for arm64")
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(cmd, "_ensure_profile_agent"),
            patch.object(
                prerelease,
                "flagship_source",
                return_value=source if candidate else None,
            ),
            patch.object(
                installer, "published_artifact_sha256", side_effect=unavailable
            ),
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install", side_effect=unavailable) as install,
            patch.object(cmd, "_print_warning") as warn,
        ):
            assert cmd.refresh_agent() == AGENT_KEPT_EXIT
        install.assert_called_once_with("gaia", trusted=True)
        assert not cmd._agent_kept
        assert all("results from it" not in c.args[0] for c in warn.call_args_list)
        last = capsys.readouterr().err.strip().splitlines()[-1]
        assert "missing or damaged" in last
        assert "no build for arm64" in last

    @pytest.mark.parametrize("state", ["present", "gone", "damaged"])
    def test_offline_candidate_only_keeps_a_working_launcher(
        self, tmp_path, monkeypatch, state
    ):
        from gaia.installer.init_command import AGENT_KEPT_EXIT, InitCommand

        binary, _, _ = self._make_0600_install(tmp_path, monkeypatch)
        if state == "gone":
            binary.unlink()
        elif state == "damaged":
            binary.write_bytes(b"bad launcher")
        ready = state == "present"
        error = prerelease.PrereleaseFlagshipError("release unavailable")
        error.__cause__ = requests.ConnectionError("offline")
        cmd = InitCommand(profile="gaia", yes=True)

        with (
            patch.object(cmd, "_ensure_profile_agent"),
            patch.object(prerelease, "flagship_source", side_effect=error),
            patch.object(installer, "install") as install,
            patch.object(cmd, "_print_warning") as warn,
        ):
            assert cmd.refresh_agent() == AGENT_KEPT_EXIT
        install.assert_not_called()
        assert cmd._agent_kept == ready
        kept = any("keeping the installed" in c.args[0] for c in warn.call_args_list)
        assert kept == ready
        if ready and os.name != "nt":
            assert binary.stat().st_mode & stat.S_IXUSR

    def test_known_upgrade_does_not_repair_the_outgoing_launcher(
        self, tmp_path, monkeypatch
    ):
        from gaia.hub import catalog
        from gaia.installer.init_command import InitCommand

        self._make_0600_install(tmp_path, monkeypatch)
        cmd = InitCommand(profile="gaia", yes=True)
        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "published_artifact_sha256", return_value=SHA),
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install") as install,
            patch.object(cmd, "_verify_hub_agent_binary") as verify,
            patch.object(cmd, "_restart_replaced_agent"),
        ):
            cmd._ensure_hub_agent_package()
        verify.assert_not_called()
        install.assert_called_once_with("gaia", trusted=True)

    def test_published_branch_clears_stale_problem_after_repair_reinstall(self):
        from gaia.daemon.sidecars import fetch as sidecar_fetch
        from gaia.daemon.sidecars.errors import IntegrityError
        from gaia.hub import catalog
        from gaia.installer.init_command import InitCommand

        current = SimpleNamespace(
            version="0.3.1",
            artifact_sha256=SHA,
            artifact_kind=installer.ARTIFACT_KIND_BINARY,
        )
        cmd = InitCommand(profile="gaia", yes=True)

        cmd._agent_problem = "Could not check hub"
        cmd._agent_kept = True

        with (
            patch.object(prerelease, "flagship_source", return_value=None),
            patch.object(installer, "read_sentinel", return_value=current),
            patch.object(
                sidecar_fetch,
                "hub_installed_binary",
                side_effect=IntegrityError("corrupt"),
            ),
            patch.object(
                catalog,
                "load_index",
                return_value=SimpleNamespace(agents=[{"id": "gaia"}]),
            ),
            patch.object(installer, "install") as install,
            patch.object(InitCommand, "_restart_replaced_agent"),
        ):
            cmd._ensure_hub_agent_package()
        install.assert_called_once_with("gaia", trusted=True)
        assert cmd._agent_problem is None
        assert cmd._agent_kept is False
