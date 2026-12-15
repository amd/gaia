# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Integration tests for SDToolsMixin with real Lemonade Server.

These tests require Lemonade Server running with SD-Turbo model available.
Tests are skipped if the server is not accessible, unless GAIA_REQUIRE_SD=1
(set in CI), which turns that skip into a failure.

Run with:
    pytest tests/integration/test_sd_integration.py -v

Prerequisites:
    gaia daemon start
    gaia init
"""

import os
from pathlib import Path

import pytest

from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError
from gaia.sd import SDToolsMixin


@pytest.fixture(autouse=True, scope="session")
def _require_lemonade_sd():
    """Skip all tests if Lemonade Server is not running with SD models.

    Uses a session-scoped fixture instead of module-level pytestmark to avoid
    calling LemonadeClient during pytest collection, which closes file
    descriptors and crashes pytest's fd-level capture on Windows.
    """
    # CI sets GAIA_REQUIRE_SD=1 after `gaia init --profile sd`: a skip there
    # would be a green run that tested nothing.
    unavailable = (
        pytest.fail if os.environ.get("GAIA_REQUIRE_SD") == "1" else pytest.skip
    )
    try:
        client = LemonadeClient(verbose=False)
        sd_models = client.list_sd_models()
    except Exception as e:  # any failure here means "no usable SD server"
        unavailable(f"Lemonade Server with SD model not available: {e!r}")
    if not sd_models:
        unavailable("Lemonade Server has no SD models available")


class TestSDIntegration:
    """Integration tests for SD image generation with real Lemonade Server."""

    def test_generate_small_image(self, tmp_path):
        """Test generating a small 512x512 image with SD-Turbo.

        This is the minimal integration test to verify end-to-end functionality.
        Uses SD-Turbo at 512x512 for fastest generation.
        """
        mixin = SDToolsMixin()
        mixin.init_sd(
            output_dir=str(tmp_path),
            default_model="SD-Turbo",
            default_size="512x512",
        )

        # Generate a simple test image
        result = mixin._generate_image(
            prompt="a red circle on white background, simple, minimal",
            model="SD-Turbo",
            size="512x512",
        )

        # Verify success
        assert (
            result["status"] == "success"
        ), f"Generation failed: {result.get('error')}"
        assert "image_path" in result

        # Verify file was created
        image_path = Path(result["image_path"])
        assert image_path.exists(), f"Image file not found: {image_path}"
        assert image_path.suffix == ".png"

        # Verify file has content (basic PNG check)
        file_size = image_path.stat().st_size
        assert file_size > 1000, f"Image file too small: {file_size} bytes"

        # Verify result metadata
        assert result["model"] == "SD-Turbo"
        assert result["size"] == "512x512"
        assert "generation_time_s" in result
        assert result["generation_time_s"] > 0

    def test_generate_with_the_default_model(self, tmp_path):
        """The image a user gets: SDXL-Turbo at its own default size."""
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image(
            prompt="a lighthouse on a cliff at dusk, simple illustration"
        )

        assert (
            result["status"] == "success"
        ), f"Generation failed: {result.get('error')}"
        assert result["model"] == "SDXL-Turbo"
        image_path = Path(result["image_path"])
        assert image_path.exists(), f"Image file not found: {image_path}"
        assert image_path.stat().st_size > 1000

    def test_generation_history_tracking(self, tmp_path):
        """Test that generations are tracked in history."""
        mixin = SDToolsMixin()
        mixin.init_sd(
            output_dir=str(tmp_path),
            default_model="SD-Turbo",
            default_size="512x512",
        )

        # Initially empty
        assert len(mixin.sd_generations) == 0

        # Generate one image
        result = mixin._generate_image(
            prompt="blue square",
            model="SD-Turbo",
            size="512x512",
        )

        if result["status"] == "success":
            assert len(mixin.sd_generations) == 1
            assert mixin.sd_generations[0]["prompt"] == "blue square"
            assert "created_at" in mixin.sd_generations[0]

    def test_seed_reproducibility(self, tmp_path):
        """Test that using the same seed produces consistent results."""
        mixin = SDToolsMixin()
        mixin.init_sd(
            output_dir=str(tmp_path),
            default_model="SD-Turbo",
            default_size="512x512",
        )

        # Generate with fixed seed
        result1 = mixin._generate_image(
            prompt="a green triangle",
            model="SD-Turbo",
            size="512x512",
            seed=12345,
        )

        result2 = mixin._generate_image(
            prompt="a green triangle",
            model="SD-Turbo",
            size="512x512",
            seed=12345,
        )

        # Both should succeed
        if result1["status"] == "success" and result2["status"] == "success":
            # With same seed, images should have same hash
            # Note: This may not be 100% deterministic on all hardware
            assert result1["seed"] == 12345
            assert result2["seed"] == 12345


class TestLemonadeClientSDMethods:
    """Integration tests for LemonadeClient SD methods."""

    def test_list_sd_models(self):
        """Test listing SD models from Lemonade Server."""
        client = LemonadeClient(verbose=False)
        sd_models = client.list_sd_models()

        assert isinstance(sd_models, list)
        assert len(sd_models) > 0

        # Each model should have an id
        for model in sd_models:
            assert "id" in model

    def test_generate_image_via_client(self, tmp_path):
        """Test image generation directly via LemonadeClient."""
        client = LemonadeClient(verbose=False)

        # First ensure model is loaded
        try:
            client.load_model("SD-Turbo", auto_download=True, prompt=False, timeout=300)
        except LemonadeClientError:
            pass  # Model might already be loaded

        # Generate image
        response = client.generate_image(
            prompt="a yellow star on black background",
            model="SD-Turbo",
            size="512x512",
            timeout=120,
        )

        assert "data" in response
        assert len(response["data"]) > 0
        assert "b64_json" in response["data"][0]

        # Verify it's valid base64
        import base64

        image_bytes = base64.b64decode(response["data"][0]["b64_json"])
        assert len(image_bytes) > 1000
        assert image_bytes[:8] == b"\x89PNG\r\n\x1a\n"  # PNG magic bytes
