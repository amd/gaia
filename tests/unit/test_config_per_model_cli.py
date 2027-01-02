# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tests for `gaia config get|set thinking_levels.<model>` and `context_sizes.<model>` (#12160)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia import config as config_mod
from gaia.cli import _parse_context_size_arg, handle_config_command
from gaia.llm.lemonade_client import (
    LARGE_DEFAULT_MODEL_NAME,
    LemonadeClient,
    LemonadeClientError,
)


def _run(action: str, key: str, config_file, value: str | None = None) -> None:
    handle_config_command(
        SimpleNamespace(
            config=str(config_file),
            config_action=action,
            key=key,
            value=value,
        )
    )


def _read(config_file) -> dict:
    return json.loads(config_file.read_text(encoding="utf-8"))


def _halo_system_info(ram_gb: int = 128) -> dict:
    return {
        "devices": {
            "amd_igpu": {
                "available": True,
                "name": "AMD Radeon Graphics",
                "vram_gb": ram_gb,
            }
        }
    }


# ── thinking_levels.<model> ──────────────────────────────────────────────


def test_thinking_level_set_get_and_reset_respects_config_path(tmp_path, capsys):
    config_file = tmp_path / "custom.json"
    config_file.write_text(
        json.dumps(
            {
                "default_model": "Other-GGUF",
                "thinking_levels": {"Other-GGUF": "low"},
            }
        ),
        encoding="utf-8",
    )

    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "HIGH")
    out = capsys.readouterr().out
    assert f"Set thinking_levels.{LARGE_DEFAULT_MODEL_NAME} = high" in out
    assert f"Saved to {config_file}" in out
    assert "Applies from the next message." in out
    assert _read(config_file) == {
        "default_model": "Other-GGUF",
        "thinking_levels": {"Other-GGUF": "low", LARGE_DEFAULT_MODEL_NAME: "high"},
    }

    # Dotted `user.` prefix matches the same saved entry.
    _run("get", f"thinking_levels.user.{LARGE_DEFAULT_MODEL_NAME}", config_file)
    assert capsys.readouterr().out.strip() == "high"

    # Resetting removes only that model's entry and preserves unrelated keys.
    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "auto")
    out = capsys.readouterr().out
    assert f"Reset thinking_levels.{LARGE_DEFAULT_MODEL_NAME}" in out
    assert _read(config_file) == {
        "default_model": "Other-GGUF",
        "thinking_levels": {"Other-GGUF": "low"},
    }

    # Unset entry prints an empty line.
    _run("get", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file)
    assert capsys.readouterr().out == "\n"


def test_thinking_level_refuses_invalid_level_cloud_model_and_empty_model(
    tmp_path, capsys
):
    config_file = tmp_path / "config.json"

    with pytest.raises(SystemExit) as exc:
        _run(
            "set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "medium"
        )
    assert exc.value.code == 1
    assert "Choose one of:" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        _run("set", "thinking_levels.", config_file, "low")
    assert exc.value.code == 1
    assert "Missing model id" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        _run("set", "thinking_levels.user.", config_file, "low")
    assert exc.value.code == 1
    assert "Missing model id" in capsys.readouterr().err

    for cloud_id in (
        "fireworks.deepseek-v4p1-flash-1214",
        "Fireworks.deepseek-v4p1-flash-1214",
        "user.fireworks.deepseek-v4p1-flash-1214",
    ):
        with pytest.raises(SystemExit) as exc:
            _run("set", f"thinking_levels.{cloud_id}", config_file, "low")
        assert exc.value.code == 1
        assert "Cloud models" in capsys.readouterr().err
    assert not config_file.exists()


def test_thinking_level_reset_works_for_unknown_or_stale_model(tmp_path, capsys):
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps({"thinking_levels": {"Retired-GGUF": "high"}}), encoding="utf-8"
    )
    _run("set", "thinking_levels.Retired-GGUF", config_file, "default")
    assert "Reset thinking_levels.Retired-GGUF" in capsys.readouterr().out
    assert "thinking_levels" not in _read(config_file)


