# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for GAIA's private (embeddable) Lemonade Server."""

import hashlib
import io
import json
import os
import platform
import stat
import sys
import tarfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.llm import lemonade_client, lemonade_embedded
from gaia.llm.lemonade_client import REQUEST_BUDGET_ENV
from gaia.llm.lemonade_embedded import (
    _ASSET_TEMPLATES,
    EMBEDDABLE_SHA256,
    OWN,
    EmbeddedLemonade,
    EmbeddedLemonadeError,
    UnsupportedPlatformError,
    _extract,
    _flatten_single_root,
    asset_name,
    asset_url,
    gaia_home,
)
from gaia.version import LEMONADE_VERSION


@pytest.fixture(autouse=True)
def _own_spawn_registry(monkeypatch):
    """Fake servers started here must not stay registered for later tests."""
    monkeypatch.setattr(lemonade_embedded, "_SPAWNED", {})


@pytest.fixture
def manager(tmp_path):
    """An EmbeddedLemonade rooted in an empty temp directory."""
    return EmbeddedLemonade(home=tmp_path)


def _fake_platform(monkeypatch, system, machine):
    """Pin platform.system()/machine() for one test."""
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)


class TestAssetResolution:
    """Platform -> release asset mapping."""

    @pytest.mark.parametrize(
        "system,machine,expected_suffix",
        [
            ("Windows", "AMD64", "windows-x64.zip"),
            ("Windows", "x86_64", "windows-x64.zip"),
            ("Linux", "x86_64", "ubuntu-x64.tar.gz"),
            ("Linux", "aarch64", "ubuntu-arm64.tar.gz"),
            ("Darwin", "arm64", "macos-arm64.tar.gz"),
        ],
    )
    def test_resolves_each_supported_platform(
        self, monkeypatch, system, machine, expected_suffix
    ):
        _fake_platform(monkeypatch, system, machine)
        assert asset_name("11.8.0") == f"lemonade-embeddable-11.8.0-{expected_suffix}"

    def test_url_points_at_the_versioned_release_tag(self, monkeypatch):
        _fake_platform(monkeypatch, "Windows", "AMD64")
        url = asset_url("11.8.0")
        assert url.endswith("/v11.8.0/lemonade-embeddable-11.8.0-windows-x64.zip")
        assert url.startswith("https://github.com/lemonade-sdk/lemonade/releases/")

    def test_unmapped_architecture_names_the_remedy(self, monkeypatch):
        _fake_platform(monkeypatch, "Linux", "riscv64")
        with pytest.raises(UnsupportedPlatformError) as exc:
            asset_name()
        assert "riscv64" in str(exc.value)
        assert "LEMONADE_BASE_URL" in str(exc.value)

    def test_unpublished_os_arch_pair_names_the_remedy(self, monkeypatch):
        # macOS x86_64: the architecture is known, but no asset is published.
        _fake_platform(monkeypatch, "Darwin", "x86_64")
        with pytest.raises(UnsupportedPlatformError) as exc:
            asset_name()
        assert "LEMONADE_BASE_URL" in str(exc.value)


class TestChecksumPinning:
    """A version bump must not silently drop checksum verification."""

    def test_every_platform_has_a_pinned_digest_for_the_current_version(self):
        missing = [
            template.format(version=LEMONADE_VERSION)
            for template in _ASSET_TEMPLATES.values()
            if template.format(version=LEMONADE_VERSION) not in EMBEDDABLE_SHA256
        ]
        assert not missing, (
            f"LEMONADE_VERSION is {LEMONADE_VERSION} but these assets have no "
            f"pinned SHA-256 in EMBEDDABLE_SHA256: {missing}. Add them from the "
            f"release page before bumping."
        )

    def test_pins_are_well_formed_sha256(self):
        for name, digest in EMBEDDABLE_SHA256.items():
            assert len(digest) == 64, f"{name}: not a sha256 hex digest"
            assert not digest.startswith("sha256:"), f"{name}: strip the prefix"
            int(digest, 16)  # raises if non-hex

    def test_install_refuses_a_version_with_no_pin(self, manager, monkeypatch):
        _fake_platform(monkeypatch, "Windows", "AMD64")
        manager.version = "99.0.0"
        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.install()
        assert "No pinned SHA-256" in str(exc.value)

    def test_verify_rejects_a_mismatched_download(self, manager, tmp_path):
        archive = tmp_path / "asset.zip"
        archive.write_bytes(b"not the real asset")
        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager._verify(archive, "0" * 64)
        assert "Checksum mismatch" in str(exc.value)

    def test_verify_accepts_a_matching_download(self, manager, tmp_path):
        payload = b"the real asset"
        archive = tmp_path / "asset.zip"
        archive.write_bytes(payload)
        manager._verify(archive, hashlib.sha256(payload).hexdigest())


