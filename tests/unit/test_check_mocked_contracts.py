# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""util/check_mocked_contracts.py: dict-literal mock pins and integration tests
that cannot fail (#3328).
"""

import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_mocked_contracts as cmc  # noqa: E402


def _sites(source, path="tests/unit/test_x.py"):
    return cmc.find_sites(textwrap.dedent(source), path)


@pytest.mark.parametrize(
    "line",
    [
        'send.assert_called_once_with("post", {"recipe": "flm"})',
        'send.assert_called_with(data={"recipe": "flm"})',
        'send.assert_any_await({"recipe": "flm"})',
    ],
)
def test_dict_literal_pin_is_flagged(line):
    assert _sites(line) == ([1], [])


def test_other_asserts_are_not_flagged():
    source = """
    send.assert_called_once_with("post", payload)
    assert send.call_args[0][1] == {"recipe": "flm"}
    """
    assert _sites(source) == ([], [])


@pytest.mark.parametrize(
    "body",
    [
        """
        try:
            pull()
        except Exception as e:
            print(e)  # Don't fail the test
        """,
        """
        try:
            pull()
        except:
            pass
        """,
        """
        try:
            pull()
        except LemonadeClientError as e:
            print(e)
        """,
        """
        if "all_models_loaded" in response:
            assert response["all_models_loaded"]
        else:
            print("field missing")
        """,
    ],
)
def test_integration_test_that_cannot_fail_is_flagged(body):
    source = "def test_pull():\n" + textwrap.indent(textwrap.dedent(body), "    ")
    assert len(_sites(source, "tests/integration/test_x.py")[1]) == 1
    in_class = "class TestPullIntegration:\n" + textwrap.indent(source, "    ")
    assert len(_sites(in_class)[1]) == 1
    # The same code outside an integration scope is not this check's business.
    assert _sites(source) == ([], [])


def test_integration_code_that_can_fail_is_not_flagged():
    source = """
    def _cleanup():
        try:
            stop()
        except Exception:
            pass

    def test_pull():
        try:
            pull()
        except Exception as e:
            pytest.fail(str(e))
        try:
            pull()
        except Exception as e:
            errors.append(repr(e))
        try:
            pull()
        except ValueError:
            pass
        if "code" in body:
            assert body["code"] == 1
        else:
            raise AssertionError(body)
    """
    assert _sites(source, "tests/integration/test_x.py") == ([], [])


def test_counts_must_match_the_allowlist(tmp_path, monkeypatch, capsys):
    (tmp_path / "tests").mkdir()
    test_file = tmp_path / "tests" / "test_x.py"
    test_file.write_text('send.assert_called_once_with({"a": 1})\n')
    allowlist = tmp_path / "allow.yml"
    monkeypatch.setattr(cmc, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cmc, "ALLOWLIST_PATH", allowlist)

    allowlist.write_text("")
    assert cmc.run_check() == 1
    assert "tests/test_x.py: 1 payload_pins" in capsys.readouterr().err

    allowlist.write_text("payload_pins:\n  tests/test_x.py: 1\n")
    assert cmc.run_check() == 0

    test_file.write_text("")
    assert cmc.run_check() == 1
    assert "Lower the number" in capsys.readouterr().err


def test_repo_passes():
    assert cmc.run_check() == 0
