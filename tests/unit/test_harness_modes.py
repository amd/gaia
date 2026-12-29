# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Harness modes: which parts of the agent run, from one table both apps read."""

import json
import re
from pathlib import Path

import pytest

from gaia import harness_modes as hm
from gaia.config import GaiaConfig, GaiaConfigError

_ROOT = Path(__file__).resolve().parents[2]
_TUI_TABLE = _ROOT / "tui" / "internal" / "catalog" / "harness_modes.json"
_PY_TABLE = _ROOT / "src" / "gaia" / "harness_modes.json"


def test_the_tui_reads_the_same_table():
    assert json.loads(_TUI_TABLE.read_text(encoding="utf-8")) == json.loads(
        _PY_TABLE.read_text(encoding="utf-8")
    )


def test_both_tables_list_the_switches():
    for table in (_PY_TABLE, _TUI_TABLE):
        switches = json.loads(table.read_text(encoding="utf-8"))["switches"]
        assert [s["id"] for s in switches] == list(hm.SWITCHES), table
    assert hm.SWITCHES == ("computer_use",)


def test_a_switch_is_no_part_of_any_mode():
    assert not set(hm.SWITCHES) & set(hm.PARTS)
    for mode in hm.MODES:
        assert not set(hm.SWITCHES) & set(hm.mode_parts(mode)), mode


def test_switches_are_off_until_turned_on(cfg_path, monkeypatch):
    import gaia.config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", cfg_path)
    assert hm.current_switches() == {"computer_use": False}
    assert hm.gaiacpp_switch_flags(hm.current_switches()) == ((), ())
    GaiaConfig.save_keys({"harness_switches": {"computer_use": True}})
    assert hm.current_switches() == {"computer_use": True}


def test_validate_switches_drops_the_unknown_and_refuses_a_non_bool():
    assert hm.validate_switches({"computer_use": True, "from_a_newer_gaia": 1}) == {
        "computer_use": True
    }
    with pytest.raises(ValueError, match="harness_switches.computer_use"):
        hm.validate_switches({"computer_use": "yes"})
    with pytest.raises(ValueError, match="harness_switches"):
        hm.validate_switches(["computer_use"])


def test_a_switch_that_is_on_gives_gaiacpp_its_flag():
    on = {"computer_use": True}
    assert hm.gaiacpp_switch_flags(on) == (("--computer-use",), ())
    assert hm.gaiacpp_switch_flags(on, frozenset({"--computer-use"})) == (
        ("--computer-use",),
        (),
    )
    assert hm.gaiacpp_switch_flags({"computer_use": False}) == ((), ())
    assert hm.gaiacpp_switch_flags({}) == ((), ())


def test_an_older_gaiacpp_leaves_a_switch_off():
    assert hm.gaiacpp_switch_flags(
        {"computer_use": True}, frozenset({"--stdio", "--no-web"})
    ) == ((), ("computer_use",))


def test_every_mode_names_every_part():
    for mode in hm.MODES:
        assert set(hm.mode_parts(mode)) == set(hm.PARTS), mode


def test_full_runs_every_part_and_changes_nothing():
    full = hm.resolve("full", {})
    assert full.is_full and not full.auto
    assert hm.gaiacpp_flags(full) == ()
    assert hm.gaiapy_tool_patterns(full) == ()


