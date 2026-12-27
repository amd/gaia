# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Harness modes: which parts of the agent run, from one table both apps read."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

from gaia import harness_modes as hm
from gaia.config import GaiaConfig, GaiaConfigError

_ROOT = Path(__file__).resolve().parents[2]
_PY_TABLE = _ROOT / "src" / "gaia" / "harness_modes.json"


def _sync_script():
    path = _ROOT / "util" / "sync_harness_modes.py"
    spec = importlib.util.spec_from_file_location("sync_harness_modes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_tui_and_gaiacpp_read_the_same_table():
    for path, text in _sync_script().copies().items():
        assert (
            path.read_text(encoding="utf-8") == text
        ), f"{path.name} is stale: run util/sync_harness_modes.py"


def test_the_tables_rows_name_real_sizes_parts_and_reasons():
    for row in hm.AUTO_ROWS:
        assert row.size in hm.MODES and set(row.plus) <= set(hm.PARTS), row
        assert set(row.models or ()) <= set(hm.MODELS), row
    for model, record in hm.MODELS.items():
        assert set(record.measured) <= set(hm.MODES), model
        for size, parts in record.unreliable.items():
            assert size in hm.MODES and set(parts) <= set(hm.PARTS), model
            assert set(parts.values()) <= {"failed_tests", "not_tested"}, model


def test_every_chat_model_gaia_offers_has_a_row_and_a_record():
    from gaia.llm import lemonade_client as lc

    offered = {
        *lc.DEFAULT_MODEL_LADDER,
        *lc.NPU_MODEL_LADDER,
        *lc.NPU_OPTIONAL_CHAT_MODELS,
        *lc.EXPERIMENTAL_CHAT_MODELS,
        lc.RETIRED_LARGE_DEFAULT_MODEL_NAME,
        lc.FLASH_OPTION_MODEL_NAME,
        *hm.TEXT_TWINS.values(),
    }
    in_rows = {m for row in hm.AUTO_ROWS for m in row.models or ()}
    for model in offered:
        name = hm.vision_original(model) or model
        assert any(hm._same_model(name, m) for m in in_rows), f"{model} has no row"
        assert hm.model_record(model) is not hm._UNKNOWN_MODEL, model


def test_gaiacpp_can_leave_out_every_part_it_runs():
    source = (_ROOT / "cpp" / "src" / "model_registry.cpp").read_text(encoding="utf-8")
    table = re.search(r"kPartTools = \{\n(.*?)\n    \};", source, re.S).group(1)
    named = set(re.findall(r'^        \{"(\w+)", \{', table, re.M))
    assert named == {p for p in hm.PARTS if "gaiacpp" in hm.APPLIES_TO[p]} - {
        "full_model_server"
    }


GEMMA = "Gemma-4-E4B-it-GGUF"
QWEN4 = "Qwen4-35B-A3B-GGUF"


@pytest.mark.parametrize("ram", [16, 32, 128, None])
@pytest.mark.parametrize("model", [GEMMA, "user.Qwen3.5-2B-Text-GGUF"])
def test_automatic_leaves_out_what_a_small_model_cannot_do_on_any_pc(ram, model):
    setup = hm.resolve(None, {}, ram_gb=ram, chat_model=model).for_model(model)
    for part in ("pictures", "helpers"):
        assert not setup.on(part) and part in setup.model_off, part
    # The agent leaves these out by itself, so a switch to a larger model needs no restart.
    flags = hm.gaiacpp_flags(setup)
    assert not {"--no-pictures", "--max-helpers", hm.GAIACPP_DECIDED_FLAG} & set(flags)


@pytest.mark.parametrize("model", [QWEN4, "fireworks.some-model", None])
def test_nothing_is_left_out_for_a_larger_or_unlisted_model(model):
    cloud = hm.runs_in_the_cloud(None, model)
    setup = hm.resolve(None, {}, ram_gb=128, chat_model=model, cloud=cloud)
    assert setup.is_full and not setup.model_off
    assert hm.gaiacpp_flags(setup) == ()


@pytest.mark.parametrize(
    "mode, parts", [("full", {}), (None, {"pictures": True, "helpers": True})]
)
def test_a_choice_is_respected_and_says_what_is_not_reliable(mode, parts):
    setup = hm.resolve(mode, parts, ram_gb=64, chat_model=GEMMA).for_model(GEMMA)
    assert setup.decided and setup.on("pictures") and setup.on("helpers")
    assert {"pictures", "helpers"} <= set(setup.unreliable)
    # Told of the choice, gaiacpp leaves nothing out by itself.
    assert hm.gaiacpp_flags(setup)[0] == hm.GAIACPP_DECIDED_FLAG


def test_a_size_nobody_measured_is_known_to_be_a_default():
    assert hm.resolve("full", {}).for_model("Qwen4-35B-A3B-Loom").measured
    for model in ("Qwen3.5-4B-GGUF", "some-model-gaia-does-not-list"):
        assert not hm.resolve("balanced", {}).for_model(model).measured, model


@pytest.mark.parametrize("mode", hm.MODES)
def test_replacement_model_does_not_inherit_old_measurements(mode):
    assert (
        not hm.resolve(mode, {})
        .for_model("fireworks.deepseek-v4p1-flash-1214")
        .measured
    )


def test_a_tool_set_saved_by_an_older_gaia_still_loads(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"feature_tier": "full", "profile": "chat"}', encoding="utf-8")
    assert GaiaConfig.load(path).profile == "chat"


def test_every_mode_names_every_part():
    for mode in hm.MODES:
        assert set(hm.mode_parts(mode)) == set(hm.PARTS), mode


def test_full_runs_every_part_and_changes_nothing():
    full = hm.resolve("full", {})
    assert full.is_full and not full.auto
    assert hm.gaiacpp_flags(full) == (hm.GAIACPP_DECIDED_FLAG,)
    assert hm.gaiapy_tool_patterns(full) == ()


@pytest.mark.parametrize(
    "ram, model, mode, why",
    [
        (15.9, "x", "light", "ram"),
        (16.0, None, "light", "ram"),
        (31.8, None, "balanced", "ram"),
        (64, None, "full", "ram"),
        # A larger model is proven at full wherever it runs; a small one is not.
        (32, "Qwen4-35B-A3B-GGUF", "full", "model"),
        (32, "Qwen3.5-2B-GGUF", "light", "model"),
        (24, "user.qwen3.5-2b-text-gguf", "light", "model"),
        (16, "Qwen3.5-2B-GGUF", "light", "ram"),
        (64, "Qwen3.5-2B-GGUF", "light", "model"),
        (32, "Qwen3.5-4B-GGUF", "balanced", "ram"),
        (64, "Qwen3.5-4B-GGUF", "balanced", "model"),
        (64, "gemma4-it-e4b-FLM", "balanced", "model"),
        (None, None, "full", "unknown_ram"),
        (None, "Qwen3.5-4B-GGUF", "balanced", "model"),
    ],
)
def test_automatic_follows_the_pc_and_the_chat_model(ram, model, mode, why):
    assert hm.auto_mode(ram, model) == (mode, why)
    setup = hm.resolve(None, {}, ram_gb=ram, chat_model=model)
    assert (setup.mode, setup.auto, setup.auto_reason) == (mode, True, why)


def test_a_chosen_mode_is_never_automatic():
    setup = hm.resolve("full", {}, ram_gb=8, chat_model="Qwen3.5-2B-GGUF")
    assert setup.mode == "full" and not setup.auto and setup.auto_reason is None


def test_a_part_switched_under_automatic_stays_automatic():
    setup = hm.resolve(None, {"memory": True}, ram_gb=16)
    assert setup.auto and setup.mode == "light" and setup.overrides == {"memory": True}


def test_installed_ram_can_be_set_for_a_run(monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "12")
    assert hm.installed_ram_gb() == 12.0
    monkeypatch.delenv(hm.RAM_ENV)
    assert hm.installed_ram_gb() > 0


@pytest.mark.parametrize("bad", ["lots", "0", "-4"])
def test_a_bad_ram_override_names_the_variable(monkeypatch, bad):
    monkeypatch.setenv(hm.RAM_ENV, bad)
    with pytest.raises(ValueError) as e:
        hm.installed_ram_gb()
    assert hm.RAM_ENV in str(e.value)


def test_image_reading_off_means_the_text_only_model():
    light, full = hm.resolve("light", {}), hm.resolve("full", {})
    twin = "user.Qwen3.5-2B-Text-GGUF"
    assert hm.chat_model_for(light, "Qwen3.5-2B-GGUF") == twin
    assert hm.chat_model_for(light, twin) == twin
    assert hm.chat_model_for(full, twin) == "Qwen3.5-2B-GGUF"
    assert hm.chat_model_for(full, "Qwen3.5-2B-GGUF") == "Qwen3.5-2B-GGUF"
    # A model with no text-only build is left alone either way.
    assert hm.chat_model_for(light, "Gemma-4-E4B-it-GGUF") == "Gemma-4-E4B-it-GGUF"
    assert hm.chat_model_for(light, None) is None


def test_every_twin_is_a_registered_model_like_its_original():
    from gaia.llm import lemonade_client as lc

    for original, twin in hm.TEXT_TWINS.items():
        a, b = lc.find_model_requirement(original), lc.find_model_requirement(twin)
        assert b is not None, twin
        assert (b.thinking, b.kv_bytes_per_token, b.min_ctx_size) == (
            a.thinking,
            a.kv_bytes_per_token,
            a.min_ctx_size,
        )
        assert not b.vision and b.mmproj is None and b.size_gb < a.size_gb
        # Registered from the original's weights file, with no projector.
        # What the terminal UI registers the twin with is what Python does.
        listed = json.loads(_PY_TABLE.read_text(encoding="utf-8"))["text_twins"][
            "registration"
        ][twin]
        assert (listed["checkpoint"], listed["recipe"], listed["display_name"]) == (
            b.checkpoint,
            b.recipe,
            b.display_name,
        )
        repo = b.pull_kwargs()["checkpoint"].split(":")[0]
        assert repo.endswith("/" + original) and b.pull_kwargs()["mmproj"] is None
        assert lc.local_sampling_defaults(twin, False) == lc.local_sampling_defaults(
            original, False
        )


def test_light_is_barebones_but_keeps_the_core():
    light = hm.resolve("light", {})
    assert light.on("web")
    for part in ("memory", "document_search", "image_reading", "skills", "pictures"):
        assert not light.on(part), part
    assert not light.on("full_model_server")


@pytest.mark.parametrize(
    "model, left_out",
    [
        ("Qwen3.5-2B-GGUF", {"memory", "skills", "pictures", "email", "helpers"}),
        ("user.Qwen3.5-2B-Text-GGUF", {"pictures", "helpers"}),
        ("Gemma-4-E4B-it-GGUF", {"pictures", "email", "helpers"}),
        ("Qwen4-35B-A3B-GGUF", set()),
        (None, set()),
    ],
)
def test_a_small_model_names_the_parts_it_never_gets(model, left_out):
    setup = hm.resolve(None, {}, ram_gb=64, chat_model=model)
    assert left_out <= set(setup.model_off)
    assert bool(setup.model_off) == bool(left_out)
    assert not any(setup.on(p) for p in setup.model_off)


def test_modes_only_add_parts_going_up():
    light, balanced, full = (hm.mode_parts(m) for m in ("light", "balanced", "full"))
    for part in hm.PARTS:
        assert light[part] <= balanced[part] <= full[part], part


def test_an_override_equal_to_the_mode_is_not_kept():
    setup = hm.resolve("light", {"memory": True, "web": True})
    assert setup.on("memory")
    assert setup.overrides == {"memory": True}
    assert setup.customized


def test_a_part_from_a_newer_gaia_is_ignored_not_refused():
    assert hm.resolve("full", {"time_travel": False}).overrides == {}


@pytest.mark.parametrize("bad", [{"memory": "no"}, {"memory": 0}, ["memory"]])
def test_a_part_must_be_true_or_false(bad):
    with pytest.raises(ValueError):
        hm.validate_parts(bad)


def test_an_unknown_mode_names_the_choices():
    with pytest.raises(ValueError) as e:
        hm.validate_mode("turbo")
    assert "light" in str(e.value) and "Settings › Abilities" in str(e.value)


def test_unknown_part_lookup_raises():
    with pytest.raises(KeyError):
        hm.resolve("full", {}).on("time_travel")


def test_gaiacpp_flags_for_light():
    assert hm.gaiacpp_flags(hm.resolve("light", {})) == (
        "--all-features",
        "--no-memory",
        "--no-documents",
        "--no-vision",
        "--no-skills",
        "--no-pictures",
        "--no-audio-tools",
        "--no-email",
        "--max-helpers",
        "0",
        "--no-full-model-server",
    )


@pytest.mark.parametrize(
    "disabled,known,expected,left_on",
    [
        (("pictures", "media"), {"--no-media"}, ("--no-media",), ()),
        (("pictures",), {"--no-image-generation"}, ("--no-image-generation",), ()),
        (("pictures",), {"--no-media"}, (), ("pictures",)),
        (("media",), {"--no-media", "--no-audio-generation"}, (), ("media",)),
        (
            ("pictures", "media"),
            {"--no-media", "--no-pictures", "--no-audio-tools"},
            ("--no-pictures", "--no-audio-tools"),
            (),
        ),
    ],
)
def test_older_media_flags_only_apply_when_equivalent(
    disabled, known, expected, left_on
):
    setup = hm.resolve("full", dict.fromkeys(disabled, False))
    assert hm.gaiacpp_flags_it_takes(setup, frozenset(known)) == (expected, left_on)


def test_only_a_model_aware_engine_can_choose_its_own_tools():
    setup = hm.resolve(None, {}, ram_gb=8, chat_model=GEMMA)
    known = frozenset({"--no-media", "--no-pictures", "--no-audio-tools"})
    legacy, _ = hm.gaiacpp_flags_it_takes(setup, known)
    current, _ = hm.gaiacpp_flags_it_takes(setup, known | {hm.GAIACPP_DECIDED_FLAG})
    assert "--no-pictures" in legacy
    assert "--no-pictures" not in current


def test_gaiacpp_flags_follow_overrides():
    flags = hm.gaiacpp_flags(hm.resolve("full", {"web": False}))
    assert flags == ("--all-features", "--no-web")


def test_gaiapy_patterns_cover_each_part_that_is_off():
    patterns = set(hm.gaiapy_tool_patterns(hm.resolve("light", {})))
    assert {"query_documents", "generate_music", "load_skill"} <= patterns
    assert "search_web" not in patterns  # web stays on in light


def test_every_withheld_gaiapy_tool_exists():
    """A renamed tool would otherwise slip past its part's switch unnoticed."""
    sources = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for root in (
            _ROOT / "src" / "gaia",
            _ROOT / "hub" / "agents" / "gaia" / "python",
            _ROOT / "hub" / "skills",
        )
        for p in root.rglob("*.py")
    )
    defined = set(re.findall(r"def ([a-z_]+)\(", sources))
    for names in hm.GAIAPY_TOOL_PATTERNS.values():
        names = [n.rsplit("/", 1)[-1] for n in names]  # a skill's own tools
        missing = [n for n in names if n not in defined]
        assert not missing, missing


