# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A path check costs the same with one grant or hundreds (#8035).

A chat with hundreds of attached documents grants each one as its own path.
Every check canonicalised every grant, so loading them took time that grew
with the square of their number.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

import gaia.security as security
from gaia.security import PathValidator

GRANTS = 300


@pytest.fixture
def documents(tmp_path):
    folder = (tmp_path / "library").resolve()
    folder.mkdir()
    paths = []
    for i in range(GRANTS):
        doc = folder / f"note_{i:03d}.txt"
        doc.write_text(f"note {i}", encoding="utf-8")
        paths.append(str(doc))
    return folder, paths


def _granted(paths):
    validator = PathValidator([])
    for path in paths:
        validator.add_allowed_path(path)
    return validator


def _canonicalisations(check):
    real = security._scope_root
    with patch.object(security, "_scope_root", side_effect=real) as counted:
        result = check()
    return result, counted.call_count


def test_a_granted_file_is_checked_without_canonicalising_every_grant(documents):
    _, paths = documents
    validator = _granted(paths)

    for path in (paths[0], paths[GRANTS // 2], paths[-1]):
        allowed, calls = _canonicalisations(
            lambda p=path: validator.is_path_allowed(p, prompt_user=False)
        )
        assert allowed
        assert calls <= 2, f"{calls} grants canonicalised for one granted file"


def test_an_exact_grant_is_found_without_canonicalising_every_grant(documents):
    """Chat copies are opened only by a grant of the exact file."""
    _, paths = documents
    validator = _granted(paths)

    exact, calls = _canonicalisations(
        lambda: validator._granted_exactly(Path(paths[-1]))
    )
    assert exact
    assert calls <= 2


def test_a_file_in_a_granted_folder_is_found_among_many_file_grants(
    documents, tmp_path
):
    folder, paths = documents
    other = (tmp_path / "other").resolve()
    other.mkdir()
    inside = other / "inside.txt"
    inside.write_text("inside", encoding="utf-8")
    validator = _granted([*paths, str(other)])

    allowed, calls = _canonicalisations(
        lambda: validator.is_path_allowed(str(inside), prompt_user=False)
    )
    assert allowed
    assert calls <= 2


def test_an_ungranted_file_is_still_refused(documents):
    folder, paths = documents
    validator = _granted(paths[:-1])

    assert not validator.is_path_allowed(paths[-1], prompt_user=False)
    assert not validator.is_path_allowed(str(folder), prompt_user=False)


def test_a_grant_spelled_through_a_link_still_counts(tmp_path):
    real = (tmp_path / "real").resolve()
    real.mkdir()
    doc = real / "doc.txt"
    doc.write_text("doc", encoding="utf-8")
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    validator = PathValidator([])
    validator.add_allowed_path(str(tmp_path / "elsewhere"))
    # Stored unresolved, as the env-scope branch of add_allowed_path can.
    validator.allowed_paths.add(link)

    assert validator.is_path_allowed(str(doc), prompt_user=False)
