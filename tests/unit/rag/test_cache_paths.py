# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""RAG reads and clears the folder where it wrote the cache."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from gaia import config
from gaia.rag import sdk


@pytest.fixture
def profile(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.chdir(tmp_path)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(user))
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/selected")
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", config.gaia_home())
    monkeypatch.setattr(sdk.RAGSDK, "_check_dependencies", lambda self: None)
    monkeypatch.setattr(sdk, "AgentSDK", Mock())
    return tmp_path / "~" / "selected"


def _rag(**options):
    cfg = sdk.RAGConfig(model="fixture", vlm_model=None, **options)
    return sdk.RAGSDK(cfg, path_validator=Mock())


@pytest.mark.parametrize("override", [None, "~/custom", "./project-cache"])
def test_cache_operations_share_one_folder(tmp_path, monkeypatch, profile, override):
    expected = tmp_path / override if override else profile / "cache" / "rag"
    locks, removed = [], []

    def record_lock(path):
        locks.append(path.resolve().parent)
        return nullcontext()

    monkeypatch.setattr(sdk, "file_lock", record_lock)
    monkeypatch.setattr(Path, "unlink", lambda path: removed.append(path.resolve()))
    monkeypatch.setattr(sdk, "write_bytes_atomic", lambda p, b: Path(p).write_bytes(b))
    rag = _rag(cache_dir=override) if override else _rag()
    rag._hmac_key = b"fixture"
    digest = "b" * 64
    path = rag._get_cache_path("sample.txt", f"{'a' * 16}_{digest[:32]}")
    assert Path(path).resolve().parent == expected.resolve()
    data = {"chunks": ["sample"]}
    rag._save_cache(path, data)
    assert rag._verify_and_load_cache(path) == data
    (expected / "unrelated.json").write_text("keep", encoding="utf-8")
    (expected / "unrelated.npy").write_bytes(b"keep")
    vectors = rag._vectors_path(data["chunks"])
    rag._save_vectors(vectors, np.ones((1, 2)))
    assert Path(vectors).resolve().parent == expected.resolve()
    np.testing.assert_array_equal(rag._load_vectors(vectors, 1), [[1, 1]])

    owned = {
        Path(path).resolve(),
        Path(path + ".sig").resolve(),
        Path(vectors).resolve(),
    }
    sdk.forget_cached_document(digest, [rag.config.embedding_model], cache_dir=override)
    assert set(removed) == owned
    removed.clear()
    rag.clear_cache()
    assert set(removed) == owned
    assert locks == [expected.resolve()] * 6
    assert not list(Path.home().iterdir())


def test_separate_config_does_not_unprotect_the_initial_home(
    tmp_path, monkeypatch, profile
):
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", tmp_path / "config")
    rag = _rag(cache_dir=str(profile))
    monkeypatch.chdir(Path.home())
    monkeypatch.setattr(sdk, "file_lock", lambda path: pytest.fail(str(path)))
    with pytest.raises(ValueError, match="Refusing to clear"):
        rag.clear_cache()


def test_cache_metadata_follows_the_original_profile_after_chdir(monkeypatch, profile):
    rag = _rag()
    monkeypatch.chdir(Path.home())
    requested = []
    monkeypatch.setattr(
        sdk, "file_lock", lambda path: requested.append(path) or nullcontext()
    )
    monkeypatch.setattr(sdk, "write_bytes_atomic", Mock())
    rag._get_hmac_key()
    assert len(requested) == 1
    assert requested[0].parent == profile / "cache"


def test_unknown_user_prefix_stays_literal(monkeypatch, tmp_path, profile):
    relative = "~gaia-fixture-no-user-718/cache"
    rag = _rag(cache_dir=relative)
    locks = []
    monkeypatch.setattr(
        sdk, "file_lock", lambda path: locks.append(path) or nullcontext()
    )
    rag.clear_cache()
    assert [p.parent for p in locks] == [(tmp_path / relative).resolve()]


def test_relative_override_follows_the_working_directory(
    tmp_path, monkeypatch, profile
):
    rag = _rag(cache_dir="project-cache")
    before = Path(rag._vectors_path(["sample"])).resolve()
    assert before.parent == tmp_path / "project-cache"
    monkeypatch.chdir(Path.home())
    locks = []
    monkeypatch.setattr(
        sdk, "file_lock", lambda path: locks.append(path.parent) or nullcontext()
    )
    rag.clear_cache()
    after = Path(rag._vectors_path(["sample"])).resolve()
    assert locks == [after.parent] == [Path.home() / "project-cache"]
    assert before.name == after.name


def test_default_is_bound_when_the_config_is_created(tmp_path, monkeypatch, profile):
    rag = _rag()
    monkeypatch.chdir(tmp_path / "user")
    assert Path(rag.config.cache_dir) == profile / "cache" / "rag"


def test_config_override_still_protects_both_roots(tmp_path, monkeypatch, profile):
    root = tmp_path / "config"
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", root)
    assert Path(_rag().config.cache_dir) == root / "cache" / "rag"
    monkeypatch.setattr(sdk, "file_lock", lambda path: pytest.fail(str(path)))
    monkeypatch.setattr(Path, "unlink", lambda path: pytest.fail(str(path)))
    for folder in (root, profile):
        with pytest.raises(ValueError, match="Refusing to clear"):
            _rag(cache_dir=str(folder)).clear_cache()


@pytest.mark.parametrize(
    "target", ["home", "tilde", "profile", "expanded", "default", "moved"]
)
def test_clear_refuses_protected_folders(monkeypatch, profile, target):
    directory = {
        "home": Path.home(),
        "tilde": Path("~"),
        "profile": profile,
        "expanded": Path.home() / "selected",
        "moved": profile,
        "default": config.default_gaia_home(),
    }[target]
    rag = _rag(cache_dir=str(directory))
    if target == "moved":
        monkeypatch.chdir(Path.home())
    monkeypatch.setattr(sdk, "file_lock", lambda path: pytest.fail(str(path)))
    monkeypatch.setattr(Path, "unlink", lambda path: pytest.fail(str(path)))
    with pytest.raises(ValueError, match="Refusing to clear"):
        rag.clear_cache()