def test_the_embedder_is_needed_only_by_parts_that_use_it():
    assert hm.FULL.needs_embedder("gaiapy") and hm.FULL.needs_embedder("gaiacpp")
    for harness in ("gaiapy", "gaiacpp"):
        assert not hm.resolve("light", {}).needs_embedder(harness)
    assert hm.resolve("light", {"memory": True}).needs_embedder("gaiapy")
    # gaiacpp's memory has no embeddings; only the document library loads the model.
    assert not hm.resolve("light", {"memory": True}).needs_embedder("gaiacpp")
    assert hm.resolve("light", {"document_search": True}).needs_embedder("gaiacpp")


def test_saved_memory_counts_the_embedder_once():
    light = hm.resolve("light", {})
    assert light.saved_mb("gaiapy") == hm.EMBEDDER_MB + 1090 + 1060
    assert light.saved_mb("gaiacpp") == hm.EMBEDDER_MB + 1090 + 1060
    assert hm.FULL.saved_mb("gaiapy") == 0


@pytest.fixture
def cfg_path(tmp_path):
    return tmp_path / "config.json"


def test_config_round_trips_mode_and_parts(cfg_path):
    GaiaConfig.save_keys(
        {"harness_mode": "light", "harness_parts": {"web": False}}, cfg_path
    )
    cfg = GaiaConfig.load(cfg_path)
    assert cfg.harness_mode == "light" and cfg.harness_parts == {"web": False}


