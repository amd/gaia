# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp's and the terminal UI's model tables are generated from MODELS.

gaiacpp sends a model native tool calls only when its table says the model
takes them. The table was once a hand copy that lagged MODELS by seven entries,
GAIA's default large model among them, so those models silently got the weaker
text protocol. ``util/gen_model_tables.py`` now writes it, and this fails when
the committed files are not what it writes.
"""

import dataclasses
import json
import sys
from pathlib import Path

import pytest

from gaia.llm import lemonade_client as lc
from gaia.llm.lemonade_client import MODELS

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import gen_model_tables as gen  # noqa: E402  pylint: disable=wrong-import-position

REGISTRY = REPO_ROOT / "cpp" / "src" / "model_registry.cpp"


def test_the_committed_tables_are_what_the_generator_writes(capsys):
    assert (
        gen.run_check() == 0
    ), f"{capsys.readouterr().out}\nRun `{gen.FIX_COMMAND}` and commit the result."


def test_the_cpp_registry_reads_the_generated_rows():
    text = REGISTRY.read_text(encoding="utf-8")
    assert f'#include "{gen.CPP_DATA.name}"' in text
    # A default model named in the hand-written file is a copy the generator can't see.
    twinned = json.loads(
        (REPO_ROOT / "src" / "gaia" / "harness_modes.json").read_text(encoding="utf-8")
    )["text_twins"]["models"]
    for model_id in set(lc.DEFAULT_MODEL_LADDER) - set(twinned):
        assert f'"{model_id}"' not in text, model_id


def _generated_copies(tmp_path, monkeypatch) -> dict:
    copies = {}
    for target, text in (
        ("CPP_DATA", gen.render_cpp()),
        ("TUI_JSON", gen.render_json()),
    ):
        path = tmp_path / getattr(gen, target).name
        path.write_bytes(text.encode("utf-8"))
        monkeypatch.setattr(gen, target, path)
        copies[target] = path
    monkeypatch.setattr(gen, "REPO_ROOT", tmp_path)
    return copies


@pytest.mark.parametrize("target", ["CPP_DATA", "TUI_JSON"])
def test_a_stale_file_fails_the_check_and_names_the_fix(
    target, tmp_path, monkeypatch, capsys
):
    copies = _generated_copies(tmp_path, monkeypatch)
    assert gen.run_check() == 0
    capsys.readouterr()
    copies[target].write_text("stale", encoding="utf-8")
    assert gen.run_check() == 1
    out = capsys.readouterr().out
    fresh = next(path for name, path in copies.items() if name != target)
    assert copies[target].name in out and fresh.name not in out
    assert gen.FIX_COMMAND in out


def test_a_missing_file_fails_the_check(tmp_path, monkeypatch):
    copies = _generated_copies(tmp_path, monkeypatch)
    copies["CPP_DATA"].unlink()
    assert gen.run_check() == 1


def test_a_crlf_checkout_is_not_stale(tmp_path, monkeypatch):
    copies = _generated_copies(tmp_path, monkeypatch)
    for path in copies.values():
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert gen.run_check() == 0


def test_every_model_is_one_generated_row():
    rows = gen.model_rows()
    ids = [row.model_id for row in rows]
    assert len(ids) == len(set(ids))
    assert set(ids) == {r.model_id for r in MODELS.values()}
    cpp = gen.render_cpp()
    for model_id in ids:
        assert f'{{"{model_id}", ' in cpp, model_id


def test_two_entries_for_one_model_id_must_agree(monkeypatch):
    first = next(iter(MODELS.values()))
    clash = dataclasses.replace(first, tool_calling=not first.tool_calling)
    monkeypatch.setitem(MODELS, "clash", clash)
    with pytest.raises(ValueError, match=first.model_id):
        gen.model_rows()


def test_gaias_default_models_take_native_tool_calls():
    rows = {row.model_id: row for row in gen.model_rows()}
    for model_id in lc.DEFAULT_MODEL_LADDER:
        assert rows[model_id].tool_calling is True, model_id


def _picker(monkeypatch, *rows):
    monkeypatch.setattr(lc, "PICKER_ROWS", tuple(rows))
    return json.loads(gen.render_json())["models"]


def test_a_local_picker_row_is_filled_in_from_its_models_entry(monkeypatch):
    flash = lc.find_model_requirement(lc.FLASH_OPTION_MODEL_NAME)
    (entry,) = _picker(monkeypatch, lc.PickerRow(flash.model_id, "a note"))
    assert entry == {
        "id": flash.model_id.removeprefix("user."),
        "register_as": flash.model_id,
        "provider": "local",
        "label": "Qwen3.8 Flash Next",
        "note": "a note",
        "size_gb": flash.size_gb,
        "checkpoint": flash.checkpoint,
        "recipe": flash.recipe,
        "mmproj": flash.mmproj,
        "vision": True,
        "reasoning": True,
        "min_ctx_size": flash.min_ctx_size,
        "kv_bytes_per_token": flash.kv_bytes_per_token,
    }


def test_a_builtin_picker_row_carries_no_registration(monkeypatch):
    # The TUI pulls a built-in by name; a checkpoint or recipe there 400s (#1655).
    (entry,) = _picker(monkeypatch, lc.PickerRow(lc.NPU_LARGE_MODEL_NAME, "a note"))
    assert not {"register_as", "checkpoint", "recipe", "mmproj", "reasoning"} & set(
        entry
    )
    assert (entry["device"], entry["option"], entry["listed_only"]) == (
        "npu",
        True,
        True,
    )


@pytest.mark.parametrize(
    "row, complaint",
    [
        (lc.PickerRow("Not-In-MODELS-GGUF", "a note", label="x"), "no MODELS entry"),
        (lc.PickerRow("Not-In-MODELS-GGUF"), "no MODELS entry"),
        (lc.PickerRow(lc.DEFAULT_MODEL_NAME), "without a note"),
        (lc.PickerRow("gemma4-it-e2b-FLM", "a note"), "no size_gb"),
        (
            lc.PickerRow("fireworks.unranked", label="x", provider="fireworks"),
            "RECOMMENDED_MODELS",
        ),
        (lc.PickerRow("amd.some-model", label="x", provider="amd"), "label or note"),
    ],
)
def test_a_picker_row_the_generator_cannot_fill_is_refused(monkeypatch, row, complaint):
    with pytest.raises(ValueError, match=complaint):
        _picker(monkeypatch, row)


THINKING_PROBES = REPO_ROOT / "cpp" / "tests" / "fixtures" / "thinking_probes.json"


def test_python_sends_the_thinking_choice_the_shared_probes_expect(monkeypatch):
    # The C++ ModelRegistryTest reads the same file, so both sides match ids alike.
    from gaia.llm import custom_models
    from gaia.llm.lemonade_client import requested_thinking

    monkeypatch.setattr(custom_models, "list_custom_models", lambda: [])
    probes = json.loads(THINKING_PROBES.read_text(encoding="utf-8"))["probes"]
    assert probes
    got = {model_id: requested_thinking(model_id) for model_id in probes}
    assert got == probes


def test_the_shared_probes_cover_every_python_thinking_model():
    probes = json.loads(THINKING_PROBES.read_text(encoding="utf-8"))["probes"]
    for r in MODELS.values():
        if r.thinking is not None:
            assert probes.get(r.model_id) is r.thinking, r.model_id