# ── context_sizes.<model> ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("131072", 131072),
        ("  131,072  ", 131072),
        ("128K", 131072),
        ("128k", 131072),
        ("1M", 1048576),
        ("0", None),
        ("0K", None),
        ("0M", None),
        ("auto", None),
        ("Automatic", None),
        ("default", None),
        ("none", None),
        ("", None),
    ],
)
def test_parse_context_size_arg_valid(raw, expected):
    assert _parse_context_size_arg(raw, "m") == expected


@pytest.mark.parametrize(
    "raw",
    [
        "-1",
        "abc",
        "12.5k",
        "128G",
        "1e5",
        ",",
        ",,",
        "1,2",
        "1,,000",
        "١٢٨k",
        "9" * 5000,
    ],
)
def test_parse_context_size_arg_invalid(raw):
    with pytest.raises(config_mod.GaiaConfigError, match="context_sizes.m"):
        _parse_context_size_arg(raw, "m")


def test_context_size_set_get_and_offline_reset(tmp_path, capsys):
    config_file = tmp_path / "custom.json"
    config_file.write_text(json.dumps({"tui_only": True}), encoding="utf-8")

    with patch.object(
        LemonadeClient, "get_system_info", return_value=_halo_system_info(128)
    ):
        _run("set", f"context_sizes.{LARGE_DEFAULT_MODEL_NAME}", config_file, "128K")

    out = capsys.readouterr().out
    assert f"Set context_sizes.{LARGE_DEFAULT_MODEL_NAME} = 131072 (128K)" in out
    assert f"Saved to {config_file}" in out
    assert "next time the model loads" in out
    assert _read(config_file) == {
        "tui_only": True,
        "context_sizes": {LARGE_DEFAULT_MODEL_NAME: 131072},
    }

    _run("get", f"context_sizes.user.{LARGE_DEFAULT_MODEL_NAME}", config_file)
    assert capsys.readouterr().out.strip() == "131072"

    # Reset works offline even when Lemonade cannot be reached.
    with patch.object(
        LemonadeClient,
        "get_system_info",
        side_effect=AssertionError("reset must not contact Lemonade"),
    ):
        _run("set", f"context_sizes.{LARGE_DEFAULT_MODEL_NAME}", config_file, "auto")
    assert f"Reset context_sizes.{LARGE_DEFAULT_MODEL_NAME}" in capsys.readouterr().out
    assert _read(config_file) == {"tui_only": True}


def test_context_size_unregistered_model_reads_catalog_and_rejects_cloud(
    tmp_path, capsys
):
    config_file = tmp_path / "config.json"

    with (
        patch.object(
            LemonadeClient, "get_system_info", return_value=_halo_system_info(128)
        ),
        patch.object(
            LemonadeClient,
            "list_models",
            return_value={
                "data": [
                    {"id": "user.Custom.Model-GGUF", "max_context_window": 65536},
                    {"id": "user.NonPower-GGUF", "max_context_window": 100000},
                    {"id": "user.NoWindow-GGUF"},
                    {"id": "vendor.Cloud-Model", "recipe": "cloud", "labels": []},
                ]
            },
        ),
    ):
        _run("set", "context_sizes.user.Custom.Model-GGUF", config_file, "64K")
        assert _read(config_file) == {
            "context_sizes": {"user.Custom.Model-GGUF": 65536}
        }

        _run("set", "context_sizes.user.NonPower-GGUF", config_file, "100000")
        assert " = 100000\n" in capsys.readouterr().out
        assert _read(config_file)["context_sizes"]["user.NonPower-GGUF"] == 100000

        with pytest.raises(SystemExit) as exc:
            _run("set", "context_sizes.user.NoWindow-GGUF", config_file, "64K")
        assert exc.value.code == 1
        assert "automatic size" in capsys.readouterr().err

        with pytest.raises(SystemExit) as exc:
            _run("set", "context_sizes.vendor.Cloud-Model", config_file, "64K")
        assert exc.value.code == 1
        assert "Cloud models" in capsys.readouterr().err