@pytest.mark.parametrize(
    "ram, model, mode, why",
    [
        (15.9, "x", "light", "ram"),
        (16.0, None, "light", "ram"),
        (31.8, None, "balanced", "ram"),
        (64, None, "full", "ram"),
        # A small model makes a mid-size PC light; a big PC keeps everything.
        (32, "Qwen3.5-2B-GGUF", "light", "model"),
        (24, "user.qwen3.5-2b-text-gguf", "light", "model"),
        (16, "Qwen3.5-2B-GGUF", "light", "ram"),
        (32.1, "Qwen3.5-2B-GGUF", "full", "ram"),
        (64, "Qwen3.5-2B-GGUF", "full", "ram"),
        (64, "Qwen3.5-4B-GGUF", "full", "ram"),
        (None, None, "full", "unknown_ram"),
        (None, "Qwen3.5-2B-GGUF", "full", "unknown_ram"),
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
        assert (b.thinking, b.feature_tier, b.kv_bytes_per_token, b.min_ctx_size) == (
            a.thinking,
            a.feature_tier,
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
    for part in ("memory", "document_search", "image_reading", "skills", "media"):
        assert not light.on(part), part
    assert not light.on("full_model_server")


@pytest.mark.parametrize(
    "model, harness, limits",
    [
        ("Qwen3.5-2B-GGUF", "gaiacpp", {"helpers": "all", "media": "pictures"}),
        ("user.Qwen3.5-2B-Text-GGUF", "gaiapy", {"media": "pictures"}),
        ("Gemma-4-E4B-it-GGUF", "gaiacpp", {"helpers": "all", "media": "pictures"}),
        ("Qwen4-35B-A3B-GGUF", "gaiacpp", {}),
        ("Qwen4-35B-A3B-GGUF", "gaiapy", {}),
        # No saved model: agents run Gemma 4 E4B, a compact model.
        (None, "gaiacpp", {"helpers": "all", "media": "pictures"}),
    ],
)
def test_a_small_model_names_the_parts_it_never_gets(
    monkeypatch, model, harness, limits
):
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.delenv("GAIA_MAX_HELPERS", raising=False)
    assert hm.not_offered(model, harness) == limits


@pytest.mark.parametrize("count", ["1", "64", "+2", "003", "0", "-1", "65", "1_0", ""])
def test_compact_helper_limit_respects_the_native_override(monkeypatch, count):
    monkeypatch.setenv("GAIA_FEATURE_TIER", "compact")
    monkeypatch.setenv("GAIA_MAX_HELPERS", count)
    expected = {"media": "pictures"}
    if count not in {"1", "64", "+2", "003"}:
        expected["helpers"] = "all"
    assert hm.not_offered("Gemma-4-E4B-it-GGUF", "gaiacpp") == expected
    assert hm.MODEL_LIMITS["compact"]["helpers"] == "all"


def test_a_forced_tier_decides_what_is_not_offered(monkeypatch):
    monkeypatch.delenv("GAIA_MAX_HELPERS", raising=False)
    monkeypatch.setenv("GAIA_FEATURE_TIER", "full")
    assert hm.not_offered("Qwen3.5-2B-GGUF", "gaiacpp") == {}
    monkeypatch.setenv("GAIA_FEATURE_TIER", "compact")
    assert hm.not_offered("Qwen4-35B-A3B-GGUF", "gaiacpp") == {
        "helpers": "all",
        "media": "pictures",
    }


def test_model_limits_match_what_each_tier_withholds():
    from gaia.agents.base import model_features as mf

    for tier, limits in hm.MODEL_LIMITS.items():
        assert tier in mf.TIERS, tier
        for part, kind in limits.items():
            assert part in hm.PARTS and kind in ("all", "pictures"), (tier, part)
    # "Pictures" is the image-generation feature, and the media part owns its tools.
    for tier, features in mf.TIERS.items():
        no_pictures = hm.MODEL_LIMITS.get(tier, {}).get("media") == "pictures"
        assert no_pictures == (not features.image_generation), tier
    assert mf.FEATURE_TOOLS["image_generation"] <= set(hm.GAIAPY_TOOL_PATTERNS["media"])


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
        "--no-memory",
        "--no-documents",
        "--no-vision",
        "--no-skills",
        "--no-media",
        "--max-helpers",
        "0",
        "--no-full-model-server",
    )


def test_gaiacpp_flags_follow_overrides():
    flags = hm.gaiacpp_flags(hm.resolve("full", {"web": False}))
    assert flags == ("--no-web",)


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
        )
        for p in root.rglob("*.py")
    )
    defined = set(re.findall(r"def ([a-z_]+)\(", sources))
    for names in hm.GAIAPY_TOOL_PATTERNS.values():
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


def test_config_round_trips_switches(cfg_path):
    assert GaiaConfig.load(cfg_path).harness_switches == {}
    GaiaConfig.save_keys({"harness_switches": {"computer_use": True}}, cfg_path)
    assert GaiaConfig.load(cfg_path).harness_switches == {"computer_use": True}