def test_config_set_takes_json_parts_from_the_command_line(cfg_path):
    cfg = GaiaConfig.save_keys({"harness_parts": '{"memory": false}'}, cfg_path)
    assert cfg.harness_parts == {"memory": False}


@pytest.mark.parametrize("word", ["", "auto", "default"])
def test_config_set_clears_the_mode(cfg_path, word):
    GaiaConfig.save_keys({"harness_mode": "light"}, cfg_path)
    assert GaiaConfig.save_keys({"harness_mode": word}, cfg_path).harness_mode is None


def test_a_bad_mode_in_the_file_is_a_load_error_naming_the_file(cfg_path):
    cfg_path.write_text(json.dumps({"harness_mode": "turbo"}), encoding="utf-8")
    with pytest.raises(GaiaConfigError) as e:
        GaiaConfig.load(cfg_path)
    assert str(cfg_path) in str(e.value)


def _bad_parts_error(monkeypatch, platform, value):
    monkeypatch.setattr("gaia.config.sys.platform", platform)
    with pytest.raises(GaiaConfigError) as e:
        GaiaConfig().set("harness_parts", value)
    return str(e.value)


def test_bad_json_parts_say_how_to_write_them(monkeypatch):
    said = _bad_parts_error(monkeypatch, "linux", "web=false")
    assert """'{"web":false}'""" in said
    assert "\\" not in said and "PowerShell" not in said


