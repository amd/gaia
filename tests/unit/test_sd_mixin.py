# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for SDToolsMixin - Stable Diffusion image generation tools."""

import base64
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from gaia.sd import SDToolsMixin


def _png_bytes(colours=((200, 30, 30), (20, 20, 220))) -> bytes:
    """A real PNG, two-coloured unless given one colour."""
    img = Image.new("RGB", (8, 8), colours[0])
    if len(colours) > 1:
        img.paste(colours[1], (0, 0, 4, 8))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _png_b64(colours=((200, 30, 30), (20, 20, 220))) -> str:
    """A real PNG, base64-encoded the way Lemonade returns it."""
    return base64.b64encode(_png_bytes(colours)).decode()


@pytest.fixture
def mock_lemonade_client():
    """Create a mock LemonadeClient for testing."""
    with patch("gaia.sd.mixin.LemonadeClient") as MockClient:
        mock_client = MagicMock()
        MockClient.return_value = mock_client
        mock_client.base_url = "http://localhost:13305/api/v1"

        # Mock SD_MODEL_DEFAULTS class attribute
        MockClient.SD_MODEL_DEFAULTS = {
            "SD-1.5": {"steps": 20, "cfg_scale": 7.5, "size": "512x512"},
            "SD-Turbo": {"steps": 4, "cfg_scale": 1.0, "size": "512x512"},
            "SDXL-Base-1.0": {"steps": 20, "cfg_scale": 7.5, "size": "1024x1024"},
            "SDXL-Turbo": {"steps": 4, "cfg_scale": 1.0, "size": "512x512"},
        }

        yield mock_client


class TestSDToolsMixinInit:
    """Test SDToolsMixin initialization."""

    def test_init_sd_creates_output_directory(self, tmp_path, mock_lemonade_client):
        """Test that init_sd creates the output directory."""
        mixin = SDToolsMixin()
        output_dir = tmp_path / "sd_images"

        mixin.init_sd(output_dir=str(output_dir))

        assert output_dir.exists()
        assert mixin.sd_output_dir == output_dir.resolve()

    def test_init_sd_sets_defaults(self, mock_lemonade_client):
        """Test that init_sd sets default values correctly."""
        mixin = SDToolsMixin()
        mixin.init_sd()

        assert (
            mixin.sd_default_model == "SDXL-Turbo"
        )  # Default is SDXL-Turbo (better quality)
        assert mixin.sd_default_size is None  # Auto-selected per model
        assert mixin.sd_default_steps is None  # Auto-selected per model

    def test_init_sd_custom_config(self, tmp_path, mock_lemonade_client):
        """Test init_sd with custom configuration."""
        mixin = SDToolsMixin()
        mixin.init_sd(
            output_dir=str(tmp_path),
            default_model="SD-Turbo",
            default_size="512x512",
            default_steps=8,
        )

        assert mixin.sd_default_model == "SD-Turbo"  # Custom model we passed
        assert mixin.sd_default_size == "512x512"
        assert mixin.sd_default_steps == 8

    def test_init_sd_output_dir_is_absolute(self, tmp_path, mock_lemonade_client):
        """Test that sd_output_dir is always stored as an absolute path."""
        mixin = SDToolsMixin()
        output_dir = tmp_path / "sd_images"
        mixin.init_sd(output_dir=str(output_dir))

        assert mixin.sd_output_dir.is_absolute()

    def test_generations_list_is_instance_level(self, mock_lemonade_client):
        """Test that sd_generations is instance-level, not shared."""
        mixin1 = SDToolsMixin()
        mixin2 = SDToolsMixin()

        mixin1.init_sd()
        mixin2.init_sd()

        # Add to one instance
        mixin1.sd_generations.append({"test": "data"})

        # Other instance should be empty
        assert len(mixin1.sd_generations) == 1
        assert len(mixin2.sd_generations) == 0