def test_context_size_non_whole_k_error_lists_exact_accepted_values(tmp_path, capsys):
    config_file = tmp_path / "config.json"

    with (
        patch.object(
            LemonadeClient, "get_system_info", return_value=_halo_system_info(128)
        ),
        patch.object(
            LemonadeClient,
            "list_models",
            return_value={
                "data": [{"id": "user.OddWindow-GGUF", "max_context_window": 100000}]
            },
        ),
    ):
        with pytest.raises(SystemExit) as exc:
            _run("set", "context_sizes.user.OddWindow-GGUF", config_file, "65537")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "65537 is not offered" in err
        assert "Choose one of: 32K, 64K, 100000." in err

        # Every size named in the error must succeed when typed back.
        offered = err.split("Choose one of: ", 1)[1].split(".", 1)[0].split(", ")
        for choice in offered:
            _run("set", "context_sizes.user.OddWindow-GGUF", config_file, choice)
            capsys.readouterr()
        assert _read(config_file)["context_sizes"]["user.OddWindow-GGUF"] == 100000


def test_context_size_fails_loudly_when_lemonade_unreachable_or_size_rejected(
    tmp_path, capsys
):
    from gaia.llm.lemonade_client import LemonadeAuthError

    config_file = tmp_path / "config.json"

    refused_err = LemonadeClientError("Connection refused")
    refused_err.__cause__ = ConnectionRefusedError("Connection refused")
    with (
        patch.object(
            LemonadeClient,
            "get_system_info",
            side_effect=refused_err,
        ),
        patch(
            "gaia.llm.lemonade_launcher.describe_start_hint",
            return_value=SimpleNamespace(
                instruction="Start it with `gaia daemon start`."
            ),
        ),
    ):
        with pytest.raises(SystemExit) as exc:
            _run("set", f"context_sizes.{LARGE_DEFAULT_MODEL_NAME}", config_file, "64K")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "gaia daemon start" in err
        assert f"context_sizes.{LARGE_DEFAULT_MODEL_NAME} auto" in err

    with patch.object(
        LemonadeClient,
        "get_system_info",
        side_effect=LemonadeAuthError("401 Unauthorized: invalid API key"),
    ):
        with pytest.raises(SystemExit) as exc:
            _run("set", f"context_sizes.{LARGE_DEFAULT_MODEL_NAME}", config_file, "64K")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "401 Unauthorized" in err
        assert "Fix that and try again" in err
        assert "Start" not in err
        assert f"context_sizes.{LARGE_DEFAULT_MODEL_NAME} auto" in err

    with patch.object(
        LemonadeClient, "get_system_info", return_value=_halo_system_info(32)
    ):
        with pytest.raises(SystemExit) as exc:
            _run(
                "set", f"context_sizes.{LARGE_DEFAULT_MODEL_NAME}", config_file, "256K"
            )
        assert exc.value.code == 1
        assert "not offered" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        _run("set", "context_sizes.", config_file, "64K")
    assert exc.value.code == 1
    assert "Missing model id" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        _run("set", "context_sizes.user.", config_file, "64K")
    assert exc.value.code == 1
    assert "Missing model id" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        _run(
            "set",
            "context_sizes.fireworks.deepseek-v4p1-flash-1214",
            config_file,
            "64K",
        )
    assert exc.value.code == 1
    assert "Cloud models" in capsys.readouterr().err

    assert not config_file.exists()


def test_missing_parent_dir_and_corrupt_config_handling(tmp_path, capsys):
    nested = tmp_path / "new" / "dir" / "config.json"
    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", nested, "low")
    assert _read(nested) == {"thinking_levels": {LARGE_DEFAULT_MODEL_NAME: "low"}}

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", corrupt, "auto")
    assert exc.value.code == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert corrupt.read_text(encoding="utf-8") == "{not json"


