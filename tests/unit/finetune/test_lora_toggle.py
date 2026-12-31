# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json

import pytest

from ._scripts import load

MODEL = "Qwen3.5-2B-GGUF"
BASE_ARGS = "-ngl 99 --jinja"


@pytest.fixture
def lt():
    return load("evaluate/lora_toggle.py")


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "recipe_options.json"
    opts = {f"builtin.{MODEL}": {"llamacpp_args": BASE_ARGS}, "other": {"x": 1}}
    path.write_text(json.dumps(opts), encoding="utf-8")
    return path


@pytest.fixture
def adapter(tmp_path):
    path = tmp_path / "run1" / "lora.gguf"
    path.parent.mkdir()
    path.write_bytes(b"GGUF")
    return path


def _args(path):
    return json.loads(path.read_text(encoding="utf-8"))[f"builtin.{MODEL}"][
        "llamacpp_args"
    ]


def test_on_adds_one_lora_and_is_idempotent(lt, config, adapter):
    lt.set_lora(config, MODEL, adapter)
    lt.set_lora(config, MODEL, adapter)
    assert _args(config) == f"{BASE_ARGS} --lora {adapter.resolve().as_posix()}"


def test_on_replaces_a_previous_adapter(lt, config, adapter, tmp_path):
    other = tmp_path / "other.gguf"
    other.write_bytes(b"GGUF")
    lt.set_lora(config, MODEL, other)
    lt.set_lora(config, MODEL, adapter)
    assert _args(config).count("--lora") == 1
    assert _args(config).endswith(adapter.resolve().as_posix())


def test_off_restores_the_base_args_and_is_idempotent(lt, config, adapter):
    lt.set_lora(config, MODEL, adapter)
    lt.set_lora(config, MODEL, None)
    lt.set_lora(config, MODEL, None)
    assert _args(config) == BASE_ARGS
    assert json.loads(config.read_text(encoding="utf-8"))["other"] == {"x": 1}


def test_missing_adapter_errors_and_leaves_config_alone(lt, config, tmp_path):
    before = config.read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="adapter not found"):
        lt.set_lora(config, MODEL, tmp_path / "nope.gguf")
    assert config.read_text(encoding="utf-8") == before


def test_unknown_model_errors(lt, config, adapter):
    with pytest.raises(SystemExit, match="builtin.Other-GGUF is not in"):
        lt.set_lora(config, "Other-GGUF", adapter)


def test_load_body_carries_the_current_args(lt, config, adapter):
    lt.set_lora(config, MODEL, adapter)
    body = lt.load_body(config, MODEL, 32768)
    assert body == {
        "model_name": MODEL,
        "ctx_size": 32768,
        "llamacpp_args": _args(config),
    }


def test_config_comes_from_ft_lemond_dir_or_errors(lt, monkeypatch, tmp_path):
    monkeypatch.delenv("FT_LEMOND_DIR", raising=False)
    with pytest.raises(SystemExit, match="FT_LEMOND_DIR"):
        lt.resolve_config(None)
    monkeypatch.setenv("FT_LEMOND_DIR", str(tmp_path))
    assert lt.resolve_config(None) == tmp_path / "config" / "recipe_options.json"


def test_cli_off_prints_the_args(lt, config, adapter, capsys):
    lt.main(["--config", str(config), "--model", MODEL, "on", str(adapter)])
    lt.main(["--config", str(config), "--model", MODEL, "off"])
    assert capsys.readouterr().out.splitlines()[-1] == BASE_ARGS