class TestSDToolsMixinValidation:
    """Test SDToolsMixin parameter validation."""

    def test_validate_invalid_model(self, mock_lemonade_client):
        """Test that invalid model returns error."""
        mixin = SDToolsMixin()
        mixin.init_sd()

        result = mixin._generate_image("test prompt", model="InvalidModel")

        assert result["status"] == "error"
        assert "Invalid model" in result["error"]

    def test_validate_invalid_size(self, mock_lemonade_client):
        """Test that invalid size returns error."""
        mixin = SDToolsMixin()
        mixin.init_sd()

        result = mixin._generate_image("test prompt", size="999x999")

        assert result["status"] == "error"
        assert "Invalid size" in result["error"]

    def test_valid_models(self):
        """Test that valid models are accepted."""
        assert "SD-Turbo" in SDToolsMixin.SD_MODELS
        assert "SDXL-Turbo" in SDToolsMixin.SD_MODELS

    def test_valid_sizes(self):
        """Test that valid sizes are defined."""
        assert "512x512" in SDToolsMixin.SD_SIZES
        assert "768x768" in SDToolsMixin.SD_SIZES
        assert "1024x1024" in SDToolsMixin.SD_SIZES


class TestSDToolsMixinGeneration:
    """Test SDToolsMixin image generation."""

    def test_generate_image_success(self, tmp_path, mock_lemonade_client):
        """Test successful image generation."""
        # Mock response with base64 PNG
        fake_png = _png_b64()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": fake_png}]
        }
        mock_lemonade_client.load_model.return_value = {"status": "success"}

        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("a test image")

        assert result["status"] == "success"
        assert Path(result["image_path"]).exists()
        assert result["model"] == "SDXL-Turbo"  # Default model
        assert result["size"] == "512x512"  # Auto-selected for SDXL-Turbo
        assert "generation_time_s" in result

    def test_generate_image_tracks_history(self, tmp_path, mock_lemonade_client):
        """Test that successful generation is tracked in history."""
        fake_png = _png_b64()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": fake_png}]
        }
        mock_lemonade_client.load_model.return_value = {"status": "success"}

        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        assert len(mixin.sd_generations) == 0

        mixin._generate_image("first image")
        assert len(mixin.sd_generations) == 1

        mixin._generate_image("second image")
        assert len(mixin.sd_generations) == 2

    def test_generate_image_connection_error(self, mock_lemonade_client):
        """Test handling of connection errors."""
        from gaia.llm.lemonade_client import LemonadeClientError

        mock_lemonade_client.load_model.side_effect = LemonadeClientError(
            "Connection refused"
        )

        mixin = SDToolsMixin()
        mixin.init_sd()

        result = mixin._generate_image("test prompt")

        assert result["status"] == "error"
        assert "Connection" in result["error"] or "connect" in result["error"].lower()

    def test_generate_image_with_seed(self, tmp_path, mock_lemonade_client):
        """Test generation with seed parameter."""
        fake_png = _png_b64()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": fake_png}]
        }
        mock_lemonade_client.load_model.return_value = {"status": "success"}

        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("test", seed=42)

        assert result["status"] == "success"
        assert result["seed"] == 42

        # Verify seed was passed in request
        call_kwargs = mock_lemonade_client.generate_image.call_args[1]
        assert call_kwargs["seed"] == 42

    def test_generate_image_returns_absolute_path(self, tmp_path, mock_lemonade_client):
        """Test that generated image path is absolute."""
        fake_png = _png_b64()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": fake_png}]
        }
        mock_lemonade_client.load_model.return_value = {"status": "success"}

        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("a test image")

        assert result["status"] == "success"
        assert Path(result["image_path"]).is_absolute()

    def test_load_model_called_before_generation(self, tmp_path, mock_lemonade_client):
        """Test that load_model is called before image generation."""
        fake_png = _png_b64()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": fake_png}]
        }
        mock_lemonade_client.load_model.return_value = {"status": "success"}

        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        mixin._generate_image("test prompt")

        # Verify load_model was called with the model name
        mock_lemonade_client.load_model.assert_called()
        call_args = mock_lemonade_client.load_model.call_args
        assert call_args[0][0] == "SDXL-Turbo"  # Default model
        assert call_args.kwargs["auto_download"] is True

    def test_success_names_the_saved_file(self, tmp_path, mock_lemonade_client):
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("a red fox")

        assert result["display_message"] == f"Saved {result['image_path']}"
        Image.open(result["image_path"]).verify()