def test_bare_set_points_to_dotted_cli_and_settings():
    cfg = config_mod.GaiaConfig()
    with pytest.raises(config_mod.GaiaConfigError) as exc:
        cfg.set("thinking_levels", "low")
    assert "thinking_levels.<model>" in str(exc.value)
    assert "Settings › Models" in str(exc.value)

    with pytest.raises(config_mod.GaiaConfigError) as exc:
        cfg.set("context_sizes", "{}")
    assert "context_sizes.<model>" in str(exc.value)
    assert "Settings › Models" in str(exc.value)

    with pytest.raises(config_mod.GaiaConfigError, match="Missing model id"):
        cfg.get("thinking_levels.")
    with pytest.raises(config_mod.GaiaConfigError, match="Missing model id"):
        cfg.get("thinking_levels.user.")
    with pytest.raises(config_mod.GaiaConfigError, match="Missing model id"):
        cfg.get("context_sizes.   ")
    with pytest.raises(config_mod.GaiaConfigError, match="Unknown config key"):
        cfg.get("nope.bar")


def test_per_model_config_keeps_default_arg_arity_when_path_is_none(monkeypatch):
    from gaia.llm.per_model_config import per_model_value, set_per_model_value

    seen = {}
    monkeypatch.setattr(
        config_mod.GaiaConfig,
        "load",
        lambda: config_mod.GaiaConfig(thinking_levels={"m": "high"}),
    )
    monkeypatch.setattr(
        config_mod.GaiaConfig,
        "edit_doc",
        lambda fn: fn(seen),
    )

    assert per_model_value("thinking_levels", "m") == "high"
    set_per_model_value("thinking_levels", "m", "low")
    assert seen == {"thinking_levels": {"m": "low"}}


@pytest.mark.parametrize(
    "prior_thinking",
    [
        {"enable_thinking": True},
        {"reasoning_effort": "high"},
    ],
)
def test_thinking_level_set_clears_chat_sampling_thinking_but_keeps_sampling(
    tmp_path, prior_thinking
):
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "chat_sampling": {
                    f"user.{LARGE_DEFAULT_MODEL_NAME}": {
                        "temperature": 0.6,
                        "top_k": 40,
                        **prior_thinking,
                    },
                    "Other-GGUF": {"enable_thinking": False},
                }
            }
        ),
        encoding="utf-8",
    )

    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "high")

    assert _read(config_file) == {
        "thinking_levels": {LARGE_DEFAULT_MODEL_NAME: "high"},
        "chat_sampling": {
            LARGE_DEFAULT_MODEL_NAME: {"temperature": 0.6, "top_k": 40},
            "Other-GGUF": {"enable_thinking": False},
        },
    }


@pytest.mark.parametrize(
    "prior_thinking",
    [
        {"enable_thinking": False},
        {"reasoning_effort": "medium"},
    ],
)
def test_thinking_level_auto_clears_chat_sampling_thinking_and_keeps_sampling(
    tmp_path, prior_thinking
):
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "thinking_levels": {LARGE_DEFAULT_MODEL_NAME: "low"},
                "chat_sampling": {
                    LARGE_DEFAULT_MODEL_NAME: {
                        "temperature": 0.3,
                        **prior_thinking,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "auto")

    assert _read(config_file) == {
        "chat_sampling": {
            LARGE_DEFAULT_MODEL_NAME: {"temperature": 0.3},
        }
    }


def test_thinking_level_auto_drops_chat_sampling_when_only_thinking_was_saved(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "chat_sampling": {
                    LARGE_DEFAULT_MODEL_NAME: {"enable_thinking": True},
                }
            }
        ),
        encoding="utf-8",
    )

    _run("set", f"thinking_levels.{LARGE_DEFAULT_MODEL_NAME}", config_file, "auto")

    assert _read(config_file) == {}


def test_save_chat_choice_keeps_default_arg_arity_when_path_is_none(monkeypatch):
    from gaia.llm.chat_sampling import save_chat_choice

    seen = {
        "chat_sampling": {
            LARGE_DEFAULT_MODEL_NAME: {
                "temperature": 0.7,
                "enable_thinking": True,
            }
        }
    }
    monkeypatch.setattr(config_mod.GaiaConfig, "edit_doc", lambda fn: fn(seen))

    save_chat_choice(
        LARGE_DEFAULT_MODEL_NAME,
        sampling=None,
        level="low",
        native=False,
    )
    assert seen == {
        "thinking_levels": {LARGE_DEFAULT_MODEL_NAME: "low"},
        "chat_sampling": {LARGE_DEFAULT_MODEL_NAME: {"temperature": 0.7}},
    }