def test_config_set_takes_json_switches_from_the_command_line(cfg_path):
    cfg = GaiaConfig.save_keys({"harness_switches": '{"computer_use": true}'}, cfg_path)
    assert cfg.harness_switches == {"computer_use": True}
    with pytest.raises(GaiaConfigError) as e:
        GaiaConfig.save_keys({"harness_switches": "computer_use=on"}, cfg_path)
    assert '{"computer_use":true}' in str(e.value)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_bad_switches_show_an_example_for_this_shell(monkeypatch, platform):
    monkeypatch.setattr("gaia.config.sys.platform", platform)
    with pytest.raises(GaiaConfigError) as caught:
        GaiaConfig().set("harness_switches", "{computer_use:true}")
    said = str(caught.value)
    assert """'{"computer_use":true}'""" in said
    if platform == "win32":
        assert r"""'{\"computer_use\":true}' in Windows PowerShell""" in said
        assert r'"{\"computer_use\":true}" in Command Prompt' in said
    else:
        assert "PowerShell" not in said and "\\" not in said


def test_a_switch_from_a_newer_gaia_is_dropped_on_load(cfg_path):
    cfg_path.write_text(
        json.dumps({"harness_switches": {"computer_use": True, "later": True}}),
        encoding="utf-8",
    )
    assert GaiaConfig.load(cfg_path).harness_switches == {"computer_use": True}


def test_a_bad_switch_in_the_file_is_a_load_error_naming_the_key(cfg_path):
    cfg_path.write_text(
        json.dumps({"harness_switches": {"computer_use": "yes"}}), encoding="utf-8"
    )
    with pytest.raises(GaiaConfigError) as e:
        GaiaConfig.load(cfg_path)
    assert str(cfg_path) in str(e.value)
    assert "harness_switches.computer_use" in str(e.value)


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
    assert hm.current().mode == "full"
    GaiaConfig.save_keys({"default_model": "Qwen3.5-2B-GGUF"})
    assert (hm.current().mode, hm.current().auto_reason) == ("full", "ram")
    monkeypatch.setenv(hm.RAM_ENV, "24")
    assert (hm.current().mode, hm.current().auto_reason) == ("light", "model")
    monkeypatch.setenv(hm.RAM_ENV, "16")
    GaiaConfig.save_keys({"run_mode": "cloud"})
    assert (hm.current().mode, hm.current().auto_reason) == ("balanced", "cloud")
    GaiaConfig.save_keys({"run_mode": "local"})
    assert (hm.current().mode, hm.current().auto_reason) == ("light", "ram")
    GaiaConfig.save_keys({"harness_mode": "balanced"})
    assert (hm.current().mode, hm.current().auto) == ("balanced", False)


@pytest.mark.parametrize(
    "ram, mode, why",
    [
        (8, "balanced", "cloud"),
        (16, "balanced", "cloud"),
        (24, "balanced", "ram"),
        (64, "full", "ram"),
        (None, "full", "unknown_ram"),
    ],
)
def test_a_cloud_chat_model_never_runs_below_balanced(ram, mode, why):
    """Its RAM is not spent on a model, so memory and documents stay."""
    assert hm.auto_mode(ram, "fireworks.deepseek-v4p1-flash", cloud=True) == (mode, why)
    # A small local model named on a cloud run does not pull it back down.
    assert hm.auto_mode(ram, "Qwen3.5-2B-GGUF", cloud=True) == (mode, why)


def test_cloud_is_the_saved_run_mode_or_a_cloud_model_id():
    assert hm.runs_in_the_cloud("cloud", "Qwen3.5-2B-GGUF")
    assert hm.runs_in_the_cloud("local", "fireworks.deepseek-v4p1-flash")
    assert not hm.runs_in_the_cloud("local", "Qwen3.5-2B-GGUF")
    assert not hm.runs_in_the_cloud(None, "user.Qwen3.5-2B-Text-GGUF")
    assert not hm.runs_in_the_cloud(None, None)
