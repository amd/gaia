# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Invalid coder selections are rejected without echoing the value."""

import pytest

from gaia import developer_mode

MARKER = "invalid-example"


def test_an_invalid_coder_is_not_echoed():
    with pytest.raises(ValueError) as caught:
        developer_mode.check_coder(MARKER)
    message = str(caught.value)
    assert MARKER not in message
    assert "developer_coder must be one of" in message
    assert ", ".join(developer_mode.CODERS) in message
    assert "Settings" in message
    assert f"gaia config set {developer_mode.CODER_CONFIG_KEY}" in message


def test_an_invalid_coder_model_is_not_echoed():
    with pytest.raises(ValueError) as caught:
        developer_mode.check_coder_model(MARKER)
    message = str(caught.value)
    assert MARKER not in message
    assert "developer_coder_model must be one of" in message
    assert ", ".join(developer_mode.CODER_MODELS) in message
    assert "Settings" in message
    assert f"gaia config set {developer_mode.CODER_MODEL_CONFIG_KEY}" in message