class TestSDToolsMixinRejectsNonImages:
    """Success means a real picture is on disk, whatever the server said."""

    @pytest.mark.parametrize(
        "response, reason",
        [
            ({}, "no image data"),
            ({"data": []}, "no image data"),
            ({"data": [{"url": "http://x/1.png"}]}, "empty image"),
            ({"data": [{"b64_json": ""}]}, "empty image"),
            ({"data": [{"b64_json": "not base64!"}]}, "not valid base64"),
            (
                {
                    "data": [
                        {
                            "b64_json": base64.b64encode(
                                b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
                            ).decode()
                        }
                    ]
                },
                "not a readable image",
            ),
            ({"data": [{"b64_json": _png_b64(((0, 0, 0),))}]}, "single flat colour"),
            (
                {"data": [{"b64_json": base64.b64encode(_png_bytes()[:-30]).decode()}]},
                "not a readable image",
            ),
        ],
        ids=[
            "no-data",
            "empty-list",
            "url-only",
            "empty",
            "bad-b64",
            "corrupt",
            "black",
            "truncated",
        ],
    )
    def test_bad_payload_is_an_error_and_writes_nothing(
        self, tmp_path, mock_lemonade_client, response, reason
    ):
        mock_lemonade_client.generate_image.return_value = response
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("a slide about agentic AI")

        assert result["status"] == "error"
        assert reason in result["error"]
        assert "SDXL-Turbo" in result["error"]
        assert list(tmp_path.iterdir()) == []
        assert mixin.sd_generations == []

    def test_an_oversized_image_is_an_error_not_a_crash(
        self, tmp_path, mock_lemonade_client, monkeypatch
    ):
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        result = mixin._generate_image("a red fox")

        assert result["status"] == "error"
        assert "not a readable image" in result["error"]
        assert list(tmp_path.iterdir()) == []

    def test_file_missing_after_save_is_an_error(self, tmp_path, mock_lemonade_client):
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))
        ghost = tmp_path / "never_written.png"

        with patch.object(mixin, "_save_image", return_value=ghost):
            result = mixin._generate_image("a red fox")

        assert result == {
            "status": "error",
            "error": f"SDXL-Turbo image was not written to {ghost}",
        }


class TestSDToolsMixinSaveImage:
    """Test SDToolsMixin image saving."""

    def test_save_image_creates_file(self, tmp_path, mock_lemonade_client):
        """Test that _save_image creates a file."""
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        image_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        path = mixin._save_image("test prompt", image_bytes, "SD-Turbo")

        assert path.exists()
        assert path.suffix == ".png"
        assert "test_prompt" in path.stem
        assert "SD-Turbo" in path.stem

    def test_save_image_sanitizes_filename(self, tmp_path, mock_lemonade_client):
        """Test that special characters are removed from filename."""
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        image_bytes = b"\x89PNG\r\n\x1a\n"
        path = mixin._save_image(
            "test/prompt:with<special>chars", image_bytes, "SD-Turbo"
        )

        assert path.exists()
        # Should not contain special characters
        assert "/" not in path.stem
        assert ":" not in path.stem
        assert "<" not in path.stem


