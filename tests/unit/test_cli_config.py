# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for the persistent CLI config and the default_model resolution (#98).

Covers:
  * GaiaConfig.default_model round-trip + generic get/set
  * resolve_model precedence: --model flag > config default_model > built-in
  * `gaia config show|get|set` CLI integration
  * The CLI injection that feeds config default_model into model-bearing commands
"""

import json
import sys
from unittest.mock import Mock

import pytest

# ── GaiaConfig.default_model + generic accessors ──────────────────────────


class TestDefaultModelConfig:
    def test_default_model_round_trip(self, tmp_path, monkeypatch):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        config_file = tmp_path / "config.json"
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_file)
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)

        cfg = GaiaConfig(default_model="Qwen3.5-35B-A3B-GGUF")
        cfg.save()

        data = json.loads(config_file.read_text())
        assert data["default_model"] == "Qwen3.5-35B-A3B-GGUF"

        loaded = GaiaConfig.load()
        assert loaded.default_model == "Qwen3.5-35B-A3B-GGUF"

    def test_unknown_keys_in_file_are_ignored(self, tmp_path, monkeypatch):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        config_file = tmp_path / "config.json"
        config_file.write_text(json.dumps({"profile": "npu", "bogus_key": 1}))
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_file)

        cfg = GaiaConfig.load()
        assert cfg.profile == "npu"
        assert not hasattr(cfg, "bogus_key")

    def test_get_set_generic(self):
        from gaia.config import GaiaConfig

        cfg = GaiaConfig()
        cfg.set("default_model", "Foo-GGUF")
        assert cfg.get("default_model") == "Foo-GGUF"
        assert "default_model" in cfg.field_names()

    def test_get_unknown_key_raises(self):
        from gaia.config import GaiaConfig, GaiaConfigError

        with pytest.raises(GaiaConfigError):
            GaiaConfig().get("nope")

    def test_set_unknown_key_raises(self):
        from gaia.config import GaiaConfig, GaiaConfigError

        with pytest.raises(GaiaConfigError):
            GaiaConfig().set("nope", "x")

    def test_load_non_object_raises(self, tmp_path, monkeypatch):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig, GaiaConfigError

        config_file = tmp_path / "config.json"
        config_file.write_text("[1, 2, 3]")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_file)

        with pytest.raises(GaiaConfigError):
            GaiaConfig.load()

    def test_load_unreadable_raises(self, tmp_path, monkeypatch):
        # A path that exists but can't be read as a file (here: a directory)
        # is an OSError, which must surface as a loud GaiaConfigError.
        from gaia import config as config_mod
        from gaia.config import GaiaConfig, GaiaConfigError

        a_dir = tmp_path / "config.json"
        a_dir.mkdir()
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", a_dir)

        with pytest.raises(GaiaConfigError) as exc:
            GaiaConfig.load()
        assert str(a_dir) in str(exc.value)

    def test_load_non_utf8_raises(self, tmp_path, monkeypatch):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig, GaiaConfigError

        config_file = tmp_path / "config.json"
        config_file.write_bytes(b'{"profile": "\xff\xfe"}')
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_file)

        with pytest.raises(GaiaConfigError) as exc:
            GaiaConfig.load()
        assert str(config_file) in str(exc.value)

    def test_empty_default_model_resolves_to_builtin(self):
        # An empty string is falsy and must not shadow the built-in default.
        from gaia.config import GaiaConfig

        cfg = GaiaConfig(default_model="")
        assert cfg.resolve_model(None, "builtin") == "builtin"

    def test_none_default_model_round_trips(self, tmp_path, monkeypatch):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)
        GaiaConfig(profile="npu").save()  # default_model stays None
        assert GaiaConfig.load().default_model is None


# ── resolve_model precedence ──────────────────────────────────────────────


class TestResolveModel:
    def test_flag_wins(self):
        from gaia.config import GaiaConfig

        cfg = GaiaConfig(default_model="config-model")
        assert cfg.resolve_model("flag-model", "builtin") == "flag-model"

    def test_config_wins_over_builtin(self):
        from gaia.config import GaiaConfig

        cfg = GaiaConfig(default_model="config-model")
        assert cfg.resolve_model(None, "builtin") == "config-model"

    def test_builtin_when_nothing_set(self):
        from gaia.config import GaiaConfig

        cfg = GaiaConfig()
        assert cfg.resolve_model(None, "builtin") == "builtin"


# ── `gaia config` CLI integration ─────────────────────────────────────────


def _run_main(argv, monkeypatch, tmp_path):
    """Run gaia.cli.main() with config paths redirected to tmp_path."""
    from gaia import config as config_mod

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["gaia"] + argv)

    from gaia.cli import main

    main()


class TestIdleTimeoutSetting:
    """`gaia config set lemonade_idle_timeout_minutes N` is what the docs give.

    Only the keys that pick which Lemonade GAIA uses go to the "use my
    Lemonade" handler; the idle timeout is an ordinary validated setting.
    """

    KEY = "lemonade_idle_timeout_minutes"

    @pytest.fixture(autouse=True)
    def _no_lemonade_switch(self, monkeypatch):
        from gaia.llm import lemonade_choice

        def refuse(*args, **kwargs):
            raise AssertionError("the Lemonade-choice handler was reached")

        monkeypatch.setattr("gaia.cli._set_lemonade_config", refuse)
        monkeypatch.setattr(lemonade_choice, "apply_to_daemon", refuse)

    @pytest.mark.parametrize("value, stored", [("30", 30), ("0", 0), (" 5 ", 5)])
    def test_whole_minutes_are_saved(
        self, value, stored, monkeypatch, tmp_path, capsys
    ):
        _run_main(["config", "set", self.KEY, value], monkeypatch, tmp_path)

        assert json.loads((tmp_path / "config.json").read_text())[self.KEY] == stored
        assert f"{self.KEY} = {stored}" in capsys.readouterr().out

    @pytest.mark.parametrize("value", ["-1", "ten", "1.5", "", "true"])
    def test_anything_else_is_refused_and_nothing_saved(
        self, value, monkeypatch, tmp_path, capsys
    ):
        with pytest.raises(SystemExit) as exc:
            _run_main(["config", "set", self.KEY, value], monkeypatch, tmp_path)

        assert exc.value.code != 0
        err = capsys.readouterr().err
        assert self.KEY in err and "whole number of 0 or more" in err
        assert not (tmp_path / "config.json").exists()

    def test_the_daemon_reads_the_saved_timeout(self, monkeypatch, tmp_path):
        from gaia.daemon.lemonade_clients import idle_timeout_seconds

        _run_main(["config", "set", self.KEY, "0"], monkeypatch, tmp_path)
        assert idle_timeout_seconds() is None
        _run_main(["config", "set", self.KEY, "2"], monkeypatch, tmp_path)
        assert idle_timeout_seconds() == 120.0


@pytest.mark.parametrize(
    "key, value",
    [
        ("lemonade_mode", "external"),
        ("lemonade_base_url", "http://localhost:13305"),
        ("lemonade_api_key_stored", "true"),
    ],
)
def test_lemonade_choice_keys_still_go_to_their_handler(
    key, value, monkeypatch, tmp_path
):
    seen = []
    monkeypatch.setattr(
        "gaia.cli._set_lemonade_config", lambda *args: seen.append(args[:2])
    )

    _run_main(["config", "set", key, value], monkeypatch, tmp_path)

    assert seen == [(key, value)]
    assert not (tmp_path / "config.json").exists()


class TestConfigCLI:
    def test_set_then_get(self, monkeypatch, tmp_path, capsys):
        _run_main(
            ["config", "set", "default_model", "Qwen3.5-35B-A3B-GGUF"],
            monkeypatch,
            tmp_path,
        )
        out = capsys.readouterr().out
        assert "default_model = Qwen3.5-35B-A3B-GGUF" in out

        # Persisted to disk
        data = json.loads((tmp_path / "config.json").read_text())
        assert data["default_model"] == "Qwen3.5-35B-A3B-GGUF"

        _run_main(["config", "get", "default_model"], monkeypatch, tmp_path)
        out = capsys.readouterr().out
        assert "Qwen3.5-35B-A3B-GGUF" in out

    def test_reduced_motion_is_a_strict_boolean(self, monkeypatch, tmp_path, capsys):
        """The terminal UI reads reduced_motion as a JSON boolean, never a string."""
        _run_main(["config", "set", "reduced_motion", "yes"], monkeypatch, tmp_path)
        data = json.loads((tmp_path / "config.json").read_text())
        assert data["reduced_motion"] is True

        _run_main(["config", "set", "reduced_motion", "off"], monkeypatch, tmp_path)
        data = json.loads((tmp_path / "config.json").read_text())
        assert data["reduced_motion"] is False

        with pytest.raises(SystemExit):
            _run_main(
                ["config", "set", "reduced_motion", "sometimes"], monkeypatch, tmp_path
            )

    def test_show_includes_path_and_fields(self, monkeypatch, tmp_path, capsys):
        _run_main(["config", "show"], monkeypatch, tmp_path)
        out = capsys.readouterr().out
        assert str(tmp_path / "config.json") in out
        assert "default_model" in out
        assert "default_device" in out

    def test_set_unknown_key_exits_nonzero(self, monkeypatch, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            _run_main(["config", "set", "bogus", "x"], monkeypatch, tmp_path)
        assert exc.value.code != 0
        assert "Unknown config key" in capsys.readouterr().err

    def test_set_hybrid_policy_saves_a_known_value(self, monkeypatch, tmp_path, capsys):
        _run_main(["config", "set", "hybrid_policy", "balanced"], monkeypatch, tmp_path)
        data = json.loads((tmp_path / "config.json").read_text())
        assert data["hybrid_policy"] == "balanced"

    def test_set_unknown_hybrid_policy_exits_nonzero_and_saves_nothing(
        self, monkeypatch, tmp_path, capsys
    ):
        with pytest.raises(SystemExit) as exc:
            _run_main(
                ["config", "set", "hybrid_policy", "cheap"], monkeypatch, tmp_path
            )
        assert exc.value.code != 0
        assert "quality, balanced" in capsys.readouterr().err
        assert not (tmp_path / "config.json").exists()

    def test_get_unknown_key_exits_nonzero(self, monkeypatch, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            _run_main(["config", "get", "bogus"], monkeypatch, tmp_path)
        assert exc.value.code != 0
        assert "Unknown config key" in capsys.readouterr().err

    def test_get_unset_value_prints_empty(self, monkeypatch, tmp_path, capsys):
        # default_model is unset → `get` prints an empty line, not "None".
        _run_main(["config", "get", "default_model"], monkeypatch, tmp_path)
        out = capsys.readouterr().out
        assert out.strip() == ""
        assert "None" not in out

    def test_no_subaction_exits_nonzero(self, monkeypatch, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            _run_main(["config"], monkeypatch, tmp_path)
        assert exc.value.code != 0
        assert "No config action" in capsys.readouterr().err

    def test_show_marks_unset_default_model(self, monkeypatch, tmp_path, capsys):
        _run_main(["config", "show"], monkeypatch, tmp_path)
        out = capsys.readouterr().out
        assert "default_model = (unset)" in out


# ── CLI default_model injection into model-bearing commands ───────────────


class TestModelInjection:
    def _capture_run_cli(self, monkeypatch):
        captured = {}

        def fake_run_cli(action, **kwargs):
            captured["action"] = action
            captured["kwargs"] = kwargs
            return None

        monkeypatch.setattr("gaia.cli.run_cli", fake_run_cli)
        return captured

    def test_prompt_uses_config_default_model(self, monkeypatch, tmp_path):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)
        GaiaConfig(default_model="Configured-GGUF").save()

        captured = self._capture_run_cli(monkeypatch)
        monkeypatch.setattr(sys, "argv", ["gaia", "prompt", "hello"])
        from gaia.cli import main

        main()
        assert captured["kwargs"].get("model") == "Configured-GGUF"

    def test_flag_overrides_config(self, monkeypatch, tmp_path):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)
        GaiaConfig(default_model="Configured-GGUF").save()

        captured = self._capture_run_cli(monkeypatch)
        monkeypatch.setattr(
            sys, "argv", ["gaia", "prompt", "hello", "--model", "Flag-GGUF"]
        )
        from gaia.cli import main

        main()
        assert captured["kwargs"].get("model") == "Flag-GGUF"

    def test_no_config_leaves_model_unset(self, monkeypatch, tmp_path):
        # No config file → no injection; downstream uses its built-in default.
        from gaia import config as config_mod

        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)

        captured = self._capture_run_cli(monkeypatch)
        monkeypatch.setattr(sys, "argv", ["gaia", "prompt", "hello"])
        from gaia.cli import main

        main()
        # None is filtered out of kwargs, so the key is simply absent.
        assert "model" not in captured["kwargs"]

    @pytest.mark.parametrize(
        "options,expected",
        [
            ([], "Configured-GGUF"),
            (["--model", "Flag-GGUF"], "Flag-GGUF"),
            (["--device", "npu"], "NPU-model"),
        ],
        ids=["default", "explicit-model", "explicit-device"],
    )
    def test_chat_native_model_selection(
        self, monkeypatch, tmp_path, options, expected
    ):
        from gaia import cli, harness_cli
        from gaia.config import GaiaConfig

        config_path = tmp_path / "config.json"
        GaiaConfig(default_model="Configured-GGUF").save(config_path)
        binary = tmp_path / "gaiacpp"
        launch = Mock(return_value=0)
        resolve_device = Mock(return_value=("npu", "NPU-model"))
        monkeypatch.setattr(cli, "resolve_device_run", resolve_device)
        monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: binary)
        monkeypatch.setattr(harness_cli, "run_program", launch)
        with pytest.raises(SystemExit) as stopped:
            cli.main(
                [
                    "chat",
                    "--config",
                    str(config_path),
                    "--no-lemonade-check",
                    "--query",
                    "hi",
                    *options,
                ]
            )
        assert stopped.value.code == 0
        launch.assert_called_once_with(
            [str(binary), "--model", expected, "-p", "--deny-gated", "--", "hi"]
        )
        if "--device" in options:
            resolve_device.assert_called_once()
            assert resolve_device.call_args.args[:2] == ("npu", True)
        else:
            resolve_device.assert_not_called()

    def test_corrupt_config_fails_loudly_on_model_command(
        self, monkeypatch, tmp_path, capsys
    ):
        # A corrupt config must abort a model-bearing command loudly, not
        # silently fall through to the built-in default.
        from gaia import config as config_mod

        bad = tmp_path / "config.json"
        bad.write_text("not valid json{{{")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", bad)
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)

        self._capture_run_cli(monkeypatch)
        monkeypatch.setattr(sys, "argv", ["gaia", "prompt", "hello"])
        from gaia.cli import main

        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code != 0
        assert str(bad) in capsys.readouterr().err

    def test_llm_uses_config_default_model(self, monkeypatch, tmp_path):
        # `gaia llm` is dispatched separately from run_cli, so capture the
        # model at the llm-app boundary instead.
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)
        GaiaConfig(default_model="Configured-GGUF").save()

        monkeypatch.setattr(
            "gaia.cli.initialize_lemonade_for_agent", lambda **kw: (True, None)
        )
        captured = {}

        def fake_llm(**kwargs):
            captured.update(kwargs)
            return "ok"

        monkeypatch.setattr("gaia.apps.llm.app.main", fake_llm)
        monkeypatch.setattr(sys, "argv", ["gaia", "llm", "hello"])
        from gaia.cli import main

        main()
        assert captured.get("model") == "Configured-GGUF"


# ── Config-file location is overridable via environment variables ─────────


class TestConfigPathEnvOverride:
    def test_env_overrides_file_path(self, tmp_path, monkeypatch, reload_module):
        target = tmp_path / "custom" / "myconfig.json"
        monkeypatch.setenv("GAIA_CONFIG_FILE", str(target))

        from gaia import config as config_mod

        config_mod = reload_module(config_mod)
        assert config_mod.GAIA_CONFIG_FILE == target
        config_mod.GaiaConfig(default_model="Env-GGUF").save()
        assert target.exists()
        assert config_mod.GaiaConfig.load().default_model == "Env-GGUF"

    def test_env_dir_override(self, tmp_path, monkeypatch, reload_module):
        monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path / "cfgdir"))
        # GAIA_CONFIG_FILE outranks the dir; the root conftest sets it.
        monkeypatch.delenv("GAIA_CONFIG_FILE", raising=False)

        from gaia import config as config_mod

        config_mod = reload_module(config_mod)
        assert config_mod.GAIA_CONFIG_FILE == tmp_path / "cfgdir" / "config.json"


# ── `--config PATH` flag points at an explicit config file ────────────────


class TestConfigFlag:
    def test_set_get_show_use_custom_path(self, monkeypatch, tmp_path, capsys):
        custom = tmp_path / "custom.json"

        _run_main(
            [
                "config",
                "set",
                "default_model",
                "Flag-Path-GGUF",
                "--config",
                str(custom),
            ],
            monkeypatch,
            tmp_path,
        )
        # Written to the --config path, NOT the default location.
        assert json.loads(custom.read_text())["default_model"] == "Flag-Path-GGUF"
        assert not (tmp_path / "config.json").exists()

        _run_main(
            ["config", "get", "default_model", "--config", str(custom)],
            monkeypatch,
            tmp_path,
        )
        assert "Flag-Path-GGUF" in capsys.readouterr().out

        _run_main(["config", "show", "--config", str(custom)], monkeypatch, tmp_path)
        assert str(custom) in capsys.readouterr().out

    def test_flag_injects_model_for_prompt(self, monkeypatch, tmp_path):
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        # Custom file has the model; the *default* location is empty, so the
        # injected model can only have come from --config.
        custom = tmp_path / "custom.json"
        GaiaConfig(default_model="Flag-Path-GGUF").save(custom)
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "default.json")
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", tmp_path)

        captured = {}

        def fake_run_cli(action, **kwargs):
            captured["kwargs"] = kwargs

        monkeypatch.setattr("gaia.cli.run_cli", fake_run_cli)
        monkeypatch.setattr(
            sys, "argv", ["gaia", "prompt", "hi", "--config", str(custom)]
        )
        from gaia.cli import main

        main()
        assert captured["kwargs"].get("model") == "Flag-Path-GGUF"
        # --config is consumed for resolution, not forwarded as a runtime param.
        assert "config" not in captured["kwargs"]

    def test_flag_overrides_env_and_default(self, monkeypatch, tmp_path, capsys):
        # --config wins over GAIA_CONFIG_FILE for `gaia config` operations.
        from gaia import config as config_mod
        from gaia.config import GaiaConfig

        env_file = tmp_path / "env.json"
        GaiaConfig(default_model="Env-GGUF").save(env_file)
        custom = tmp_path / "flag.json"
        GaiaConfig(default_model="Flag-GGUF").save(custom)
        monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", env_file)

        monkeypatch.setattr(
            sys,
            "argv",
            ["gaia", "config", "get", "default_model", "--config", str(custom)],
        )
        from gaia.cli import main

        main()
        assert "Flag-GGUF" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# full_access — the one setting that turns confirmation prompts off
# ---------------------------------------------------------------------------


class TestFullAccessSetting:
    """A true/false setting the CLI only ever hands strings to."""

    @staticmethod
    def _cfg():
        from gaia.config import GaiaConfig

        return GaiaConfig

    @staticmethod
    def _err():
        from gaia.config import GaiaConfigError

        return GaiaConfigError

    def test_off_by_default(self):
        assert self._cfg()().full_access is False

    def test_absent_from_config_reads_as_off(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text('{"profile": "chat"}', encoding="utf-8")
        assert self._cfg().load(path).full_access is False

    @pytest.mark.parametrize(
        "word,expected",
        [
            ("true", True),
            ("yes", True),
            ("on", True),
            ("1", True),
            ("TRUE", True),
            ("On", True),
            ("false", False),
            ("no", False),
            ("off", False),
            ("0", False),
            ("FALSE", False),
            ("Off", False),
        ],
    )
    def test_words_mean_what_they_say(self, word, expected):
        config = self._cfg()()
        config.set("full_access", word)
        assert config.full_access is expected

    def test_the_word_false_does_not_enable_it(self):
        """`gaia config set full_access false` must not turn prompts OFF.

        Every CLI value arrives as a string, and a bare ``setattr`` would store
        ``"false"`` — truthy — so the setting meant to disable full access
        would enable it. That is the worst possible direction for this
        particular field to fail in.
        """
        config = self._cfg()()
        config.set("full_access", "false")
        assert config.full_access is False
        assert bool(config.full_access) is False

    @pytest.mark.parametrize("junk", ["maybe", "", "2", "tru", "y e s"])
    def test_an_unreadable_value_is_refused_not_guessed(self, junk):
        with pytest.raises(self._err(), match="true/false"):
            self._cfg()().set("full_access", junk)

    @pytest.mark.parametrize(
        "raw", ['"yes"', '"true"', '"no"', '"false"', '"sometimes"', "1", "0", "null"]
    )
    def test_a_hand_edited_non_boolean_fails_loudly_on_load(self, tmp_path, raw):
        """Strict on disk, like the TUI's reader, so the two never disagree.

        The TUI reads anything but a JSON boolean as off; reading ``"yes"`` as
        on here would give opposite answers from one file.
        """
        path = tmp_path / "config.json"
        path.write_text(f'{{"full_access": {raw}}}', encoding="utf-8")
        with pytest.raises(self._err(), match="must be true or false"):
            self._cfg().load(path)

    @pytest.mark.parametrize("raw,expected", [("true", True), ("false", False)])
    def test_a_json_boolean_loads_as_itself(self, tmp_path, raw, expected):
        path = tmp_path / "config.json"
        path.write_text(f'{{"full_access": {raw}}}', encoding="utf-8")
        assert self._cfg().load(path).full_access is expected

    def test_round_trips_through_the_file(self, tmp_path):
        path = tmp_path / "config.json"
        config = self._cfg()()
        config.set("full_access", "true")
        config.save(path)
        assert self._cfg().load(path).full_access is True

        config.set("full_access", "off")
        config.save(path)
        assert self._cfg().load(path).full_access is False

    def test_it_is_a_listed_config_key(self):
        """So `gaia config set` accepts it and `gaia config show` prints it."""
        assert "full_access" in self._cfg().field_names()


# ---------------------------------------------------------------------------
# last_provider / last_model — the TUI's remembered model choice
# ---------------------------------------------------------------------------


class TestLastModelSetting:
    """The TUI writes these; `gaia config` must keep and show them."""

    @staticmethod
    def _cfg():
        from gaia.config import GaiaConfig

        return GaiaConfig

    def test_unset_by_default(self):
        config = self._cfg()()
        assert config.last_provider is None and config.last_model is None

    def test_listed_so_gaia_config_can_show_and_clear_them(self):
        names = self._cfg().field_names()
        assert "last_provider" in names and "last_model" in names

    def test_a_save_from_python_keeps_the_tui_choice(self, tmp_path):
        """GaiaConfig.save writes declared fields only, so undeclared keys vanish."""
        path = tmp_path / "config.json"
        path.write_text(
            '{"last_provider": "fireworks", '
            '"last_model": "fireworks.deepseek-v4p1-flash-1214"}',
            encoding="utf-8",
        )
        config = self._cfg().load(path)
        config.set("default_device", "npu")
        config.save(path)
        reloaded = self._cfg().load(path)
        assert reloaded.last_provider == "fireworks"
        assert reloaded.last_model == "fireworks.deepseek-v4p1-flash-1214"
