# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The published query contract accepts and refuses the same turns gaiacpp does."""

import pytest

pytest.importorskip("gaiapy")

from gaiapy import export_openapi  # noqa: E402

TURN = {"query": "hello", "run_id": "r1", "context": []}


def test_a_turn_without_sampling_keeps_the_model_defaults():
    assert export_openapi.QueryRequest(**TURN).sampling == {}


def test_an_explicit_zero_is_kept():
    values = {"temperature": 0, "top_k": 0, "min_p": 0}
    assert export_openapi.QueryRequest(**TURN, sampling=values).sampling == values


@pytest.mark.parametrize("switch", [True, False])
def test_a_thinking_switch_and_an_effort_level_are_refused_together(switch):
    sampling = {"enable_thinking": switch}
    assert export_openapi.QueryRequest(**TURN, sampling=sampling).sampling == sampling
    with pytest.raises(ValueError, match="not both"):
        export_openapi.QueryRequest(**TURN, sampling=sampling, reasoning_effort="low")


def test_other_sampling_fields_work_with_an_effort_level():
    turn = export_openapi.QueryRequest(
        **TURN, sampling={"top_p": 0.95}, reasoning_effort="low"
    )
    assert (turn.sampling, turn.reasoning_effort) == ({"top_p": 0.95}, "low")


@pytest.mark.parametrize(
    "sampling",
    [{"temperature": 2.1}, {"top_k": 0.5}, {"top_p": float("nan")}, {"unknown": 1}],
)
def test_a_value_the_engine_would_refuse_is_refused(sampling):
    with pytest.raises(ValueError, match="sampling"):
        export_openapi.QueryRequest(**TURN, sampling=sampling)