class TestSDOutputLocation:
    """Images land under the GAIA config dir and never overwrite each other."""

    def test_default_output_dir_is_under_gaia_config_dir(
        self, tmp_path, monkeypatch, mock_lemonade_client
    ):
        from gaia import config

        monkeypatch.setattr(config, "GAIA_CONFIG_DIR", tmp_path)
        mixin = SDToolsMixin()
        mixin.init_sd()

        assert mixin.sd_output_dir == tmp_path / "cache" / "sd" / "images"
        assert mixin.sd_output_dir.is_dir()

    def test_same_prompt_twice_keeps_both_images(self, tmp_path, mock_lemonade_client):
        mixin = SDToolsMixin()
        mixin.init_sd(output_dir=str(tmp_path))

        first = mixin._save_image("a red fox", b"one", "SDXL-Turbo")
        second = mixin._save_image("a red fox", b"two", "SDXL-Turbo")

        assert first != second
        assert first.read_bytes() == b"one"
        assert second.read_bytes() == b"two"


class TestSDOutputPath:
    """generate_image saves a user copy when output_path is given."""

    def test_relative_output_path_saves_copy_in_working_directory(
        self, tmp_path, mock_lemonade_client
    ):
        cache_dir = tmp_path / "cache"
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        png = _png_bytes()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": base64.b64encode(png).decode()}]
        }
        mixin = SDToolsMixin()
        mixin.working_directory = str(workspace)
        mixin.init_sd(output_dir=str(cache_dir))

        result = mixin._generate_image("a red apple", output_path="apple.png")

        expected = (workspace / "apple.png").resolve()
        assert result["status"] == "success"
        assert result["saved_to"] == str(expected)
        assert Path(result["image_path"]).parent == cache_dir.resolve()
        assert Path(result["image_path"]).read_bytes() == png
        assert expected.read_bytes() == png
        assert result["display_message"] == f"Saved {expected}"
        assert mixin.sd_generations[-1]["saved_to"] == str(expected)

    @pytest.mark.parametrize("output_arg", ["out/", "gallery"])
    def test_folder_output_path_uses_generated_filename(
        self, tmp_path, mock_lemonade_client, output_arg
    ):
        cache_dir = tmp_path / "cache"
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        png = _png_bytes()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": base64.b64encode(png).decode()}]
        }
        mixin = SDToolsMixin()
        mixin.working_directory = str(workspace)
        mixin.init_sd(output_dir=str(cache_dir))

        result = mixin._generate_image("a red apple", output_path=output_arg)

        cache_file = Path(result["image_path"])
        expected_dir = (workspace / output_arg.rstrip("/")).resolve()
        expected = expected_dir / cache_file.name
        assert result["status"] == "success"
        assert result["saved_to"] == str(expected)
        assert expected.read_bytes() == png

    @pytest.mark.parametrize(
        "bad_output",
        ["apple.jpg", "   ", "bad\x00.png"],
    )
    def test_invalid_output_path_fails_before_generation(
        self, tmp_path, mock_lemonade_client, bad_output
    ):
        mixin = SDToolsMixin()
        mixin.working_directory = str(tmp_path)
        mixin.init_sd(output_dir=str(tmp_path / "cache"))

        result = mixin._generate_image("a red apple", output_path=bad_output)

        assert result["status"] == "error"
        mock_lemonade_client.load_model.assert_not_called()
        mock_lemonade_client.generate_image.assert_not_called()

    def test_path_validator_blocks_outside_output_path_before_generation(
        self, tmp_path, mock_lemonade_client
    ):
        from gaia.security import PathValidator

        workspace = tmp_path / "workspace"
        outside = tmp_path / "outside"
        workspace.mkdir()
        outside.mkdir()
        mixin = SDToolsMixin()
        mixin.working_directory = str(workspace)
        mixin.path_validator = PathValidator(allowed_paths=[str(workspace)])
        mixin.init_sd(output_dir=str(tmp_path / "cache"))

        denied = mixin._generate_image(
            "a red apple", output_path=str(outside / "apple.png")
        )
        assert denied["status"] == "error"
        mock_lemonade_client.load_model.assert_not_called()
        mock_lemonade_client.generate_image.assert_not_called()

        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }
        ok = mixin._generate_image("a red apple", output_path="apple.png")
        assert ok["status"] == "success"
        assert Path(ok["saved_to"]).is_file()

    def test_folder_output_validates_final_saved_to_before_copy(
        self, tmp_path, mock_lemonade_client
    ):
        from gaia.security import PathValidator

        cache_dir = tmp_path / "cache"
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        out_dir = workspace / "out"
        out_dir.mkdir()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }

        class RejectFinalTargetValidator(PathValidator):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.checked_paths = []

            def validate_write(self, path, content_size=0):
                self.checked_paths.append(Path(path))
                if Path(path).name != "image.png":
                    return False, f"Blocked target {path}"
                return super().validate_write(path, content_size=content_size)

        mixin = SDToolsMixin()
        mixin.working_directory = str(workspace)
        validator = RejectFinalTargetValidator(allowed_paths=[str(workspace)])
        mixin.path_validator = validator
        mixin.init_sd(output_dir=str(cache_dir))

        result = mixin._generate_image("a red apple", output_path="out/")

        assert result["status"] == "error"
        assert "Blocked target" in result["error"]
        assert "kept_at" in result
        kept = Path(result["kept_at"])
        assert kept.is_file()
        expected_final = (out_dir / kept.name).resolve()
        assert validator.checked_paths == [
            (out_dir / "image.png").resolve(),
            expected_final,
        ]
        assert not expected_final.exists()

    def test_copy_failure_returns_error_with_kept_at(
        self, tmp_path, mock_lemonade_client
    ):
        cache_dir = tmp_path / "cache"
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        mock_lemonade_client.generate_image.return_value = {
            "data": [{"b64_json": _png_b64()}]
        }
        mixin = SDToolsMixin()
        mixin.working_directory = str(workspace)
        mixin.init_sd(output_dir=str(cache_dir))

        with patch("shutil.copyfile", side_effect=OSError("disk full")):
            result = mixin._generate_image("a red apple", output_path="apple.png")

        assert result["status"] == "error"
        assert "kept_at" in result
        assert Path(result["kept_at"]).is_file()
        assert not (workspace / "apple.png").exists()

    def test_registered_tool_accepts_output_path_and_records_direct_save(
        self, tmp_path, mock_lemonade_client
    ):
        from gaia.agents.base import tools as tool_registry
        from gaia.agents.base.completion import CompletionEvidence

        saved_registry = dict(tool_registry._TOOL_REGISTRY)
        try:
            cache_dir = tmp_path / "cache"
            workspace = tmp_path / "workspace"
            workspace.mkdir()
            mock_lemonade_client.generate_image.return_value = {
                "data": [{"b64_json": _png_b64()}]
            }
            mixin = SDToolsMixin()
            mixin.working_directory = str(workspace)
            mixin.init_sd(output_dir=str(cache_dir))

            result = tool_registry._TOOL_REGISTRY["generate_image"]["function"](
                prompt="a red apple",
                output_path="apple.png",
            )
            assert result["status"] == "success"
            assert Path(result["saved_to"]) == (workspace / "apple.png").resolve()

            ledger = CompletionEvidence("save it as apple.png", str(workspace))
            ledger.record(
                "generate_image",
                {"prompt": "a red apple", "output_path": "apple.png"},
                result,
                True,
            )
            evidence = ledger.files[ledger.key(result["saved_to"])]
            assert evidence.direct is True
        finally:
            tool_registry._TOOL_REGISTRY.clear()
            tool_registry._TOOL_REGISTRY.update(saved_registry)


def test_a_zero_history_limit_returns_no_generations(mock_lemonade_client):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    saved = dict(_TOOL_REGISTRY)
    try:
        mixin = SDToolsMixin()
        mixin.init_sd()
        mixin.sd_generations.extend([{"n": 1}, {"n": 2}, {"n": 3}])
        history = _TOOL_REGISTRY["get_generation_history"]["function"]

        assert history(limit=0)["generations"] == []
        assert history(limit=2)["generations"] == [{"n": 2}, {"n": 3}]
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)