def _embeddable_zip(path):
    """Write a Windows-layout archive with its usual single wrapper directory."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("lemonade-embeddable/lemond.exe", b"daemon")
        archive.writestr("lemonade-embeddable/resources/kokoro.txt", b"resource")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestBundledArchive:
    """The desktop app's copy replaces the download, never the verification."""

    @pytest.fixture
    def bundle(self, monkeypatch, tmp_path):
        """The app's archive directory, wired up the way main.cjs does it."""
        _fake_platform(monkeypatch, "Windows", "AMD64")
        directory = tmp_path / "resources" / "vendor" / "lemonade"
        directory.mkdir(parents=True)
        monkeypatch.setenv(lemonade_embedded.BUNDLED_ARCHIVE_DIR_ENV, str(directory))
        return directory

    @staticmethod
    def _pin(monkeypatch, digest):
        monkeypatch.setitem(EMBEDDABLE_SHA256, asset_name(LEMONADE_VERSION), digest)

    @staticmethod
    def _forbid_network(monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("a bundled install must not touch the network")

        monkeypatch.setattr(lemonade_embedded, "urlopen", refuse)

    def test_installs_from_the_bundle_with_no_network(
        self, manager, bundle, monkeypatch
    ):
        self._pin(monkeypatch, _embeddable_zip(bundle / asset_name(LEMONADE_VERSION)))
        self._forbid_network(monkeypatch)

        dist = manager.install()

        assert (dist / "lemond.exe").read_bytes() == b"daemon"
        assert (dist / "resources" / "kokoro.txt").read_bytes() == b"resource"
        assert manager.is_installed()
        assert (bundle / asset_name(LEMONADE_VERSION)).is_file()

    def test_a_wrong_hash_raises_rather_than_downloading(
        self, manager, bundle, monkeypatch
    ):
        _embeddable_zip(bundle / asset_name(LEMONADE_VERSION))
        self._pin(monkeypatch, "0" * 64)
        self._forbid_network(monkeypatch)

        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.install()

        assert "Checksum mismatch" in str(exc.value)
        assert "Reinstall the GAIA desktop app" in str(exc.value)
        assert not manager.is_installed()

    def test_an_unreadable_bundle_raises_rather_than_downloading(
        self, manager, bundle, monkeypatch
    ):
        self._pin(monkeypatch, _embeddable_zip(bundle / asset_name(LEMONADE_VERSION)))
        self._forbid_network(monkeypatch)

        def denied(*args, **kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr(lemonade_embedded.shutil, "copyfile", denied)
        with pytest.raises(EmbeddedLemonadeError, match="Reinstall the GAIA desktop"):
            manager.install()

    def test_another_versions_bundle_is_ignored_and_it_downloads(
        self, manager, bundle, monkeypatch, tmp_path
    ):
        # A pip upgrade moved past the app: the app's archive is the old version,
        # and deliberately corrupt here to prove it is never opened.
        (bundle / asset_name("2020.1.1")).write_bytes(b"the app's older copy")
        published = tmp_path / "published.zip"
        self._pin(monkeypatch, _embeddable_zip(published))
        urls = []

        def download(url, dest):
            urls.append(url)
            dest.write_bytes(published.read_bytes())

        monkeypatch.setattr(manager, "_download", download)

        dist = manager.install()

        assert urls == [asset_url(LEMONADE_VERSION)]
        assert (dist / "lemond.exe").read_bytes() == b"daemon"

    def test_with_no_bundle_configured_it_downloads(
        self, manager, monkeypatch, tmp_path
    ):
        _fake_platform(monkeypatch, "Windows", "AMD64")
        monkeypatch.delenv(lemonade_embedded.BUNDLED_ARCHIVE_DIR_ENV, raising=False)
        published = tmp_path / "published.zip"
        self._pin(monkeypatch, _embeddable_zip(published))
        monkeypatch.setattr(
            manager,
            "_download",
            lambda url, dest: dest.write_bytes(published.read_bytes()),
        )

        assert (manager.install() / "lemond.exe").read_bytes() == b"daemon"


class TestArchiveSafety:
    """Downloaded archives must not be able to write outside the target."""

    @pytest.mark.parametrize(
        "evil", ["../escape.txt", "a/../../escape.txt", "/tmp/escape.txt"]
    )
    def test_rejects_members_escaping_the_destination(self, tmp_path, evil):
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            tf.addfile(tarfile.TarInfo(evil), io.BytesIO(b""))

        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(archive, tmp_path / "dest")
        assert "escapes" in str(exc.value)
        assert not (tmp_path / "escape.txt").exists()

    @pytest.mark.skipif(
        platform.system() == "Windows",
        reason="creating a symlink needs a privilege CI does not hold; Windows "
        "installs from the .zip asset, never the tarball",
    )
    def test_a_symlink_cannot_redirect_a_later_member_out_of_the_tree(self, tmp_path):
        # Every member name here resolves inside dest while dest is empty. Once
        # 'hop' existed as a symlink, 'hop/../..' would resolve through it and
        # land a directory above dest; any '..' segment is refused outright.
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            holder = tarfile.TarInfo("d")
            holder.type = tarfile.DIRTYPE
            tf.addfile(holder)

            hop = tarfile.TarInfo("d/hop")
            hop.type = tarfile.SYMTYPE
            hop.linkname = "."
            tf.addfile(hop)

            payload = b"owned"
            through = tarfile.TarInfo("d/hop/../../pwned.txt")
            through.size = len(payload)
            tf.addfile(through, io.BytesIO(payload))

        dest = tmp_path / "dest"
        with pytest.raises(EmbeddedLemonadeError, match="escapes"):
            _extract(archive, dest)
        assert not (tmp_path / "pwned.txt").exists()
        assert not (dest / "pwned.txt").exists()

    def test_rejects_a_hard_link_pointing_out_of_the_tree(self, tmp_path):
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            link = tarfile.TarInfo("stolen")
            link.type = tarfile.LNKTYPE
            link.linkname = "../../etc/passwd"
            tf.addfile(link)

        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(archive, tmp_path / "dest")
        assert "outside" in str(exc.value)

    def test_drops_setuid_and_setgid_bits(self, tmp_path):
        if platform.system() == "Windows":
            pytest.skip("POSIX permission bits are not modelled on Windows")

        archive = tmp_path / "suid.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            member = tarfile.TarInfo("rooted")
            member.mode = 0o4755
            member.size = 0
            tf.addfile(member, io.BytesIO(b""))

        dest = tmp_path / "dest"
        _extract(archive, dest)
        assert not (dest / "rooted").stat().st_mode & (stat.S_ISUID | stat.S_ISGID)

    def test_rejects_a_symlink_pointing_out_of_the_tree(self, tmp_path):
        # Member names alone look innocent here; the link target is the escape.
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            link = tarfile.TarInfo("escape")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../outside"
            tf.addfile(link)

        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(archive, tmp_path / "dest")
        assert "outside" in str(exc.value)

    def test_rejects_device_and_special_files(self, tmp_path):
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            node = tarfile.TarInfo("dev/null")
            node.type = tarfile.CHRTYPE
            tf.addfile(node)

        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(archive, tmp_path / "dest")
        assert "device or special file" in str(exc.value)

    def test_accepts_ordinary_members(self, tmp_path):
        archive = tmp_path / "ok.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            for name in ("lemond.exe", "resources/defaults.json"):
                tf.addfile(tarfile.TarInfo(name), io.BytesIO(b""))

        dest = tmp_path / "dest"
        _extract(archive, dest)
        assert (dest / "resources" / "defaults.json").is_file()

    def test_a_zip_symlink_is_refused_rather_than_created(self, tmp_path):
        """Only tar may carry links.

        The published Windows asset is a .zip with no symlink entries, and
        ``os.symlink`` needs Developer Mode or admin there -- so recreating one
        would turn a working install into a hard failure on a default box.
        """
        archive = tmp_path / "linky.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            info = zipfile.ZipInfo("libfoo.so")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "libfoo.so.1")

        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(archive, tmp_path / "dest")
        assert "link" in str(exc.value).lower()

    def test_a_tar_symlink_inside_the_tree_is_still_recreated(self, tmp_path):
        if platform.system() == "Windows":
            pytest.skip("symlink creation needs Developer Mode or admin")

        archive = tmp_path / "links.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            tf.addfile(tarfile.TarInfo("libfoo.so.1"), io.BytesIO(b""))
            link = tarfile.TarInfo("libfoo.so")
            link.type = tarfile.SYMTYPE
            link.linkname = "libfoo.so.1"
            tf.addfile(link)

        dest = tmp_path / "dest"
        _extract(archive, dest)
        assert (dest / "libfoo.so").is_symlink()

    def test_unknown_archive_suffix_is_rejected(self, tmp_path):
        bogus = tmp_path / "asset.7z"
        bogus.write_bytes(b"x")
        with pytest.raises(EmbeddedLemonadeError) as exc:
            _extract(bogus, tmp_path / "dest")
        assert ".zip or .tar.gz" in str(exc.value)

    def test_zip_and_tar_both_unpack(self, tmp_path):
        payload = tmp_path / "payload.txt"
        payload.write_text("hello", encoding="utf-8")

        zip_path = tmp_path / "a.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(payload, "payload.txt")
        _extract(zip_path, tmp_path / "outz")
        assert (tmp_path / "outz" / "payload.txt").read_text() == "hello"

        tar_path = tmp_path / "a.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(payload, "payload.txt")
        _extract(tar_path, tmp_path / "outt")
        assert (tmp_path / "outt" / "payload.txt").read_text() == "hello"


class TestPayloadLayout:
    """The published archives wrap everything in one directory."""

    def test_single_wrapper_directory_is_stripped(self, tmp_path):
        inner = tmp_path / "lemonade-embeddable-11.8.0-windows-x64"
        inner.mkdir()
        (inner / "lemond.exe").write_bytes(b"")
        assert _flatten_single_root(tmp_path) == inner

    def test_flat_archive_is_left_alone(self, tmp_path):
        (tmp_path / "lemond.exe").write_bytes(b"")
        (tmp_path / "LICENSE").write_bytes(b"")
        assert _flatten_single_root(tmp_path) == tmp_path


class TestPaths:
    """Layout under GAIA_HOME."""

    def test_cache_and_config_are_shared_across_versions(self, tmp_path):
        old = EmbeddedLemonade(version="11.7.0", home=tmp_path)
        new = EmbeddedLemonade(version="11.8.0", home=tmp_path)
        # Backends cost 141 MB to 4.3 GB; a version bump must not re-download them.
        assert old.cache_dir == new.cache_dir
        assert old.config_dir == new.config_dir
        assert old.dist_dir != new.dist_dir

    def test_gaia_home_honours_the_env_override(self, monkeypatch, tmp_path):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        assert gaia_home() == tmp_path.resolve()

    def test_gaia_home_follows_the_shared_default(self, monkeypatch, tmp_path):
        """The fallback is gaia.home's, so relocating it moves this lookup (#8914)."""
        from gaia import home

        relocated = tmp_path / "relocated"
        monkeypatch.delenv("GAIA_HOME", raising=False)
        monkeypatch.setattr(home, "default_gaia_home", lambda: relocated)
        assert gaia_home() == relocated

    def test_daemon_filename_is_platform_correct(self, monkeypatch, tmp_path):
        _fake_platform(monkeypatch, "Windows", "AMD64")
        assert EmbeddedLemonade(home=tmp_path).daemon_path.name == "lemond.exe"
        _fake_platform(monkeypatch, "Linux", "x86_64")
        assert EmbeddedLemonade(home=tmp_path).daemon_path.name == "lemond"

    def test_base_url_carries_the_api_v1_prefix(self):
        # LemonadeClient builds on a base_url that already includes /api/v1.
        assert EmbeddedLemonade.base_url_for(1234) == "http://localhost:1234/api/v1"


class TestConfig:
    """The config lemond is handed."""

    def test_written_config_keeps_the_instance_private(self, manager):
        config = json.loads(manager.write_config().read_text(encoding="utf-8"))
        assert config["broadcast"] is False
        assert config["config_version"] == 2

    def test_does_not_set_no_fetch_executables(self, manager):
        # Setting it true collapses the advertised catalogue from 204 models to
        # the 4 runnable by built-in backends, breaking `gaia download`.
        config = json.loads(manager.write_config().read_text(encoding="utf-8"))
        assert "no_fetch_executables" not in config

    def test_keys_lemonade_saved_survive_a_rewrite(self, manager):
        # POST /api/v1/install persists cloud providers into this file; losing
        # them on restart makes fireworks.* models 404 (#4422).
        providers = [{"name": "fireworks", "base_url": "https://example.test/v1"}]
        manager.config_dir.mkdir(parents=True, exist_ok=True)
        path = manager.config_dir / "config.json"
        path.write_text(json.dumps({"cloud_providers": providers}), encoding="utf-8")

        config = json.loads(manager.write_config().read_text(encoding="utf-8"))

        assert config["cloud_providers"] == providers
        assert config["broadcast"] is False

    def test_gaia_owned_keys_are_still_updated(self, manager, monkeypatch):
        monkeypatch.setenv(REQUEST_BUDGET_ENV, "4321")
        manager.config_dir.mkdir(parents=True, exist_ok=True)
        path = manager.config_dir / "config.json"
        stale = {"broadcast": True, "auto_evict": True, "global_timeout": 600}
        path.write_text(json.dumps(stale), encoding="utf-8")

        config = json.loads(manager.write_config().read_text(encoding="utf-8"))

        assert config["global_timeout"] == 4321
        assert config["broadcast"] is False
        assert config["auto_evict"] is False

    def test_a_stale_no_fetch_executables_is_stripped_loudly(self, manager, caplog):
        manager.config_dir.mkdir(parents=True, exist_ok=True)
        path = manager.config_dir / "config.json"
        path.write_text(json.dumps({"no_fetch_executables": True}), encoding="utf-8")

        with caplog.at_level("WARNING"):
            config = json.loads(manager.write_config().read_text(encoding="utf-8"))

        assert "no_fetch_executables" not in config
        assert "no_fetch_executables" in caplog.text

    def test_a_failed_write_keeps_the_old_config_and_no_temp_file(
        self, manager, monkeypatch
    ):
        manager.config_dir.mkdir(parents=True, exist_ok=True)
        path = manager.config_dir / "config.json"
        original = json.dumps({"cloud_providers": [{"name": "fireworks"}]})
        path.write_text(original, encoding="utf-8")

        def _replace_fails(src, dst):
            raise PermissionError("locked")

        monkeypatch.setattr("gaia.llm.lemonade_embedded.os.replace", _replace_fails)

        with pytest.raises(PermissionError):
            manager.write_config()

        assert path.read_text(encoding="utf-8") == original
        assert list(manager.config_dir.glob("*.tmp")) == []

    @pytest.mark.parametrize("content", ["{ not json", "[1, 2]"])
    def test_unusable_existing_config_is_replaced_loudly(
        self, manager, content, caplog
    ):
        manager.config_dir.mkdir(parents=True, exist_ok=True)
        path = manager.config_dir / "config.json"
        path.write_text(content, encoding="utf-8")

        with caplog.at_level("WARNING"):
            config = json.loads(manager.write_config().read_text(encoding="utf-8"))

        assert config["broadcast"] is False
        assert str(path) in caplog.text


class TestStatus:
    """Status reporting and stale-state recovery."""

    def test_cold_state_reports_not_installed_and_not_running(self, manager):
        status = manager.status()
        assert status.installed is False
        assert status.running is False
        assert status.base_url is None

    def test_recorded_health_asks_the_recorded_port_with_its_key(
        self, manager, monkeypatch
    ):
        assert manager.recorded_health() == (False, None)
        manager._write_state({"pid": 1, "port": 4321, "api_key": "k"})
        asked = []
        monkeypatch.setattr(
            EmbeddedLemonade,
            "_health",
            lambda self, port, key: asked.append((port, key)) or {"status": "ok"},
        )
        assert manager.recorded_health() == (True, {"status": "ok"})
        assert asked == [(4321, "k")]

    def test_recorded_health_of_an_exited_server_is_no_server(
        self, manager, monkeypatch
    ):
        """A stopped server must not read as one too busy to answer."""
        import psutil

        manager._write_state({"pid": 1, "port": 4321, "api_key": "k"})
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda self, port, key: None)

        def gone(pid):
            raise psutil.NoSuchProcess(pid)

        monkeypatch.setattr(psutil, "Process", gone)
        assert manager.recorded_health() == (False, None)

    def test_recorded_health_of_a_live_unanswering_server_is_recorded(
        self, manager, monkeypatch
    ):
        manager._write_state({"pid": 1, "port": 4321, "api_key": "k"})
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda self, port, key: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: OWN
        )
        assert manager.recorded_health() == (True, None)

    def test_unreadable_state_file_is_discarded(self, manager):
        manager.root.mkdir(parents=True, exist_ok=True)
        manager.state_path.write_text("{ not json", encoding="utf-8")
        assert manager.status().running is False

    def test_state_for_a_dead_instance_is_cleared(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 1, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "other"
        )
        assert manager.status().running is False
        assert not manager.state_path.exists(), "dead instance left a stale state file"

    def test_a_slow_daemon_keeps_its_state(self, manager, monkeypatch):
        # A daemon loading a multi-GB backend can miss the health probe. Losing
        # its pid/port/key here would orphan it with no way to stop it.
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "own"
        )

        status = manager.status()
        assert status.running is False
        assert status.unresponsive_pid == 4321
        assert manager.state_path.exists(), "live daemon lost its state file"

    def test_start_leaves_vulkan_coopmat_on_for_chat_models(self, manager, monkeypatch):
        """The global flag halved chat prompt speed for every model."""
        monkeypatch.delenv("GGML_VK_DISABLE_COOPMAT", raising=False)
        # Any GPU but the Strix Halo iGPU (see TestVulkanWorkarounds).
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded._windows_display_adapters",
            lambda: [("NVIDIA GeForce RTX 4090", "32.0.15.6094")],
        )
        monkeypatch.setattr(manager, "is_installed", lambda: True)
        monkeypatch.setattr(manager, "write_config", lambda: None)
        monkeypatch.setattr(manager, "_health", lambda *a, **k: {"status": "ok"})
        spawned = []

        def fake_popen(argv, **kwargs):
            spawned.append(kwargs["env"])
            return SimpleNamespace(pid=4321, poll=lambda: None, returncode=None)

        monkeypatch.setattr("gaia.llm.lemonade_embedded.subprocess.Popen", fake_popen)

        manager.start(port=65530)

        assert spawned and "GGML_VK_DISABLE_COOPMAT" not in spawned[0]

    def test_start_on_linux_warns_when_lemond_has_no_ca_file(
        self, manager, monkeypatch, caplog
    ):
        """#7226: still starts, since local models need no HTTPS, but says why
        cloud models and downloads will fail."""
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(
            "gaia.llm.npu_linux.raise_memlock_soft_limit", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_tls.ca_store_problem", lambda **_: "no CA file"
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_tls.plan_ca_overlay", lambda *a, **k: None
        )
        monkeypatch.setattr(manager, "is_installed", lambda: True)
        monkeypatch.setattr(manager, "write_config", lambda: None)
        monkeypatch.setattr(manager, "_health", lambda *a, **k: {"status": "ok"})
        spawned = []

        def fake_popen(argv, **kwargs):
            spawned.append(argv)
            return SimpleNamespace(pid=4321, poll=lambda: None, returncode=None)

        monkeypatch.setattr("gaia.llm.lemonade_embedded.subprocess.Popen", fake_popen)

        with caplog.at_level("WARNING"):
            manager.start(port=65530)

        assert spawned
        assert "no CA file" in caplog.text
        assert manager.ca_problem() == "no CA file"

    def _start_with_overlay(self, manager, monkeypatch, *, refuse):
        """Start on a Linux host lacking lemond's CA file; returns each spawn."""
        from gaia.llm.lemonade_tls import CaOverlay, CaOverlayError

        overlay = CaOverlay("/etc/ssl/certs", "/m", (), "/etc/pki/bundle.pem")
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(
            "gaia.llm.npu_linux.raise_memlock_soft_limit", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_tls.ca_store_problem", lambda **_: "no CA file"
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_tls.plan_ca_overlay", lambda root, **_: overlay
        )

        def enter(o):
            if refuse == "libc":
                raise CaOverlayError("this system's C library has no unshare")
            return ("enter", o)

        monkeypatch.setattr("gaia.llm.lemonade_tls.enter_ca_overlay", enter)
        monkeypatch.setattr(manager, "is_installed", lambda: True)
        monkeypatch.setattr(manager, "write_config", lambda: None)
        monkeypatch.setattr(manager, "_health", lambda *a, **k: {"status": "ok"})
        spawned = []

        def fake_popen(argv, **kwargs):
            spawned.append(kwargs)
            if refuse == "kernel" and "preexec_fn" in kwargs:
                raise lemonade_embedded.subprocess.SubprocessError(
                    "Exception occurred in preexec_fn."
                )
            return SimpleNamespace(pid=4321, poll=lambda: None, returncode=None)

        monkeypatch.setattr("gaia.llm.lemonade_embedded.subprocess.Popen", fake_popen)
        manager.start(port=65530)
        return spawned, overlay

    def test_start_on_linux_shows_lemond_the_system_bundle(
        self, manager, monkeypatch, caplog
    ):
        """#7226: lemond starts in a namespace with the CA file, so cloud models
        and downloads work and nothing blames the store."""
        with caplog.at_level("WARNING"):
            spawned, overlay = self._start_with_overlay(
                manager, monkeypatch, refuse=False
            )

        assert len(spawned) == 1
        assert spawned[0]["preexec_fn"] == ("enter", overlay)
        assert "no CA file" not in caplog.text
        assert manager._read_state()["ca_supplied"] is True
        assert manager.ca_problem() is None

    def test_a_kernel_that_refuses_the_namespace_still_starts_and_says_why(
        self, manager, monkeypatch, caplog
    ):
        with caplog.at_level("WARNING"):
            spawned, _ = self._start_with_overlay(manager, monkeypatch, refuse="kernel")

        assert len(spawned) == 2
        assert "preexec_fn" not in spawned[1]
        assert "no CA file" in caplog.text
        assert str(manager.log_path) in caplog.text
        assert manager._read_state()["ca_supplied"] is False
        assert manager.ca_problem() == "no CA file"

    def test_a_c_library_without_unshare_still_starts_and_says_why(
        self, manager, monkeypatch, caplog
    ):
        with caplog.at_level("WARNING"):
            spawned, _ = self._start_with_overlay(manager, monkeypatch, refuse="libc")

        assert len(spawned) == 1
        assert "preexec_fn" not in spawned[0]
        assert "no unshare" in caplog.text and "no CA file" in caplog.text
        assert manager._read_state()["ca_supplied"] is False
        assert manager.ca_problem() == "no CA file"

    def test_a_state_from_an_older_build_is_judged_by_the_host(
        self, manager, monkeypatch
    ):
        monkeypatch.setattr(
            "gaia.llm.lemonade_tls.ca_store_problem", lambda **_: "no CA file"
        )
        manager._write_state({"pid": 1, "port": 2, "api_key": "k"})
        assert manager.ca_problem() == "no CA file"
        manager._clear_state()
        assert manager.ca_problem() == "no CA file"

    def test_start_refuses_to_spawn_a_second_daemon(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "own"
        )

        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.start()
        assert "not answering" in str(exc.value)
        assert "gaia lemonade embedded stop" in str(exc.value)

    def test_stop_reaches_a_daemon_that_stopped_answering(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        killed = []
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade,
            "_identify",
            lambda self, pid, port, key: "other" if killed else "own",
        )
        monkeypatch.setattr(EmbeddedLemonade, "_kill_tree", staticmethod(killed.append))

        assert manager.stop() is True
        assert killed == [4321], "stalled daemon was never signalled"
        assert not manager.state_path.exists()

    def test_stop_reaps_the_server_it_started(self, manager, monkeypatch):
        """A stopped child left unreaped stays a zombie whose pid still exists."""
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        polls = []

        def poll():
            # Still exiting on the first look, reaped on the second.
            polls.append(1)
            return 0 if len(polls) > 1 else None

        child = SimpleNamespace(poll=poll)
        monkeypatch.setattr(lemonade_embedded, "_SPAWNED", {4321: child})
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(EmbeddedLemonade, "_identify", lambda *a: "gone")
        monkeypatch.setattr(
            EmbeddedLemonade, "_kill_tree", staticmethod(lambda pid: None)
        )
        monkeypatch.setattr(lemonade_embedded.time, "sleep", lambda s: None)

        assert manager.stop() is True
        assert len(polls) == 2, "stop returned before its own child was reaped"
        assert 4321 not in lemonade_embedded._SPAWNED

    def test_failed_repair_leaves_a_newer_running_version_up(
        self, manager, monkeypatch
    ):
        manager._write_state(
            {"pid": 1, "port": 4321, "api_key": "k", "version": "9999.1.0"}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: {"ok": True})

        def failed_install(self, force=False):
            raise EmbeddedLemonadeError("download failed")

        monkeypatch.setattr(EmbeddedLemonade, "install", failed_install)
        with pytest.raises(EmbeddedLemonadeError, match="still running") as exc:
            manager.start()
        assert "9999.1.0" in str(exc.value)
        assert "download failed" in str(exc.value)

    def _other_running(self, manager, monkeypatch, events, version="11.7.0"):
        manager._write_state(
            {"pid": 1, "port": 4321, "api_key": "k", "version": version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: {"ok": True})

        def fake_stop(self, timeout):
            events.append("stop")
            self._clear_state()
            return True

        monkeypatch.setattr(EmbeddedLemonade, "_stop_locked", fake_stop)

    def test_start_replaces_a_different_running_version(self, manager, monkeypatch):
        """GAIA repairs its own server in place; the user runs nothing."""
        events = []
        self._other_running(manager, monkeypatch, events)

        class Reached(Exception):
            pass

        def fake_install(self, force=False):
            events.append("install")

        def reached_spawn(self, *a, **k):
            raise Reached

        monkeypatch.setattr(EmbeddedLemonade, "install", fake_install)
        monkeypatch.setattr(
            EmbeddedLemonade, "is_installed", lambda self: "install" in events
        )
        monkeypatch.setattr(EmbeddedLemonade, "_spawn", reached_spawn)
        with pytest.raises(Reached):
            manager.start(install_if_missing=False, upgrade_mismatch=True)
        assert events == ["install", "stop"]

    def test_a_failed_repair_download_leaves_the_running_server_up(
        self, manager, monkeypatch
    ):
        events = []
        self._other_running(manager, monkeypatch, events)

        def failing_install(self, force=False):
            raise EmbeddedLemonadeError("download failed")

        monkeypatch.setattr(EmbeddedLemonade, "install", failing_install)
        with pytest.raises(EmbeddedLemonadeError, match="download failed") as exc:
            manager.start(upgrade_mismatch=True)
        assert events == []
        message = str(exc.value)
        assert "11.7.0 is still running on port 4321" in message
        assert manager.version in message

    def test_no_install_never_downloads_an_upgrade(self, manager, monkeypatch):
        """`gaia lemonade embedded start --no-install` must not download."""
        events = []
        self._other_running(manager, monkeypatch, events)

        def refused_install(self, force=False):
            raise AssertionError("downloaded despite --no-install")

        monkeypatch.setattr(EmbeddedLemonade, "install", refused_install)
        with pytest.raises(EmbeddedLemonadeError, match="not installed"):
            manager.start(install_if_missing=False)
        assert events == []

    def test_start_replaces_a_newer_running_version(self, manager, monkeypatch):
        """A newer incompatible build is also repaired to the pinned version."""
        events = []
        self._other_running(manager, monkeypatch, events, version="2026.45.3")

        class Reached(Exception):
            pass

        def fake_install(self, force=False):
            events.append("install")

        def reached_spawn(self, *args, **kwargs):
            raise Reached

        monkeypatch.setattr(EmbeddedLemonade, "install", fake_install)
        monkeypatch.setattr(
            EmbeddedLemonade, "is_installed", lambda self: "install" in events
        )
        monkeypatch.setattr(EmbeddedLemonade, "_spawn", reached_spawn)
        with pytest.raises(Reached):
            manager.start(install_if_missing=False, upgrade_mismatch=True)
        assert events == ["install", "stop"]

    def test_another_install_is_repaired_when_asked(self, manager, monkeypatch):
        (manager.root / "dist" / "2026.45.3").mkdir(parents=True)
        assert manager.replaces_other_install()

        class Reached(Exception):
            pass

        def reached_install(self, force=False):
            raise Reached

        monkeypatch.setattr(EmbeddedLemonade, "install", reached_install)
        with pytest.raises(Reached):
            manager.start(install_if_missing=False, upgrade_mismatch=True)
        with pytest.raises(EmbeddedLemonadeError, match="not installed"):
            manager.start(install_if_missing=False)

    def test_any_parseable_other_install_requires_repair(self, manager):
        (manager.root / "dist" / manager.version).mkdir(parents=True)
        (manager.root / "dist" / "2026.45.3").mkdir(parents=True)
        (manager.root / "dist" / "not-a-version").mkdir(parents=True)
        assert manager.replaces_other_install()

    def test_live_instance_is_reported_with_its_base_url(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 42, "port": 4321, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: {"ok": True})
        status = manager.status()
        assert status.running is True
        assert status.port == 4321
        assert status.base_url == "http://localhost:4321/api/v1"

    def test_stop_reports_false_when_nothing_runs(self, manager):
        assert manager.stop() is False


class TestUninstall:
    """Removing the private runtime must be complete and process-safe."""

    def test_uninstall_removes_the_runtime_tree(self, manager):
        manager.root.mkdir(parents=True)
        (manager.root / "state.json").write_text("{}", encoding="utf-8")
        (manager.root / "cache").mkdir()
        (manager.root / "cache" / "backend.bin").write_bytes(b"backend")

        assert manager.uninstall() is True
        assert not manager.root.exists()
        assert manager.uninstall() is False

    def test_uninstall_refuses_a_running_instance(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 4321, "port": 13305, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(manager, "_health", lambda *args, **kwargs: {"ok": True})

        with pytest.raises(EmbeddedLemonadeError, match="embedded Lemonade.*running"):
            manager.uninstall()
        assert manager.state_path.exists()

    def test_uninstall_refuses_an_unresponsive_instance(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 4321, "port": 13305, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(manager, "_health", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "own"
        )

        with pytest.raises(EmbeddedLemonadeError, match="embedded Lemonade.*running"):
            manager.uninstall()
        assert manager.state_path.exists()


class TestCredentials:
    """The API key must not leak into scrollback, history or CI logs."""

    def test_env_file_holds_both_variables(self, manager):
        path = manager._write_env_file(4321, "s3cret-key")
        body = path.read_text(encoding="utf-8")
        assert "s3cret-key" in body
        assert "http://localhost:4321/api/v1" in body
        assert "LEMONADE_BASE_URL" in body and "LEMONADE_API_KEY" in body
        # Marks the values as GAIA's own, so a stale copy is never trusted.
        assert "GAIA_LEMONADE_EMBEDDED" in body

    @pytest.mark.skipif(platform.system() == "Windows", reason="POSIX file modes only")
    def test_env_file_is_owner_readable_only(self, manager):
        path = manager._write_env_file(4321, "s3cret-key")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @pytest.mark.skipif(platform.system() == "Windows", reason="POSIX file modes only")
    def test_state_file_is_owner_readable_only(self, manager):
        manager._write_state(
            {"pid": 1, "port": 2, "api_key": "k", "version": manager.version}
        )
        assert stat.S_IMODE(manager.state_path.stat().st_mode) == 0o600

    def test_a_client_always_finds_the_key_while_the_record_is_rewritten(
        self, manager, monkeypatch
    ):
        """One that found none would send its request without a key, and get 401."""
        for name in ("LEMONADE_API_KEY", "LEMONADE_BASE_URL", "GAIA_LEMONADE_EMBEDDED"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(
            lemonade_client,
            "_selected_embedded_state_path",
            lambda home=None: manager.state_path,
        )
        state = {"pid": os.getpid(), "port": 18999, "api_key": "k"}
        manager._write_state(state)
        done = threading.Event()
        failed = []

        def rewrite():
            try:
                for owner in range(40):
                    manager._write_state({**state, "owner_pid": owner})
            except OSError as e:
                failed.append(e)
            finally:
                done.set()

        writer = threading.Thread(target=rewrite)
        writer.start()
        found = set()
        while not done.is_set():
            found.add(
                lemonade_client.resolve_lemonade_api_key(
                    base_url="http://127.0.0.1:18999/api/v1"
                )
            )
        writer.join()
        assert not failed
        assert found == {"k"}

    def test_clearing_state_removes_the_credentials_too(self, manager):
        # Credentials naming a dead port are worse than none: whatever grabs
        # that port next would inherit the trust.
        manager._write_state(
            {"pid": 1, "port": 2, "api_key": "k", "version": manager.version}
        )
        manager._write_env_file(2, "k")
        manager._clear_state()
        assert not manager.env_path.exists()
        assert not manager.state_path.exists()

    def test_load_command_names_the_env_file(self, manager):
        assert str(manager.env_path) in manager.env_load_command()


class TestFailureMessages:
    """Errors must name what failed and what to do about it."""

    def test_start_without_install_permission_says_how_to_install(self, manager):
        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.start(install_if_missing=False)
        assert "not installed" in str(exc.value)
        assert "gaia lemonade embedded start" in str(exc.value)

    def test_backend_install_without_a_server_says_to_start_one(self, manager):
        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.install_backend("llamacpp:vulkan")
        assert "gaia lemonade embedded start" in str(exc.value)

    def test_backend_install_passes_the_client_cli_contract(self, manager, monkeypatch):
        """The bundled client receives the documented argv and API key."""
        manager._write_state(
            {
                "pid": 4321,
                "port": 13305,
                "api_key": "secret",
                "version": manager.version,
            }
        )
        monkeypatch.setattr(manager, "_health", lambda *args, **kwargs: {"ok": True})
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("gaia.llm.lemonade_embedded.subprocess.run", fake_run)
        monkeypatch.setattr(
            manager, "_backend_entry", lambda *a: {"state": "installed"}
        )

        manager.install_backend("llamacpp:cpu", timeout=37.0)

        assert len(calls) == 1
        command, kwargs = calls[0]
        assert command == [
            str(manager.client_path),
            "--port",
            "13305",
            "backends",
            "install",
            "llamacpp:cpu",
        ]
        assert kwargs["env"]["LEMONADE_API_KEY"] == "secret"
        assert kwargs["timeout"] == 37.0
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["check"] is False

    def _stale_server(self, manager, monkeypatch, after_force):
        manager._write_state(
            {"pid": 4321, "port": 13305, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(manager, "_health", lambda *args, **kwargs: {"ok": True})
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("gaia.llm.lemonade_embedded.subprocess.run", fake_run)
        stale = {"state": "update_required", "version": "b11393"}
        monkeypatch.setattr(
            manager,
            "_backend_entry",
            lambda *a: after_force if any("--force" in c for c in calls) else stale,
        )
        return calls

    def test_a_backend_lemonade_kept_stale_is_forced_once(self, manager, monkeypatch):
        calls = self._stale_server(
            manager, monkeypatch, {"state": "installed", "version": "b12973"}
        )
        entry = manager.install_backend("llamacpp:cpu")
        assert entry["version"] == "b12973"
        assert [c[-2:] for c in calls] == [
            ["install", "llamacpp:cpu"],
            ["--force", "llamacpp:cpu"],
        ]

    def test_a_backend_still_stale_after_forcing_is_reported_not_looped(
        self, manager, monkeypatch
    ):
        stuck = {"state": "update_required", "version": "b11393"}
        calls = self._stale_server(manager, monkeypatch, stuck)
        assert manager.install_backend("llamacpp:cpu") == stuck
        assert len(calls) == 2

    def test_a_server_that_wont_report_the_backend_says_so(self, manager, monkeypatch):
        manager._write_state(
            {"pid": 4321, "port": 1, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(manager, "_health", lambda *args, **kwargs: {"ok": True})
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.subprocess.run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        with pytest.raises(EmbeddedLemonadeError) as exc:
            manager.install_backend("llamacpp:cpu")
        assert "didn't report it afterwards" in str(exc.value)


def test_checking_a_live_pid_never_kills_it_when_the_os_is_faked():
    """Tests fake ``platform.system``; the liveness probe must still be harmless."""
    import subprocess
    import sys
    from unittest.mock import patch

    from gaia.llm.lemonade_embedded import pid_exists

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        for faked in ("Linux", "Windows", "Darwin"):
            with patch("platform.system", return_value=faked):
                assert pid_exists(child.pid)
        assert child.poll() is None, "pid_exists terminated the process it probed"
    finally:
        child.kill()
        child.wait()


def test_pinned_digests_are_bare_hex_like_the_installer_computes():
    """The release API publishes ``sha256:<hex>``; the installer compares against
    ``hexdigest()``, so a pasted prefix would fail every embedded install."""
    import re

    from gaia.llm.lemonade_embedded import EMBEDDABLE_SHA256

    assert EMBEDDABLE_SHA256
    for asset, digest in EMBEDDABLE_SHA256.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest), f"{asset}: {digest!r}"


class TestVulkanWorkarounds:
    """An old Strix Halo driver crashed Qwen3.6 under Vulkan coopmat; newer ones don't."""

    OLD = "32.0.12078.30"  # measured crashing
    NEW = "32.0.31016.2"  # measured running Qwen3.6 with coopmat on

    @pytest.fixture(autouse=True)
    def _windows(self, monkeypatch):
        monkeypatch.setattr("gaia.llm.lemonade_embedded.sys.platform", "win32")
        monkeypatch.delenv("GGML_VK_DISABLE_COOPMAT", raising=False)

    def _adapters(self, monkeypatch, *adapters):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded._windows_display_adapters",
            lambda: list(adapters),
        )

    @pytest.mark.parametrize(
        "name",
        [
            "AMD Radeon(TM) 8060S Graphics",
            "AMD Radeon(TM) 8050S Graphics",
            "AMD Radeon(TM) 8040S Graphics",
        ],
    )
    @pytest.mark.parametrize("version", [OLD, "32.0.11021.1"])
    def test_strix_halo_on_an_old_driver_turns_coopmat_off(
        self, monkeypatch, name, version
    ):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        self._adapters(
            monkeypatch,
            ("Microsoft Basic Display Adapter", "10.0.26100.1"),
            (name, version),
        )
        assert vulkan_workarounds() == {"GGML_VK_DISABLE_COOPMAT": "1"}

    @pytest.mark.parametrize("version", [NEW, "32.0.12078.31", "33.0.1.0"])
    def test_strix_halo_on_a_newer_driver_keeps_coopmat(self, monkeypatch, version):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        self._adapters(monkeypatch, ("AMD Radeon(TM) 8060S Graphics", version))
        assert vulkan_workarounds() == {}

    @pytest.mark.parametrize("version", ["", "unknown"])
    def test_an_unreadable_driver_version_leaves_coopmat_on(self, monkeypatch, version):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        self._adapters(monkeypatch, ("AMD Radeon(TM) 8060S Graphics", version))
        assert vulkan_workarounds() == {}

    @pytest.mark.parametrize(
        "name", ["AMD Radeon(TM) 890M Graphics", "NVIDIA GeForce RTX 4090", ""]
    )
    def test_other_gpus_are_left_alone(self, monkeypatch, name):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        self._adapters(monkeypatch, (name, self.OLD))
        assert vulkan_workarounds() == {}

    def test_a_value_the_user_set_wins(self, monkeypatch):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        self._adapters(monkeypatch, ("AMD Radeon(TM) 8060S Graphics", self.OLD))
        monkeypatch.setenv("GGML_VK_DISABLE_COOPMAT", "0")
        assert vulkan_workarounds() == {}

    @pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows registry")
    def test_the_real_registry_reads_without_raising(self, monkeypatch):
        from gaia.llm.lemonade_embedded import _windows_display_adapters

        for name, version in _windows_display_adapters():
            assert isinstance(name, str) and isinstance(version, str)

    def test_not_windows_reads_nothing(self, monkeypatch):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        monkeypatch.setattr("gaia.llm.lemonade_embedded.sys.platform", "linux")
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded._windows_display_adapters",
            lambda: pytest.fail("read the registry off Windows"),
        )
        assert vulkan_workarounds() == {}


class TestOrphanedBackends:
    """The reaper's choice, on every platform, against a fake process table.
    test_lemonade_orphaned_backends.py runs it on real processes (Windows)."""

    BORN = 1000.0

    class _Proc:
        def __init__(self, pid, ppid, exe, kill_denied=False):
            self.pid = pid
            self._ppid, self._exe = ppid, exe
            self._kill_denied = kill_denied
            self.killed = False

        def name(self):
            return Path(self._exe).name

        def exe(self):
            return self._exe

        def ppid(self):
            return self._ppid

        def create_time(self):
            return TestOrphanedBackends.BORN

        def kill(self):
            import psutil

            if self._kill_denied:
                raise psutil.AccessDenied(self.pid)
            self.killed = True

    def _world(self, manager, monkeypatch, procs, alive=None, hidden=()):
        """*procs* make the process table. *alive* maps the other live pids to
        their start times; *hidden* pids exist but may not be inspected."""
        import psutil

        alive = alive or {}
        (manager.cache_dir / "bin" / "llamacpp").mkdir(parents=True)
        for name in ("llama-server", "llama-bench"):
            (manager.cache_dir / "bin" / "llamacpp" / name).touch()
        table = {proc.pid: proc for proc in procs}
        monkeypatch.setattr(psutil, "pids", lambda: sorted({*table, *alive, *hidden}))
        monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: (procs, []))

        class Anchor:
            def __new__(cls, pid):
                # A backend in the table is returned as itself; __init__ is skipped.
                return table.get(pid) or super().__new__(cls)

            def __init__(self, pid):
                if pid not in alive and pid not in hidden:
                    raise psutil.NoSuchProcess(pid)
                self.pid = pid

            def name(self):
                if self.pid in hidden:
                    raise psutil.AccessDenied(self.pid)
                return "other.exe"

            def create_time(self):
                if self.pid in hidden:
                    raise psutil.AccessDenied(self.pid)
                return alive[self.pid]

        monkeypatch.setattr(psutil, "Process", Anchor)

    def _bin(self, manager, name="llama-server"):
        return str(manager.cache_dir / "bin" / "llamacpp" / name)

    def _anchored(self, monkeypatch, windows):
        real = lemonade_embedded._anchor_pid
        monkeypatch.setattr(
            lemonade_embedded, "_anchor_pid", lambda proc: real(proc, windows)
        )

    def _windows(self, monkeypatch):
        self._anchored(monkeypatch, windows=True)

    def test_only_orphans_from_this_install_are_killed(self, manager, monkeypatch):
        self._windows(monkeypatch)
        orphan = self._Proc(10, 1, self._bin(manager))
        served = self._Proc(11, 2, self._bin(manager))
        bench = self._Proc(12, 3, self._bin(manager, "llama-bench"))
        theirs = self._Proc(13, 1, str(manager.root.parent / "x" / "llama-server"))
        # 2 is a live lemond, 3 the user's shell: both older than the backends.
        self._world(
            manager,
            monkeypatch,
            [orphan, served, bench, theirs],
            alive={2: self.BORN - 5, 3: self.BORN - 60},
        )

        assert manager._reap_orphaned_backends() == [10]
        assert orphan.killed
        assert not served.killed and not bench.killed and not theirs.killed

    def test_a_dead_parents_reused_pid_does_not_shelter_its_orphan(
        self, manager, monkeypatch
    ):
        self._windows(monkeypatch)
        orphan = self._Proc(10, 2, self._bin(manager))
        # pid 2 is alive again, but started after the backend did.
        self._world(manager, monkeypatch, [orphan], alive={2: self.BORN + 30})

        assert manager._reap_orphaned_backends() == [10]

    def test_on_posix_an_orphan_is_found_by_its_session_not_its_parent(
        self, manager, monkeypatch
    ):
        """Reparented to init (pid 1, alive and old), the backend still sits in
        dead lemond's session; the user's tool sits in their live shell's."""
        self._anchored(monkeypatch, windows=False)
        monkeypatch.setattr(
            lemonade_embedded.os,
            "getsid",
            lambda pid: {10: 50, 12: 3}[pid],
            raising=False,
        )
        orphan = self._Proc(10, 1, self._bin(manager))
        bench = self._Proc(12, 3, self._bin(manager, "llama-bench"))
        self._world(
            manager, monkeypatch, [orphan, bench], alive={1: 0.0, 3: self.BORN - 60}
        )

        assert manager._reap_orphaned_backends() == [10]
        assert not bench.killed

    def test_an_anchor_the_os_hides_keeps_its_backend(self, manager, monkeypatch):
        self._windows(monkeypatch)
        child = self._Proc(10, 2, self._bin(manager))
        self._world(manager, monkeypatch, [child], hidden={2})

        assert manager._reap_orphaned_backends() == []
        assert not child.killed

    def test_an_orphan_it_may_not_kill_is_reported(self, manager, monkeypatch, caplog):
        self._windows(monkeypatch)
        child = self._Proc(10, 1, self._bin(manager), kill_denied=True)
        self._world(manager, monkeypatch, [child])

        with caplog.at_level("WARNING"):
            assert manager._reap_orphaned_backends() == []
        assert any("may not stop it" in r.getMessage() for r in caplog.records)

    def test_nothing_is_scanned_without_backends_installed(self, manager, monkeypatch):
        import psutil

        monkeypatch.setattr(psutil, "pids", lambda: pytest.fail("scanned for nothing"))
        assert manager._reap_orphaned_backends() == []

    def test_a_healthy_status_never_scans(self, manager, monkeypatch):
        """status() is on every request's path; the scan belongs to the gone
        branch only."""
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: {"ok": True})
        monkeypatch.setattr(
            EmbeddedLemonade,
            "_reap_orphaned_backends",
            lambda self: pytest.fail("scanned processes on a healthy status"),
        )
        assert manager.status().running

    def test_a_start_scans_once(self, manager, monkeypatch):
        scans = []
        monkeypatch.setattr(
            EmbeddedLemonade, "_reap_orphaned_backends", lambda self: scans.append(1)
        )
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "other"
        )
        monkeypatch.setattr(manager, "is_installed", lambda: False)
        with pytest.raises(EmbeddedLemonadeError):
            manager.start(install_if_missing=False)
        assert scans == []  # the gone server was found, but start reaps later

    def test_a_start_recorded_meanwhile_is_not_forgotten(self, manager, monkeypatch):
        """status() finds the old server gone while another process records a
        new one: only the old record may be cleared."""
        manager._write_state(
            {"pid": 4321, "port": 65535, "api_key": "k", "version": manager.version}
        )
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda *a, **k: None)
        monkeypatch.setattr(
            EmbeddedLemonade, "_identify", lambda self, pid, port, key: "other"
        )

        def new_start_meanwhile(self, state):
            self._write_state({**state, "pid": 9999})

        monkeypatch.setattr(EmbeddedLemonade, "_report_gone", new_start_meanwhile)
        monkeypatch.setattr(EmbeddedLemonade, "_reap_orphaned_backends", lambda s: [])

        manager.status()
        assert manager._read_state()["pid"] == 9999


class TestPortProbeOnAFullBacklog:
    """A listener with a full backlog holds the port. Linux leaves the connect
    hanging (a timeout); macOS resets it. Both must read as taken (#8789)."""

    @pytest.mark.parametrize("error", [TimeoutError, ConnectionResetError])
    def test_the_port_answers(self, monkeypatch, error):
        def full_backlog(*args, **kwargs):
            raise error()

        monkeypatch.setattr(lemonade_embedded.socket, "create_connection", full_backlog)
        assert lemonade_embedded._answers(
            lemonade_embedded.socket.AF_INET, "127.0.0.1", 65000
        )

    @pytest.mark.parametrize("error", [TimeoutError, ConnectionResetError])
    def test_the_port_is_not_free(self, monkeypatch, error):
        def full_backlog(*args, **kwargs):
            raise error()

        monkeypatch.setattr(lemonade_embedded.sys, "platform", "darwin")
        monkeypatch.setattr(lemonade_embedded.socket, "create_connection", full_backlog)
        assert lemonade_embedded._port_free(65000) is False
