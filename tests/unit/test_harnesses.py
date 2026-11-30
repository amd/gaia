# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The harness table: one list of the programs that can answer as GAIA."""

import dataclasses
import json
from pathlib import Path

import pytest

from gaia.config import GaiaConfig
from gaia.harnesses import (
    DEFAULT_HARNESS,
    HARNESSES,
    HarnessUnavailableError,
    harness,
    require_runnable,
)

_TUI_TABLE = (
    Path(__file__).resolve().parents[2]
    / "tui"
    / "internal"
    / "catalog"
    / "harnesses.json"
)


def test_the_tui_reads_the_same_harnesses():
    rows = json.loads(_TUI_TABLE.read_text(encoding="utf-8"))["harnesses"]
    assert rows == [dataclasses.asdict(h) for h in HARNESSES]


def test_the_python_agent_is_the_recommended_default():
    assert DEFAULT_HARNESS == "gaiapy"
    assert harness("gaiapy").status == "recommended"
    assert [h.name for h in HARNESSES if h.status == "recommended"] == ["gaiapy"]


def test_gaiacode_is_offered_as_beta_and_gaiapy_stays_the_default():
    code = harness("gaiacode")
    assert code is not None and code.native and code.status == "beta"
    assert code.runnable
    assert DEFAULT_HARNESS == "gaiapy" and harness("gaiapy").status == "recommended"


def test_config_set_offers_only_runnable_harnesses():
    assert GaiaConfig.FLAGSHIP_AGENT_CHOICES == tuple(
        h.name for h in HARNESSES if h.runnable
    )


@pytest.mark.parametrize("name", ["gaiapy", "gaiacpp", "gaiacode"])
def test_a_runnable_harness_passes(name):
    assert require_runnable(name) == name


@pytest.fixture
def unoffered(monkeypatch):
    """A harness this version knows the name of but doesn't offer yet."""
    from gaia import harnesses

    row = harnesses.Harness(
        "gaianext", native=True, label="Next", status="beta", runnable=False
    )
    monkeypatch.setattr(harnesses, "HARNESSES", harnesses.HARNESSES + (row,))
    monkeypatch.delenv("GAIA_UNPROVEN_HARNESS", raising=False)
    return row.name


@pytest.mark.parametrize("name", ["gaianext", "rust"])
def test_a_harness_that_cannot_run_names_the_fix(unoffered, name):
    with pytest.raises(HarnessUnavailableError) as e:
        require_runnable(name)
    assert name in str(e.value) and "Settings" in str(e.value)


def test_the_eval_override_runs_only_the_harness_it_names(unoffered, monkeypatch):
    monkeypatch.setenv("GAIA_UNPROVEN_HARNESS", unoffered)
    assert require_runnable(unoffered) == unoffered
    # It never makes an unknown name runnable.
    with pytest.raises(HarnessUnavailableError):
        require_runnable("rust")


def test_without_the_override_an_unoffered_harness_refuses(unoffered):
    with pytest.raises(HarnessUnavailableError):
        require_runnable(unoffered)