# What gaia receives when PowerShell 5.1 and cmd.exe are given the bash quoting.
@pytest.mark.parametrize("received", ["{web:false}", "'{web:false}'"])
def test_bad_json_parts_on_windows_show_each_shells_quoting(monkeypatch, received):
    said = _bad_parts_error(monkeypatch, "win32", received)
    assert r"""'{\"web\":false}' in Windows PowerShell""" in said
    assert r""""{\"web\":false}" in Command Prompt""" in said
    assert """'{"web":false}' in PowerShell 7.3+ and Git Bash""" in said


@pytest.mark.parametrize("doc", ["guides/features.mdx", "reference/cli.mdx"])
def test_the_docs_show_the_windows_quoting(doc):
    text = (_ROOT / "docs" / doc).read_text(encoding="utf-8")
    # A space would make cmd.exe split the bash form before gaia can explain it.
    assert """harness_parts '{"memory":true}'""" in text
    assert r"""'{\"memory\":true}'""" in text
    assert r'"{\"memory\":true}"' in text


def test_the_saved_chat_model_follows_image_reading(cfg_path, monkeypatch):
    import gaia.config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", cfg_path)
    GaiaConfig.save_keys(
        {"default_model": "Qwen3.5-2B-GGUF", "last_model": "Qwen3.5-2B-GGUF"}
    )
    twin = "user.Qwen3.5-2B-Text-GGUF"
    changed, problems = hm.sync_chat_model(hm.resolve("light", {}), _ready)
    assert changed == {
        "default_model": ("Qwen3.5-2B-GGUF", twin),
        "last_model": ("Qwen3.5-2B-GGUF", twin),
    }
    assert problems == []
    assert GaiaConfig.load().default_model == twin
    assert hm.sync_chat_model(hm.resolve("light", {}), _ready) == ({}, [])
    # Going back needs no registration: the original is a built-in.
    hm.sync_chat_model(hm.resolve("full", {}), _never)
    assert GaiaConfig.load().default_model == "Qwen3.5-2B-GGUF"


def _ready(twin):
    return None


def _never(twin):
    return "the model server is not running"


def test_chat_stays_on_the_vision_build_until_the_twin_is_registered(
    cfg_path, monkeypatch
):
    import gaia.config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", cfg_path)
    GaiaConfig.save_keys({"default_model": "Qwen3.5-2B-GGUF"})
    changed, problems = hm.sync_chat_model(hm.resolve("light", {}), _never)
    assert changed == {} and problems == ["the model server is not running"]
    assert GaiaConfig.load().default_model == "Qwen3.5-2B-GGUF"


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "0", "-4", "lots"])
def test_a_ram_override_that_is_not_a_size_is_refused(monkeypatch, raw):
    monkeypatch.setenv(hm.RAM_ENV, raw)
    with pytest.raises(ValueError, match=hm.RAM_ENV):
        hm.installed_ram_gb()


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows API")
def test_windows_counts_ram_handed_to_the_gpu(monkeypatch):
    import psutil

    monkeypatch.delenv(hm.RAM_ENV, raising=False)
    usable = psutil.virtual_memory().total / 2**30
    assert hm.installed_ram_gb() >= usable


def test_windows_falls_back_to_usable_ram_when_firmware_is_silent(monkeypatch):
    import sys

    import psutil

    monkeypatch.delenv(hm.RAM_ENV, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(hm, "_windows_installed_kb", lambda: None)
    assert hm.installed_ram_gb() == pytest.approx(
        psutil.virtual_memory().total / 2**30, rel=0.01
    )


def test_firmware_ram_wins_over_what_windows_can_use(monkeypatch):
    import sys

    monkeypatch.delenv(hm.RAM_ENV, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(hm, "_windows_installed_kb", lambda: 128 * 2**20)
    assert hm.installed_ram_gb() == 128.0


def test_a_model_without_a_twin_and_an_unset_model_are_left_alone(
    cfg_path, monkeypatch
):
    import gaia.config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", cfg_path)
    assert hm.sync_chat_model(hm.resolve("light", {}), _never) == ({}, [])
    GaiaConfig.save_keys({"default_model": "Gemma-4-E4B-it-GGUF"})
    assert hm.sync_chat_model(hm.resolve("light", {}), _never) == ({}, [])


def test_automatic_reads_the_config_and_this_pc(cfg_path, monkeypatch):
    import gaia.config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", cfg_path)
    monkeypatch.setenv(hm.RAM_ENV, "16")
    assert (hm.current().mode, hm.current().auto) == ("light", True)
    monkeypatch.setenv(hm.RAM_ENV, "64")
    assert (hm.current().mode, hm.current().auto_reason) == ("balanced", "model")
    assert hm.current(QWEN4).mode == "full"
    GaiaConfig.save_keys({"default_model": QWEN4})
    assert (hm.current().mode, hm.current().auto_reason) == ("full", "ram")
    # The model chat runs on counts, not the saved default.
    GaiaConfig.save_keys({"last_model": "Qwen3.5-2B-GGUF"})
    assert (hm.current().mode, hm.current().auto_reason) == ("light", "model")
    monkeypatch.setenv(hm.RAM_ENV, "24")
    assert (hm.current().mode, hm.current().auto_reason) == ("light", "model")
    monkeypatch.setenv(hm.RAM_ENV, "16")
    GaiaConfig.save_keys({"run_mode": "cloud"})
    assert (hm.current().mode, hm.current().auto_reason) == ("full", "cloud")
    GaiaConfig.save_keys({"run_mode": "local"})
    assert (hm.current().mode, hm.current().auto_reason) == ("light", "ram")
    GaiaConfig.save_keys({"harness_mode": "balanced"})
    assert (hm.current().mode, hm.current().auto) == ("balanced", False)


@pytest.mark.parametrize("ram", [8, 16, 24, 64, None])
@pytest.mark.parametrize("model", ["fireworks.deepseek-v4p1-flash", "Qwen3.5-2B-GGUF"])
def test_a_cloud_chat_model_gets_everything_on_any_pc(ram, model):
    """Its RAM is not spent on a model, and a local model's name does not count."""
    assert hm.auto_mode(ram, model, cloud=True)[0] == "full"


def test_cloud_is_the_saved_run_mode_or_a_cloud_model_id():
    assert hm.runs_in_the_cloud("cloud", "Qwen3.5-2B-GGUF")
    assert hm.runs_in_the_cloud("local", "fireworks.deepseek-v4p1-flash")
    assert hm.runs_in_the_cloud("local", "claude-opus-5-6")
    assert not hm.runs_in_the_cloud("local", "Qwen3.5-2B-GGUF")
    assert not hm.runs_in_the_cloud(None, "user.Qwen3.5-2B-Text-GGUF")
    assert not hm.runs_in_the_cloud(None, None)
