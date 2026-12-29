# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia init` downloads what the user chose, from every starting state (#6226).

Two users found `gaia init` pulling models they did not want next to the ones
their Lemonade already had; one runs only FLM (NPU) models. These tests start
from the states users are really in: an empty Lemonade, one that already has
everything, an FLM-only one, and a saved skip. Lemonade is faked at the client
boundary, and what each test asserts is the pull request that would reach it,
not just that a pull happened.
"""

import json
from unittest.mock import patch

import pytest

import gaia.config
import gaia.sd.settings  # noqa: F401  # loaded before the fixture fakes LemonadeClient
from gaia.installer import model_choice
from gaia.installer.init_command import InitCommand
from gaia.llm import lemonade_client
from gaia.llm.gpu_memory import GB_PER_GIB
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_CHECKPOINT,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    LOOM_DEFAULT_MODEL_NAME,
    NPU_DEFAULT_MODEL_NAME,
    RETIRED_LARGE_DEFAULT_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
    LemonadeClient,
)
from gaia.ui import setup_plan as sp

GB = 1_000_000_000
FLM = "gemma4-it-e4b-FLM"  # the tested NPU build; the E2B one is withheld
EMBEDDER = DEFAULT_EMBEDDING_MODEL.removeprefix("user.")
# Not this PC, so no probe reads this machine's real free memory.
URL = "http://lemonade.test:13305/api/v1"


class FakeLemonade(LemonadeClient):
    """A Lemonade Server whose catalog and disk the test chooses.

    ``pulls`` records each ``/pull`` the real ``ensure_model_downloaded``
    sends: the model name and the registration fields beside it.
    """

    def __init__(
        self, store, downloaded=(), vram_gb=12, free_gb=500.0, extra=(), npu=False
    ):
        super().__init__(base_url=URL, verbose=False)
        self.store, self.vram_gb, self.free_gb = str(store), vram_gb, free_gb
        self.npu = npu
        self.entries = {
            m: {
                "id": m,
                "size": size,
                "downloaded": False,
                "labels": labels,
                "recipe": recipe,
                # Lets init look for what an earlier, interrupted pull left.
                "checkpoint": f"org/{m}:Q4",
            }
            for m, size, labels, recipe in (
                (LARGE_DEFAULT_MODEL_NAME, 37.1, [], "llamacpp"),
                (DEFAULT_MODEL_NAME, 5.97, ["vision"], "llamacpp"),
                (SMALL_DEFAULT_MODEL_NAME, 3.58, ["vision"], "llamacpp"),
                (TINY_DEFAULT_MODEL_NAME, 2.01, ["vision"], "llamacpp"),
                (EMBEDDER, 0.33, ["embeddings"], "llamacpp"),
                (FLM, 3.4, ["chat"], "flm"),
                *extra,
            )
        }
        for m in downloaded:
            self.entries[m]["downloaded"] = True
        self.pulls = []
        self.deleted = []

    def health_check(self):
        return {"status": "ok", "version": "2026.50.3"}

    def get_system_info(self, timeout=None):
        devices = {"amd_igpu": {"available": True, "vram_gb": self.vram_gb}}
        info = {
            "devices": devices,
            "model_storage": {"free_bytes": self.free_gb * GB, "path": self.store},
        }
        if self.npu:
            devices["amd_npu"] = {"available": True, "family": "XDNA2"}
            info["Physical Memory"] = "64 GB"
        return info

    def list_models(self, show_all=False):
        return {"data": [dict(e) for e in self.entries.values()]}

    def check_model_available(self, model_id):
        entry = self._entry(model_id)
        return bool(entry and entry["downloaded"])

    def pull_model_stream(self, model_name, **fields):
        self.pulls.append(
            (model_name, {k: v for k, v in fields.items() if v is not None})
        )
        entry = self._entry(model_name)
        size = int(entry["size"] * GB) if entry else GB
        yield {
            "event": "progress",
            "file": "model.gguf",
            "bytes_downloaded": size,
            "bytes_total": size,
            "percent": 100,
        }
        if entry:
            entry["downloaded"] = True
        yield {"event": "complete", "percent": 100}

    def delete_model(self, model_name, timeout=None):
        self.deleted.append(model_name)
        self._entry(model_name)["downloaded"] = False
        return {"status": "success"}

    def _entry(self, model_id):
        return next(
            (
                e
                for e in self.entries.values()
                if model_choice.ids_match(e["id"], model_id)
            ),
            None,
        )


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A fresh user: temp HOME and ~/.gaia, an empty config, no saved server."""
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf"))
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    config = tmp_path / "gaia" / "config.json"
    config.parent.mkdir()
    monkeypatch.setattr(gaia.config, "GAIA_CONFIG_FILE", config)
    return config


@pytest.fixture
def lemonade(monkeypatch, tmp_path):
    """Point init and the setup plan at a :class:`FakeLemonade`."""
    # These tests exercise model selection; keep the independent flagship
    # installation prerequisite satisfied unless a readiness test opts into it.
    monkeypatch.setattr("gaia.installer.init_command._native_agent_ready", lambda: True)
    monkeypatch.setattr(InitCommand, "_is_hub_agent_available", lambda *_: True)
    store = tmp_path / "hub"
    store.mkdir()

    def use(**kwargs):
        fake = FakeLemonade(store, **kwargs)
        monkeypatch.setattr(lemonade_client, "LemonadeClient", lambda *a, **k: fake)
        monkeypatch.setattr(sp, "_client", lambda url: fake)
        monkeypatch.setattr(sp, "_lemonade", lambda: {"mode": "gaia", "url": URL})
        return fake

    return use


def _download(cmd):
    return cmd._download_models()


def _pulled(fake):
    return [name for name, _ in fake.pulls]


def _config(home):
    return json.loads(home.read_text()) if home.exists() else {}


# ── starting states ────────────────────────────────────────────────────────


def test_cold_lemonade_pulls_the_plan_with_requests_lemonade_accepts(lemonade):
    fake = lemonade()
    assert _download(InitCommand(profile="gaia", yes=True))
    assert fake.pulls == [
        # A built-in: by name only. A recipe here 400s on a fresh pull (#1655).
        (DEFAULT_MODEL_NAME, {}),
        (
            DEFAULT_EMBEDDING_MODEL,
            {
                "checkpoint": DEFAULT_EMBEDDING_CHECKPOINT,
                "recipe": "llamacpp",
                "embedding": True,
            },
        ),
    ]


def test_warm_lemonade_pulls_nothing_and_asks_nothing(lemonade, monkeypatch):
    fake = lemonade(downloaded=[DEFAULT_MODEL_NAME, EMBEDDER])
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted"))
    assert _download(InitCommand(profile="gaia"))
    assert fake.pulls == []


def test_flm_only_user_picks_their_npu_model_and_gets_no_gguf_chat_model(
    lemonade, home, capsys
):
    fake = lemonade(downloaded=[FLM], npu=True)
    # Already chats on it: GAIA offers an NPU build it hasn't proven only then.
    home.write_text(json.dumps({"last_model": FLM}))
    sp.choose_chat_model(FLM)
    assert _config(home)["default_model"] == FLM

    assert _download(InitCommand(profile="gaia", yes=True))
    assert _pulled(fake) == [DEFAULT_EMBEDDING_MODEL]
    out = capsys.readouterr().out
    assert f"Not downloading {DEFAULT_MODEL_NAME}" in out


def test_flm_only_user_who_also_skips_the_embedder_downloads_nothing(lemonade, home):
    fake = lemonade(downloaded=[FLM], npu=True)
    home.write_text(json.dumps({"last_model": FLM}))
    sp.choose_chat_model(FLM)
    sp.set_model_skipped(DEFAULT_EMBEDDING_MODEL, True)
    assert _download(InitCommand(profile="gaia", yes=True))
    assert fake.pulls == []


def test_skipping_gemma_beside_a_larger_chat_model_says_vision_stops(
    lemonade, home, capsys, monkeypatch
):
    from gaia.llm.model_fit import FreeMemory

    monkeypatch.setattr(
        lemonade_client, "_free_memory_snapshot", lambda url: (FreeMemory(90, 90), {})
    )
    fake = lemonade(vram_gb=96)
    home.write_text(json.dumps({"skipped_models": [DEFAULT_MODEL_NAME]}))

    cmd = InitCommand(profile="gaia", yes=True, progress_json=True)
    assert _download(cmd)
    assert _pulled(fake) == [DEFAULT_EMBEDDING_MODEL, LARGE_DEFAULT_MODEL_NAME]
    out = capsys.readouterr().out
    assert "can't read images or screenshots" in out
    plan = next(
        json.loads(line)
        for line in out.splitlines()
        if line.startswith('{"event": "plan"')
    )
    assert plan["skipped"] == [DEFAULT_MODEL_NAME]
    assert [m["id"] for m in plan["models"]] == [
        DEFAULT_EMBEDDING_MODEL,
        LARGE_DEFAULT_MODEL_NAME,
    ]


def test_declining_gemma_on_a_small_pc_leaves_no_chat_model_and_says_so(
    lemonade, home, capsys
):
    fake = lemonade()
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    cmd = InitCommand(profile="gaia", yes=True)
    # Same verdict as `gaia init --check`: no chat model is a failed setup.
    assert not _download(cmd)
    assert _pulled(fake) == [DEFAULT_EMBEDDING_MODEL]
    out = capsys.readouterr().out
    assert "no local chat model" in out and "images" in out
    assert f"No local chat model: {DEFAULT_MODEL_NAME} is skipped" in out
    # Nothing downloaded for chat, so nothing becomes everyone's default.
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.default_model is None


def test_download_model_takes_a_skip_back(lemonade, home):
    fake = lemonade()
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    sp.set_model_skipped(DEFAULT_MODEL_NAME, False)
    assert _config(home)["skipped_models"] == []
    assert _download(InitCommand(profile="gaia", yes=True))
    assert DEFAULT_MODEL_NAME in _pulled(fake)


# ── non-interactive runs are unchanged ─────────────────────────────────────


def test_no_tty_without_yes_still_refuses(monkeypatch, capsys):
    monkeypatch.setattr("gaia.installer.init_command.stdin_is_tty", lambda: False)
    assert InitCommand(profile="gaia").run() == 1
    assert "--yes" in capsys.readouterr().err


def test_yes_never_reads_stdin(lemonade, monkeypatch):
    fake = lemonade()
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted"))
    assert _download(InitCommand(profile="gaia", yes=True))
    assert _pulled(fake) == [DEFAULT_MODEL_NAME, DEFAULT_EMBEDDING_MODEL]


def test_too_little_disk_under_yes_still_stops(lemonade):
    fake = lemonade(free_gb=1.0)
    assert not _download(InitCommand(profile="gaia", yes=True))
    assert fake.pulls == []


def test_allow_low_disk_downloads_anyway(lemonade, capsys):
    fake = lemonade(free_gb=1.0)
    assert _download(InitCommand(profile="gaia", yes=True, allow_low_disk=True))
    assert _pulled(fake) == [DEFAULT_MODEL_NAME, DEFAULT_EMBEDDING_MODEL]
    assert "--allow-low-disk" in capsys.readouterr().out


# ── adversarial ────────────────────────────────────────────────────────────


def test_eof_at_the_prompt_downloads_nothing(lemonade, monkeypatch):
    fake = lemonade()

    def eof(*_a):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert _download(InitCommand(profile="gaia"))
    assert fake.pulls == []


@pytest.mark.parametrize("answer", ["maybe", "nope", "2", "\x1b[A"])
def test_an_unrecognised_answer_downloads_nothing(lemonade, monkeypatch, answer):
    fake = lemonade()
    monkeypatch.setattr("builtins.input", lambda *a: answer)
    assert _download(InitCommand(profile="gaia"))
    assert fake.pulls == []


@pytest.mark.parametrize(
    "model_id",
    [
        "made-up-model-GGUF",  # nowhere
        EMBEDDER,  # downloaded, but not a chat model
        "Qwen3-0.6B-GGUF",  # in Lemonade's catalog, never downloaded, unknown to GAIA
        "",
    ],
)
def test_a_chat_model_that_is_not_there_is_refused_and_nothing_is_saved(
    lemonade, home, model_id
):
    lemonade(
        downloaded=[EMBEDDER],
        extra=[("Qwen3-0.6B-GGUF", 0.4, [], "llamacpp")],
    )
    with pytest.raises(sp.SetupPlanError):
        sp.choose_chat_model(model_id)
    assert "default_model" not in _config(home)


def test_a_model_too_big_for_this_pc_needs_confirming(lemonade, home):
    lemonade(vram_gb=12)
    with pytest.raises(sp.NeedsAcknowledgement) as ask:
        sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME)
    assert ask.value.detail["code"] == "no_fit"
    assert ask.value.detail["capacity_gb"] == round(12 * GB_PER_GIB, 1)
    assert ask.value.detail["need_gb"] > 23
    assert "default_model" not in _config(home)
    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert _config(home)["default_model"] == LARGE_DEFAULT_MODEL_NAME


def test_large_model_chosen_on_a_busy_pc_is_kept_and_downloaded(
    lemonade, home, monkeypatch
):
    """Capacity picks Qwen, free memory picks Gemma; the user's Qwen must stick."""
    from gaia.installer.init_command import resolve_init_chat_model
    from gaia.llm.model_fit import FreeMemory

    monkeypatch.setattr(
        lemonade_client, "_free_memory_snapshot", lambda url: (FreeMemory(10, 10), {})
    )
    fake = lemonade(vram_gb=48)
    # Free memory is only judged on a local server; the snapshot itself is faked.
    fake.base_url = "http://127.0.0.1:9/api/v1"
    assert (
        lemonade_client.recommend_default_chat_model(fake, judge_free_memory=False)[0]
        == LARGE_DEFAULT_MODEL_NAME
    )
    assert lemonade_client.recommend_default_chat_model(fake)[0] == DEFAULT_MODEL_NAME
    with pytest.raises(sp.NeedsAcknowledgement, match="free memory"):
        sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME)

    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert _config(home)["default_model"] == LARGE_DEFAULT_MODEL_NAME
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=True)
    assert (choice.model_id, choice.user_set) == (LARGE_DEFAULT_MODEL_NAME, True)
    assert _download(InitCommand(profile="gaia", yes=True))
    assert LARGE_DEFAULT_MODEL_NAME in _pulled(fake)
    assert DEFAULT_MODEL_NAME not in _pulled(fake)


def test_skipping_a_model_setup_does_not_download_is_refused(lemonade, home):
    lemonade()
    with pytest.raises(sp.SetupPlanError, match="nothing to skip"):
        sp.set_model_skipped("SDXL-Turbo", True)
    assert "skipped_models" not in _config(home)


def test_a_hand_broken_skip_list_stops_init_before_any_download(lemonade, home):
    fake = lemonade()
    home.write_text(json.dumps({"skipped_models": DEFAULT_MODEL_NAME}))
    with pytest.raises(gaia.config.GaiaConfigError, match="skipped_models"):
        InitCommand(profile="gaia", yes=True)
    assert fake.pulls == []


def test_check_does_not_count_a_skipped_model_as_missing(lemonade, home, monkeypatch):
    """Gemma only does vision beside a user-chosen chat model; skipping it is fine."""
    from gaia.installer.init_command import check_setup_status

    lemonade(downloaded=[EMBEDDER, FLM])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text(json.dumps({"default_model": FLM}))
    assert check_setup_status("gaia").ready
    lemonade(downloaded=[EMBEDDER])
    home.write_text(json.dumps({"skipped_models": [DEFAULT_EMBEDDING_MODEL]}))
    assert not check_setup_status("gaia").ready


def test_check_accepts_the_local_model_picked_after_a_cloud_setup(
    lemonade, home, monkeypatch
):
    """Cloud setup sets no default_model; the local model picked later counts."""
    from gaia.installer.init_command import check_setup_status

    lemonade(downloaded=[EMBEDDER, FLM])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text(json.dumps({"last_provider": "local", "last_model": FLM}))
    assert check_setup_status("gaia").ready


def test_npu_profile_ignores_a_downloaded_gpu_last_model(lemonade, home, monkeypatch):
    """An NPU setup must not silently select the GPU model from the last chat."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME, FLM], npu=True)
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text(
        json.dumps({"last_provider": "local", "last_model": DEFAULT_MODEL_NAME})
    )

    choice = resolve_init_chat_model(
        fake, reset_corrupt=False, enforce_fit=True, profile="npu"
    )
    assert choice.model_id == NPU_DEFAULT_MODEL_NAME
    assert choice.user_set is False
    assert InitCommand(profile="npu", yes=True)._chat_model(fake) == choice.model_id

    # The guard drops only GPU models, not every saved one.
    home.write_text(json.dumps({"last_provider": "local", "last_model": FLM}))
    choice = resolve_init_chat_model(
        fake, reset_corrupt=False, enforce_fit=True, profile="npu"
    )
    assert (choice.model_id, choice.user_set) == (FLM, True)


def test_init_keeps_the_local_model_picked_after_a_cloud_setup(lemonade, home):
    """`gaia init` must agree with the check and not pull the hardware default."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(downloaded=[EMBEDDER, FLM])
    home.write_text(json.dumps({"last_provider": "local", "last_model": FLM}))
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=True)
    assert (choice.model_id, choice.user_set) == (FLM, True)
    assert _download(InitCommand(profile="gaia", yes=True))
    assert DEFAULT_MODEL_NAME not in _pulled(fake)
    assert LARGE_DEFAULT_MODEL_NAME not in _pulled(fake)


def test_check_ignores_a_last_model_that_is_not_downloaded_or_not_local(
    lemonade, home, monkeypatch
):
    from gaia.installer.init_command import check_setup_status

    lemonade(downloaded=[EMBEDDER])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text(json.dumps({"last_provider": "local", "last_model": FLM}))
    assert not check_setup_status("gaia").ready
    lemonade(downloaded=[EMBEDDER, FLM])
    home.write_text(json.dumps({"last_provider": "fireworks", "last_model": FLM}))
    assert not check_setup_status("gaia").ready


def test_check_says_there_is_no_chat_model_when_the_chat_model_is_skipped(
    lemonade, home, monkeypatch
):
    """Ready here would let the first chat make Lemonade pull the skipped model."""
    from gaia.installer.init_command import check_setup_status

    lemonade(downloaded=[EMBEDDER])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text(json.dumps({"skipped_models": [DEFAULT_MODEL_NAME]}))
    status = check_setup_status("gaia")
    assert not status.ready
    assert status.reasons == [
        f"No local chat model: {DEFAULT_MODEL_NAME} is skipped. Pick another chat "
        "model (`gaia init --use-model`) or a cloud provider"
    ]
    # A cloud-backed session needs no local chat model.
    assert check_setup_status("gaia", skip_chat_model=True).ready


@pytest.mark.parametrize(
    "profile, skipped, expected",
    [
        ("sd", [], DEFAULT_MODEL_NAME),
        ("sd", [DEFAULT_MODEL_NAME], None),
        ("minimal", [], DEFAULT_MODEL_NAME),
        ("minimal", [DEFAULT_MODEL_NAME], None),
        ("vlm", [], DEFAULT_MODEL_NAME),
        ("vlm", [DEFAULT_MODEL_NAME], None),
        ("gaia", [], LARGE_DEFAULT_MODEL_NAME),
    ],
)
def test_verify_uses_the_chat_model_in_the_download_plan(
    profile, skipped, expected, lemonade, home, monkeypatch
):
    """A large PC can run Qwen, but some profiles always install Gemma."""
    from gaia.llm import lemonade_manager
    from gaia.llm.model_fit import FreeMemory

    monkeypatch.setattr(
        lemonade_client, "_free_memory_snapshot", lambda url: (FreeMemory(90, 90), {})
    )
    home.write_text(json.dumps({"skipped_models": skipped}))
    fake = lemonade(
        vram_gb=96,
        extra=[("SDXL-Turbo", 6.5, [], "sd-cpp")],
        downloaded=[
            "SDXL-Turbo",
            DEFAULT_MODEL_NAME,
            LARGE_DEFAULT_MODEL_NAME,
            EMBEDDER,
        ],
    )
    cmd = InitCommand(profile=profile, yes=True)
    plan = cmd._models_to_ensure(fake)
    with (
        patch.object(
            lemonade_manager.LemonadeManager, "ensure_ready", return_value=True
        ) as ready,
        patch.object(cmd, "_test_model_inference", return_value=(True, None)) as tried,
        patch.object(cmd, "_test_vision", return_value=(True, None)) as vision,
    ):
        assert cmd._verify_setup()

    assert [c.args[1] for c in tried.call_args_list] == plan
    if expected is None:
        assert plan == (["SDXL-Turbo"] if profile == "sd" else [])
        assert cmd._vision_test_model(fake) is None
        ready.assert_not_called()
        vision.assert_not_called()
    else:
        assert expected in plan
        ready.assert_called_once()
        assert ready.call_args.kwargs["model"] == expected
        vision.assert_called_once_with(fake, expected)


@pytest.mark.parametrize(
    "vision, expected",
    [(DEFAULT_MODEL_NAME, None), (LARGE_DEFAULT_MODEL_NAME, LARGE_DEFAULT_MODEL_NAME)],
)
def test_sd_verification_honors_a_skip_for_the_selected_vision_model(
    vision, expected, lemonade, home
):
    home.write_text(
        json.dumps({"vision_model": vision, "skipped_models": [DEFAULT_MODEL_NAME]})
    )
    fake = lemonade(
        extra=[("SDXL-Turbo", 6.5, [], "sd-cpp")],
        downloaded=["SDXL-Turbo", DEFAULT_MODEL_NAME, LARGE_DEFAULT_MODEL_NAME],
    )
    cmd = InitCommand(profile="sd", yes=True)
    assert cmd._models_to_ensure(fake) == ["SDXL-Turbo"]
    with (
        patch.object(cmd, "_test_model_inference", return_value=(True, None)),
        patch.object(cmd, "_test_vision", return_value=(True, None)) as tested,
    ):
        assert cmd._verify_setup()
    if expected is None:
        tested.assert_not_called()
    else:
        tested.assert_called_once_with(fake, expected)


def test_verify_never_loads_a_skipped_chat_model(lemonade, home, monkeypatch):
    """Loading a model Lemonade lacks makes it pull the model, unasked."""
    from gaia.llm import lemonade_manager

    lemonade(downloaded=[EMBEDDER])
    home.write_text(json.dumps({"skipped_models": [DEFAULT_MODEL_NAME]}))
    monkeypatch.setattr(
        lemonade_manager.LemonadeManager,
        "ensure_ready",
        lambda *a, **k: pytest.fail("loaded the skipped chat model"),
    )
    cmd = InitCommand(profile="gaia", yes=True)
    with patch.object(cmd, "_test_model_inference", return_value=(True, None)) as tried:
        cmd._verify_setup()
    assert all(c.args[1] != DEFAULT_MODEL_NAME for c in tried.call_args_list)


def test_download_model_fetches_vision_for_a_user_whose_chat_model_replaced_it(
    lemonade, home
):
    """The caveat says `gaia init --download-model Gemma`; it must work."""
    fake = lemonade(downloaded=[FLM, EMBEDDER], npu=True)
    sp.choose_chat_model(FLM)
    cmd = InitCommand(profile="gaia", yes=True, extra_models=[DEFAULT_MODEL_NAME])
    assert _download(cmd)
    assert fake.pulls == [(DEFAULT_MODEL_NAME, {})]


def test_every_model_skipped_fails_loudly_and_still_sends_the_plan(
    lemonade, home, capsys
):
    fake = lemonade()
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    sp.set_model_skipped(DEFAULT_EMBEDDING_MODEL, True)
    cmd = InitCommand(profile="gaia", yes=True, progress_json=True)
    assert not _download(cmd)
    assert fake.pulls == []
    out = capsys.readouterr().out
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    plan = next(e for e in events if e["event"] == "plan")
    assert plan["models"] == [] and set(plan["skipped"]) == {
        DEFAULT_MODEL_NAME,
        DEFAULT_EMBEDDING_MODEL,
    }
    error = next(e for e in events if e["event"] == "error")
    assert "No local chat model" in error["message"]
    assert "initialization complete" not in out.lower()


def test_npu_profile_can_skip_its_own_flm_model(lemonade, home):
    lemonade(npu=True, extra=[(NPU_DEFAULT_MODEL_NAME, 9.1, ["chat"], "flm")])
    with pytest.raises(sp.UnknownModel):
        # Not one of the gaia profile's models.
        sp.set_model_skipped(NPU_DEFAULT_MODEL_NAME, True)
    sp.set_model_skipped(NPU_DEFAULT_MODEL_NAME, True, profile="npu")
    assert _config(home)["skipped_models"] == [NPU_DEFAULT_MODEL_NAME]


def test_npu_plan_on_a_pc_without_an_npu_says_so(lemonade, home):
    lemonade()
    with pytest.raises(sp.SetupPlanError, match="no available AMD NPU"):
        sp.build_plan("npu")


def test_download_later_with_the_chat_model_skipped_succeeds_on_its_own_pull(
    lemonade, home, capsys
):
    """`--download-model X` is judged on X; readiness stays `--check`'s job."""
    fake = lemonade(downloaded=[EMBEDDER])
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    cmd = InitCommand(profile="gaia", yes=True, extra_models=[LARGE_DEFAULT_MODEL_NAME])
    assert _download(cmd)
    assert _pulled(fake) == [LARGE_DEFAULT_MODEL_NAME]
    assert "No local chat model" in capsys.readouterr().out


def test_download_later_still_fails_when_its_own_pull_fails(lemonade, home):
    fake = lemonade(downloaded=[EMBEDDER])
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)

    def broken(model_name, **_fields):
        yield {"event": "error", "error": "checkpoint not found"}

    fake.pull_model_stream = broken
    cmd = InitCommand(profile="gaia", yes=True, extra_models=[LARGE_DEFAULT_MODEL_NAME])
    assert not _download(cmd)


def test_the_chat_model_line_counts_the_memory_kept_for_other_apps(monkeypatch):
    """A 16 GB laptop's headline must agree with the reasons under it: 6 GB, not 10."""
    from gaia.installer import init_command
    from gaia.llm.model_fit import MachineCapacity

    laptop = MachineCapacity(
        memory_gb=10.0,
        memory_source="AMD iGPU",
        disk_free_gb=500.0,
        installed_ram_gb=16.0,
        carve_out_gb=4.0,
    )
    choice = init_command.ChatModelChoice(
        model_id=TINY_DEFAULT_MODEL_NAME, user_set=False, skipped=[], capacity=laptop
    )
    monkeypatch.setattr(init_command, "resolve_init_chat_model", lambda *a, **k: choice)
    cmd = InitCommand(profile="gaia", yes=True)
    said = []
    monkeypatch.setattr(cmd, "_print", lambda text, *a, **k: said.append(text))
    cmd._chat_model(object())
    assert said[0] == (
        f"   Chat model: {TINY_DEFAULT_MODEL_NAME} — this PC has 6 GB for models "
        "once 10 GB is kept for other apps (AMD iGPU)"
    )


def test_an_8gb_laptop_hears_the_risk_and_cloud_option(monkeypatch):
    from gaia.installer import init_command
    from gaia.llm.model_fit import MachineCapacity

    laptop = MachineCapacity(
        memory_gb=8.0,
        memory_source="AMD iGPU",
        disk_free_gb=500.0,
        installed_ram_gb=8.0,
        carve_out_gb=2.0,
    )
    choice = init_command.ChatModelChoice(
        model_id=TINY_DEFAULT_MODEL_NAME, user_set=False, skipped=[], capacity=laptop
    )
    monkeypatch.setattr(init_command, "resolve_init_chat_model", lambda *a, **k: choice)
    cmd = InitCommand(profile="gaia", yes=True)
    said = []
    monkeypatch.setattr(cmd, "_print", lambda text, *a, **k: said.append(text))
    cmd._chat_model(object())
    assert TINY_DEFAULT_MODEL_NAME in said[0]
    assert "0 GB for models" in said[0]
    assert "may slow down" in said[0]
    assert "cloud model" in said[0]


def _laptop16(monkeypatch):
    """This PC's pick is the 2B, as on a 16 GB laptop once other apps keep 10 GB."""
    from gaia.llm.model_fit import MachineCapacity

    laptop = MachineCapacity(
        memory_gb=10.0,
        memory_source="AMD iGPU",
        disk_free_gb=500.0,
        installed_ram_gb=16.0,
        carve_out_gb=4.0,
    )
    monkeypatch.setattr(
        lemonade_client,
        "recommend_default_chat_model",
        lambda client, judge_free_memory=True: (TINY_DEFAULT_MODEL_NAME, [], laptop),
    )


def test_an_update_keeps_gemma_on_a_small_pc_that_already_has_it(
    lemonade, home, monkeypatch
):
    """Older setups saved no choice when Gemma was every PC's default."""
    from gaia.installer.init_command import check_setup_status, resolve_init_chat_model

    _laptop16(monkeypatch)
    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)

    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)

    assert choice.model_id == DEFAULT_MODEL_NAME
    assert choice.kept_over == TINY_DEFAULT_MODEL_NAME
    assert check_setup_status("gaia").ready
    assert "default_model" not in _config(home)


def test_an_update_does_not_keep_a_gemma_that_cannot_fit(lemonade, home, monkeypatch):
    """An 8 GB laptop has about 4 GB for models; Gemma needs 8.5, so it gets the 2B."""
    from gaia.installer.init_command import resolve_init_chat_model
    from gaia.llm.model_fit import MachineCapacity

    laptop8 = MachineCapacity(
        memory_gb=4.0,
        memory_source="AMD iGPU",
        disk_free_gb=500.0,
        installed_ram_gb=8.0,
        carve_out_gb=0.5,
    )
    monkeypatch.setattr(
        lemonade_client,
        "recommend_default_chat_model",
        lambda client, judge_free_memory=True: (TINY_DEFAULT_MODEL_NAME, [], laptop8),
    )
    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)

    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)

    assert choice.model_id == TINY_DEFAULT_MODEL_NAME
    assert choice.kept_over is None


@pytest.mark.parametrize(
    ("memory_gb", "kept"),
    [(None, True), (8.0, False), (10.0, True)],
    ids=["memory-unknown", "8-of-16-gb", "10-of-16-gb"],
)
def test_gemma_is_kept_only_where_it_fits_or_memory_is_unknown(
    lemonade, home, monkeypatch, memory_gb, kept
):
    from gaia.installer.init_command import resolve_init_chat_model
    from gaia.llm.model_fit import MachineCapacity

    capacity = (
        None
        if memory_gb is None
        else MachineCapacity(
            memory_gb=memory_gb,
            memory_source="AMD iGPU",
            disk_free_gb=500.0,
            installed_ram_gb=16.0,
            carve_out_gb=4.0,
        )
    )
    monkeypatch.setattr(
        lemonade_client,
        "recommend_default_chat_model",
        lambda client, judge_free_memory=True: (TINY_DEFAULT_MODEL_NAME, [], capacity),
    )
    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)

    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)

    assert choice.model_id == (DEFAULT_MODEL_NAME if kept else TINY_DEFAULT_MODEL_NAME)
    assert choice.kept_over == (TINY_DEFAULT_MODEL_NAME if kept else None)


def test_a_new_small_pc_gets_the_2b(lemonade, home, monkeypatch):
    from gaia.installer.init_command import check_setup_status, resolve_init_chat_model

    _laptop16(monkeypatch)
    fake = lemonade(downloaded=[EMBEDDER])
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)

    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)

    assert choice.model_id == TINY_DEFAULT_MODEL_NAME and choice.kept_over is None
    status = check_setup_status("gaia")
    assert not status.ready
    assert any(TINY_DEFAULT_MODEL_NAME in r for r in status.reasons)


def test_a_saved_choice_beats_a_kept_gemma(lemonade, home, monkeypatch):
    from gaia.installer.init_command import resolve_init_chat_model

    _laptop16(monkeypatch)
    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME, TINY_DEFAULT_MODEL_NAME])
    home.write_text(json.dumps({"default_model": TINY_DEFAULT_MODEL_NAME}))

    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)

    assert choice.model_id == TINY_DEFAULT_MODEL_NAME and choice.user_set


def test_init_says_it_kept_gemma_and_how_to_switch(lemonade, home, monkeypatch):
    _laptop16(monkeypatch)
    fake = lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME])
    cmd = InitCommand(profile="gaia", yes=True)
    said = []
    monkeypatch.setattr(cmd, "_print", lambda text, *a, **k: said.append(text))

    assert cmd._chat_model(fake) == DEFAULT_MODEL_NAME
    assert said[0] == (
        f"   Chat model: {DEFAULT_MODEL_NAME} (already downloaded, kept). "
        f"{TINY_DEFAULT_MODEL_NAME} leaves other apps more memory on this PC: "
        f"`gaia init --use-model {TINY_DEFAULT_MODEL_NAME}`"
    )


def test_the_setup_screens_show_a_kept_gemma_as_the_users_own(
    lemonade, home, monkeypatch
):
    """Not "recommended", and no left-for-apps line worked out for the 2B."""
    _laptop16(monkeypatch)
    lemonade(downloaded=[EMBEDDER, DEFAULT_MODEL_NAME])

    plan = sp.build_plan(skip_chat_model=False)

    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["chat_model"]["user_set"] is True
    assert plan["recommended_model"] == TINY_DEFAULT_MODEL_NAME


# ── the read-aloud voice where GAIA hasn't proven it ───────────────────────

KOKORO = ("kokoro-v1", 0.34, ["tts"], "kokoro")


def _catalog_ids():
    return [e["id"] for e in sp.build_plan(skip_chat_model=False)["catalog"]]


def test_setup_offers_the_voice_where_it_is_proven(lemonade):
    lemonade(extra=[KOKORO])
    assert "kokoro-v1" in _catalog_ids()


def test_setup_does_not_offer_the_voice_on_a_mac(lemonade, monkeypatch):
    monkeypatch.setattr(gaia.config, "_current_platform", lambda: "darwin")
    fake = lemonade(extra=[KOKORO])
    assert "kokoro-v1" not in _catalog_ids()
    for choose in (
        lambda: sp.check_extra_models(["kokoro-v1"]),
        lambda: sp.set_model_skipped("kokoro-v1", False),
        lambda: sp.prepare_download("kokoro-v1"),
    ):
        with pytest.raises(sp.CantRunHere, match="aren't offered on macOS"):
            choose()
    assert fake.pulls == []


def test_a_voice_downloaded_before_it_was_withheld_stays_listed(lemonade, monkeypatch):
    """So Settings can still show and remove it; nothing re-downloads it."""
    monkeypatch.setattr(gaia.config, "_current_platform", lambda: "darwin")
    lemonade(extra=[KOKORO], downloaded=["kokoro-v1"])
    entry = next(
        e
        for e in sp.build_plan(skip_chat_model=False)["catalog"]
        if e["id"] == "kokoro-v1"
    )
    assert entry["downloaded"] is True and entry["planned"] is False


# ── the retired large default (Qwen3.6 -> Qwen4) ───────────────────────────

RETIRED = (RETIRED_LARGE_DEFAULT_MODEL_NAME, 23.3, ["vision"], "llamacpp")


def _saved(home, **fields):
    home.write_text(json.dumps(fields))


def test_a_saved_retired_default_moves_to_qwen4_where_it_fits(lemonade, home):
    """`gaia init` saved Qwen3.6 on every PC it picked it for; it reads as that pick."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(
        vram_gb=64,
        extra=[RETIRED],
        downloaded=[RETIRED_LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME, EMBEDDER],
    )
    _saved(
        home,
        default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME,
        last_model=RETIRED_LARGE_DEFAULT_MODEL_NAME,
    )
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=True)
    assert (choice.model_id, choice.user_set, choice.replaces) == (
        LARGE_DEFAULT_MODEL_NAME,
        False,
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
    )
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    # A built-in, pulled by name alone (#1655).
    assert fake.pulls == [(LARGE_DEFAULT_MODEL_NAME, {})]
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.default_model == LARGE_DEFAULT_MODEL_NAME
    assert config.last_model == LARGE_DEFAULT_MODEL_NAME
    # The old weights are the user's to delete.
    assert fake.deleted == []


def test_an_undownloaded_qwen4_never_replaces_the_saved_default(lemonade, home):
    """A failed pull must leave the PC on the model it can still run."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(vram_gb=64, extra=[RETIRED])
    _saved(home, default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME)
    cmd = InitCommand(profile="gaia", yes=True)
    cmd._chat_choice = resolve_init_chat_model(
        fake, reset_corrupt=False, enforce_fit=False
    )
    cmd._chat_model_ready = False
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.default_model == RETIRED_LARGE_DEFAULT_MODEL_NAME


def test_a_saved_retired_default_stays_where_qwen4_does_not_fit(lemonade, home):
    """A 32 GB GPU already runs Qwen3.6; moving it would only shrink the model."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(
        vram_gb=32,
        extra=[RETIRED],
        downloaded=[RETIRED_LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME, EMBEDDER],
    )
    _saved(home, default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME)
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=True)
    assert (choice.model_id, choice.user_set, choice.replaces) == (
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
        True,
        None,
    )
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    assert LARGE_DEFAULT_MODEL_NAME not in _pulled(fake)
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.default_model == RETIRED_LARGE_DEFAULT_MODEL_NAME


def test_qwen36_picked_again_after_the_move_stays_the_default(lemonade, home):
    """The move happens once: with Qwen4 already downloaded, a saved Qwen3.6 is
    the user's own choice of the option they kept."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(
        vram_gb=64,
        extra=[RETIRED],
        downloaded=[
            RETIRED_LARGE_DEFAULT_MODEL_NAME,
            LARGE_DEFAULT_MODEL_NAME,
            DEFAULT_MODEL_NAME,
            EMBEDDER,
        ],
    )
    _saved(home, default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME)
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=True)
    assert (choice.model_id, choice.user_set, choice.replaces) == (
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
        True,
        None,
    )
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.default_model == RETIRED_LARGE_DEFAULT_MODEL_NAME


def test_a_user_prefixed_retired_default_moves_too(lemonade, home):
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(vram_gb=64, extra=[RETIRED])
    _saved(home, default_model="user." + RETIRED_LARGE_DEFAULT_MODEL_NAME)
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)
    assert choice.model_id == LARGE_DEFAULT_MODEL_NAME and not choice.user_set


@pytest.mark.parametrize(
    "loom_downloaded, want, replaces",
    [
        # Loom runs here, but the experimental build is never the pick: the
        # move goes to Qwen4 on llama.cpp.
        (False, LARGE_DEFAULT_MODEL_NAME, RETIRED_LARGE_DEFAULT_MODEL_NAME),
        # Either Qwen4 build on disk means the move has happened already.
        (True, RETIRED_LARGE_DEFAULT_MODEL_NAME, None),
    ],
)
def test_a_saved_retired_default_moves_to_qwen4_where_loom_runs(
    lemonade, home, monkeypatch, loom_downloaded, want, replaces
):
    from gaia.installer.init_command import resolve_init_chat_model

    loom = (LOOM_DEFAULT_MODEL_NAME, 38.2, ["vision"], "loom")
    downloaded = [RETIRED_LARGE_DEFAULT_MODEL_NAME]
    if loom_downloaded:
        downloaded.append(LOOM_DEFAULT_MODEL_NAME)
    fake = lemonade(extra=[RETIRED, loom], downloaded=downloaded)
    # A 128 GB Strix Halo on the first Lemonade that serves Loom.
    halo = {
        "Physical Memory": "128 GB",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "vram_gb": 96.0,
                    "virtual_mem_gb": 15.8,
                }
            ]
        },
        "model_storage": {"free_bytes": 900 * GB, "path": fake.store},
        "recipes": {"loom": {"backends": {"hrx": {"state": "installable"}}}},
    }
    monkeypatch.setattr(fake, "get_system_info", lambda timeout=None: halo)
    monkeypatch.setattr(
        fake, "health_check", lambda: {"status": "ok", "version": "2026.50.10"}
    )
    _saved(home, default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME)
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)
    assert (choice.model_id, choice.replaces) == (want, replaces)
    assert choice.user_set is loom_downloaded


@pytest.mark.parametrize(
    "saved", [DEFAULT_MODEL_NAME, SMALL_DEFAULT_MODEL_NAME, "Qwen3.6-35B-A3B-MTP-GGUF"]
)
def test_any_other_saved_model_is_never_moved(lemonade, home, saved):
    from gaia.installer.init_command import resolve_init_chat_model

    fake = lemonade(vram_gb=64, extra=[RETIRED, (saved, 23.3, [], "llamacpp")])
    _saved(home, default_model=saved)
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)
    assert (choice.model_id, choice.user_set) == (saved, True)


def test_last_model_alone_is_the_users_pick_and_stays(lemonade, home):
    """Only a saved default reads as the hardware's; a chat pick is the user's."""
    fake = lemonade(
        vram_gb=64,
        extra=[RETIRED],
        downloaded=[RETIRED_LARGE_DEFAULT_MODEL_NAME, EMBEDDER],
    )
    _saved(home, last_model=RETIRED_LARGE_DEFAULT_MODEL_NAME, last_provider="local")
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    assert LARGE_DEFAULT_MODEL_NAME not in _pulled(fake)
    config = gaia.config.GaiaConfig.load()
    cmd._record_chat_choice(config)
    assert config.last_model == RETIRED_LARGE_DEFAULT_MODEL_NAME


def test_the_setup_plan_offers_the_move_as_the_hardwares_pick(lemonade, home):
    lemonade(
        vram_gb=64,
        extra=[RETIRED],
        downloaded=[RETIRED_LARGE_DEFAULT_MODEL_NAME, EMBEDDER],
    )
    _saved(home, default_model=RETIRED_LARGE_DEFAULT_MODEL_NAME)
    plan = sp.build_plan(skip_chat_model=False)
    assert plan["chat_model"]["id"] == LARGE_DEFAULT_MODEL_NAME
    assert plan["chat_model"]["user_set"] is False


# ── Loom's engine installs before Qwen4's download (#10912) ──────────────────


def _halo_on_loom(lemonade, monkeypatch, install_error=None, downloaded=()):
    """A cold 128 GB Strix Halo where Qwen4 on Loom runs and fits, its engine
    not yet installed. *install_error* is what Lemonade's ``/install`` raises."""
    loom = (LOOM_DEFAULT_MODEL_NAME, 38.2, ["vision"], "loom")
    fake = lemonade(extra=[loom], downloaded=downloaded)
    backend = {"state": "installable"}
    halo = {
        "Physical Memory": "128 GB",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "vram_gb": 96.0,
                    "virtual_mem_gb": 15.8,
                }
            ]
        },
        "model_storage": {"free_bytes": 900 * GB, "path": fake.store},
        "recipes": {"loom": {"backends": {"hrx": backend}}},
    }
    events = []

    def install_backend(spec, force=False, timeout=300):
        events.append(("install", spec))
        if install_error:
            raise lemonade_client.LemonadeClientError(install_error)
        backend["state"] = "installed"
        return {"status": "success"}

    pull = fake.pull_model_stream

    def pull_model_stream(model_name, **fields):
        events.append(("pull", model_name))
        return pull(model_name, **fields)

    monkeypatch.setattr(fake, "get_system_info", lambda timeout=None: halo)
    monkeypatch.setattr(
        fake, "health_check", lambda: {"status": "ok", "version": "2026.50.10"}
    )
    monkeypatch.setattr(fake, "install_backend", install_backend)
    monkeypatch.setattr(fake, "pull_model_stream", pull_model_stream)
    return fake, events


def _said(monkeypatch):
    said = []
    monkeypatch.setattr(InitCommand, "_print_warning", lambda self, m: said.append(m))
    monkeypatch.setattr(InitCommand, "_print_error", lambda self, m: said.append(m))
    return said


def test_loom_engine_installs_before_qwen4_on_loom_downloads(
    lemonade, home, monkeypatch
):
    fake, events = _halo_on_loom(lemonade, monkeypatch)
    _saved(home, default_model=LOOM_DEFAULT_MODEL_NAME)
    assert _download(InitCommand(profile="gaia", yes=True))
    assert events[0] == ("install", "loom:hrx")
    assert ("pull", LOOM_DEFAULT_MODEL_NAME) in events
    assert LARGE_DEFAULT_MODEL_NAME not in _pulled(fake)


def test_where_loom_runs_and_fits_setup_picks_qwen4_on_llamacpp(lemonade, monkeypatch):
    """Qwen4 on Loom is experimental: the pick passes over it and says why."""
    fake, events = _halo_on_loom(lemonade, monkeypatch)
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    assert cmd._chat_choice.model_id == LARGE_DEFAULT_MODEL_NAME
    assert not cmd._chat_choice.user_set
    assert LOOM_DEFAULT_MODEL_NAME not in _pulled(fake)
    assert ("install", "loom:hrx") not in events
    assert any(
        m == LOOM_DEFAULT_MODEL_NAME and why.startswith("experimental")
        for m, why in cmd._chat_choice.skipped
    )


GITHUB_403 = (
    "No published SHA-256 for ROCm/hrx-system@v0.3.0/"
    "hrx_loom-0.3.0-py3-none-win_amd64.whl on GitHub (HTTP 403)"
)


def test_a_refused_loom_install_on_the_users_choice_stops_without_switching(
    lemonade, home, monkeypatch
):
    fake, _ = _halo_on_loom(lemonade, monkeypatch, install_error=GITHUB_403)
    said = _said(monkeypatch)
    _saved(home, default_model=LOOM_DEFAULT_MODEL_NAME)
    cmd = InitCommand(profile="gaia", yes=True)
    assert not _download(cmd)
    assert fake.pulls == []
    assert cmd._chat_choice.model_id == LOOM_DEFAULT_MODEL_NAME
    assert len(said) == 1
    assert "HTTP 403" in said[0] and "try again later" in said[0]
    assert "You chose" in said[0]


def test_a_downloaded_loom_model_is_not_swapped_for_a_failed_install(
    lemonade, home, monkeypatch
):
    fake, events = _halo_on_loom(
        lemonade,
        monkeypatch,
        install_error=GITHUB_403,
        downloaded=[LOOM_DEFAULT_MODEL_NAME],
    )
    _saved(home, default_model=LOOM_DEFAULT_MODEL_NAME)
    cmd = InitCommand(profile="gaia", yes=True)
    assert _download(cmd)
    assert cmd._chat_choice.model_id == LOOM_DEFAULT_MODEL_NAME
    assert LARGE_DEFAULT_MODEL_NAME not in _pulled(fake)
    assert ("install", "loom:hrx") not in events


# ── --use-model before the server exists (#11199) ───────────────────────────


@pytest.fixture
def clean_pc(lemonade, monkeypatch):
    """A PC whose server only answers once init has started it."""

    def use(**kwargs):
        fake = lemonade(**kwargs)
        up = []
        monkeypatch.setattr(sp, "_client", lambda url: fake if up else None)
        monkeypatch.setattr(InitCommand, "_choose_lemonade", lambda self: True)
        monkeypatch.setattr(
            InitCommand, "_ensure_lemonade_ready", lambda self: up.append(1) or True
        )
        monkeypatch.setattr(
            InitCommand, "_ensure_llamacpp_backend", lambda self: up == [1]
        )
        monkeypatch.setattr(InitCommand, "_enable_npu_if_present", lambda self: None)
        monkeypatch.setattr(InitCommand, "_install_pip_extras", lambda self: True)
        monkeypatch.setattr(InitCommand, "_verify_setup", lambda self: True)
        monkeypatch.setattr(InitCommand, "_print_completion", lambda self: True)
        monkeypatch.setattr(InitCommand, "_ensure_profile_agent", lambda self: None)
        return fake

    return use


def _gaia_init(monkeypatch, *flags):
    from gaia import cli

    monkeypatch.setattr(
        "sys.argv", ["gaia", "init", "--yes", "--skip-webui-build", *flags]
    )
    with pytest.raises(SystemExit) as stop:
        cli.main()
    return stop.value.code


@pytest.mark.parametrize("flags", [("--agent-only",), ("--profile", "mcp")])
def test_gaia_lemonade_requires_a_server_setup(
    monkeypatch, home, gaia_owned_lemonade, capsys, flags
):
    with (
        patch("gaia.installer.init_command.run_agent_refresh") as refresh,
        patch("gaia.installer.mcp_init.run_mcp_init") as mcp,
    ):
        assert _gaia_init(monkeypatch, "--gaia-lemonade", *flags) == 2
    refresh.assert_not_called()
    mcp.assert_not_called()
    error = capsys.readouterr().err
    assert "--gaia-lemonade" in error and " ".join(flags) in error


@pytest.mark.parametrize(
    "flags",
    [
        (),
        ("--profile", "npu"),
        ("--server-only",),
        ("--check",),
        ("--check", "--json"),
        ("--plan",),
        ("--plan", "--json", "--use-model", TINY_DEFAULT_MODEL_NAME),
        ("--skip-model", DEFAULT_EMBEDDING_MODEL),
        ("--download-model", DEFAULT_MODEL_NAME),
    ],
)
def test_gaia_lemonade_refuses_an_override_before_setup(
    monkeypatch, home, capsys, flags
):
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    _saved(home, lemonade_mode="external", lemonade_base_url=URL)
    before = home.read_bytes()
    with (
        patch.object(InitCommand, "run") as run,
        patch("gaia.installer.init_command.check_setup_status") as check,
        patch("gaia.cli._init_model_choices") as choices,
    ):
        expected = 2 if "--plan" in flags or "--check" in flags else 1
        assert _gaia_init(monkeypatch, "--gaia-lemonade", *flags) == expected
    run.assert_not_called()
    check.assert_not_called()
    choices.assert_not_called()
    output = capsys.readouterr()
    if "--check" in flags or "--plan" in flags:
        assert "current server" in output.err
        assert "--gaia-lemonade --server-only" in output.err
    else:
        assert "run the same command again" in output.err
    assert "unset lemonade_base_url" in output.err.lower()
    assert URL not in output.err + output.out
    assert "Using GAIA's own" not in output.err + output.out
    assert home.read_bytes() == before


@pytest.mark.parametrize(
    "profile, yes, retry",
    [
        ("gaia", True, "gaia init --gaia-lemonade --yes"),
        ("npu", True, "gaia init --profile npu --gaia-lemonade --yes"),
        ("npu", False, "gaia init --profile npu --gaia-lemonade"),
    ],
)
def test_retry_keeps_the_unsaved_server_choice(home, profile, yes, retry):
    _saved(home, lemonade_mode="external", lemonade_base_url=URL)
    cmd = InitCommand(profile=profile, gaia_lemonade=True, yes=yes)
    with (
        patch.object(cmd, "_start_embedded_server", return_value=False) as start,
        patch.object(cmd, "_check_configured_server", return_value=False) as external,
        patch.object(cmd, "_ensure_profile_agent"),
        patch.object(cmd, "_print_error") as error,
    ):
        assert cmd._run_setup() == 1
    start.assert_called_once()
    external.assert_not_called()
    assert _config(home)["lemonade_mode"] == "external"
    assert f"`{retry}`" in error.call_args.args[0]
    assert cmd._flagship_install_command() == retry


@pytest.mark.parametrize(
    "flags",
    [
        ("--plan",),
        ("--plan", "--use-model", TINY_DEFAULT_MODEL_NAME),
        ("--check",),
        ("--check", "--load"),
    ],
)
def test_gaia_lemonade_cannot_preview_the_old_server(monkeypatch, home, capsys, flags):
    _saved(home, lemonade_mode="external", lemonade_base_url=URL)
    before = home.read_bytes()
    with (
        patch.object(InitCommand, "run") as run,
        patch("gaia.installer.init_command.check_setup_status") as check,
        patch("gaia.cli._init_model_choices", return_value=0) as choices,
    ):
        assert _gaia_init(monkeypatch, "--gaia-lemonade", *flags) == 2
    run.assert_not_called()
    choices.assert_not_called()
    check.assert_not_called()
    error = capsys.readouterr().err
    assert flags[0] in error and "--gaia-lemonade" in error
    assert "current server" in error
    assert home.read_bytes() == before


@pytest.mark.parametrize("flag", ["--skip-model", "--download-model", "--use-model"])
@pytest.mark.parametrize("ready", [True, False])
def test_gaia_lemonade_defers_model_choices_until_the_switch(
    home, monkeypatch, flag, ready
):
    _saved(home, lemonade_mode="external", lemonade_base_url=URL)
    events = []

    def start():
        events.append("start")
        return ready

    def choose(*args):
        events.append("model")

    with (
        patch.object(InitCommand, "_start_embedded_server", side_effect=start),
        patch("gaia.ui.setup_plan.set_model_skipped", side_effect=choose),
        patch("gaia.ui.setup_plan.extra_model_fit_warnings", return_value=[]),
        patch("gaia.cli._init_use_model", side_effect=choose),
    ):
        code = _gaia_init(
            monkeypatch, "--gaia-lemonade", "--server-only", flag, DEFAULT_MODEL_NAME
        )
    assert code == (0 if ready else 1)
    assert events == (["start", "model"] if ready else ["start"])


@pytest.mark.parametrize(
    "options, instruction",
    [
        ({"skip_models": True}, "`gaia init --gaia-lemonade --skip-models --yes`"),
        (
            {"skip_chat_model": True},
            "`gaia init --gaia-lemonade --skip-chat-model --yes`",
        ),
        (
            {"extra_models": [DEFAULT_MODEL_NAME]},
            "original command with all its options",
        ),
        ({"choose_model": lambda: None}, "original command with all its options"),
    ],
)
def test_gaia_lemonade_retry_keeps_model_limits(home, options, instruction):
    _saved(home, lemonade_mode="external", lemonade_base_url=URL)
    cmd = InitCommand(gaia_lemonade=True, yes=True, **options)
    with (
        patch.object(cmd, "_start_embedded_server", return_value=False),
        patch.object(cmd, "_ensure_profile_agent"),
        patch.object(cmd, "_print_error") as error,
    ):
        assert cmd._run_setup() == 1
    assert instruction in error.call_args.args[0]
    assert instruction in cmd._retry_target(agent=True)
    assert _config(home)["lemonade_mode"] == "external"


def test_gaia_lemonade_override_leaves_damaged_settings_in_place(monkeypatch, home):
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    home.write_text("{")
    with pytest.raises(ValueError, match="Unset LEMONADE_BASE_URL"):
        InitCommand(gaia_lemonade=True, yes=True)
    assert home.read_text() == "{"


def test_use_model_starts_the_server_before_checking_the_fit(
    clean_pc, monkeypatch, home
):
    fake = clean_pc()
    assert _gaia_init(monkeypatch, "--use-model", TINY_DEFAULT_MODEL_NAME) == 0
    assert TINY_DEFAULT_MODEL_NAME in _pulled(fake)
    assert DEFAULT_MODEL_NAME not in _pulled(fake)
    assert _config(home)["default_model"] == TINY_DEFAULT_MODEL_NAME


def test_use_model_that_does_not_fit_is_refused_once_the_server_is_up(
    clean_pc, monkeypatch, home, capsys
):
    fake = clean_pc()
    assert _gaia_init(monkeypatch, "--use-model", LARGE_DEFAULT_MODEL_NAME) == 4
    err = capsys.readouterr().err
    assert "may not run on this PC" in err and "--acknowledge-no-fit" in err
    assert fake.pulls == []
    assert "default_model" not in _config(home)


def test_use_model_that_does_not_fit_is_saved_once_acknowledged(
    clean_pc, monkeypatch, home
):
    clean_pc()
    flags = ("--use-model", LARGE_DEFAULT_MODEL_NAME, "--acknowledge-no-fit")
    assert _gaia_init(monkeypatch, "--server-only", *flags) == 0
    assert _config(home)["default_model"] == LARGE_DEFAULT_MODEL_NAME


def test_use_model_nobody_has_exits_2_and_downloads_nothing(
    clean_pc, monkeypatch, capsys
):
    fake = clean_pc()
    assert _gaia_init(monkeypatch, "--use-model", "no-such-model") == 2
    assert "is not a chat model GAIA knows" in capsys.readouterr().err
    assert fake.pulls == []


def test_server_only_still_saves_the_model_choice(clean_pc, monkeypatch, home):
    fake = clean_pc()
    flags = ("--server-only", "--use-model", TINY_DEFAULT_MODEL_NAME)
    assert _gaia_init(monkeypatch, *flags) == 0
    assert fake.pulls == []
    assert _config(home)["default_model"] == TINY_DEFAULT_MODEL_NAME


@pytest.mark.parametrize("installed", [True, False])
def test_only_an_installed_skipped_embedder_counts_in_init(
    lemonade, home, monkeypatch, installed
):
    from gaia.installer.init_command import _floor_without_room, resolve_init_chat_model

    fake = lemonade(vram_gb=2, downloaded=[EMBEDDER] if installed else [])
    info = fake.get_system_info()
    info["Physical Memory"] = "16 GB"
    info["OS Version"] = "Windows 11 Pro"
    info["devices"]["amd_igpu"]["virtual_mem_gb"] = 7
    monkeypatch.setattr(fake, "get_system_info", lambda timeout=None: info)
    _saved(home, harness_mode="full", skipped_models=[DEFAULT_EMBEDDING_MODEL])
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)
    assert _floor_without_room(fake, choice) is installed


def test_plan_warns_about_a_tight_pick_before_any_download(
    lemonade, monkeypatch, capsys
):
    fake = lemonade(vram_gb=2)
    info = fake.get_system_info()
    info["Physical Memory"] = "12 GB"
    info["OS Version"] = "Windows 11 Pro"
    info["devices"]["amd_igpu"]["virtual_mem_gb"] = 5
    monkeypatch.setattr(fake, "get_system_info", lambda timeout=None: info)
    assert _gaia_init(monkeypatch, "--plan") == 0
    plan = capsys.readouterr().out
    assert TINY_DEFAULT_MODEL_NAME in plan
    assert "Leaves your other apps little memory" in plan
    assert "gaia init --skip-models" in plan and "cloud model" in plan
    assert not fake.pulls


def test_plan_with_use_model_names_the_command_that_starts_the_server(
    clean_pc, monkeypatch, capsys
):
    """--plan changes nothing, so it can't start the server itself."""
    clean_pc()
    assert _gaia_init(monkeypatch, "--plan", "--use-model", DEFAULT_MODEL_NAME) == 2
    assert "gaia init --server-only" in capsys.readouterr().err


def test_ctrl_c_is_not_held_up_by_a_silent_download(lemonade, monkeypatch):
    """Windows can't interrupt a blocked socket read, and Lemonade can send
    nothing for two minutes, so the read must not run on the main thread."""
    import threading
    from types import SimpleNamespace

    fake = lemonade(downloaded=[EMBEDDER])
    readers = []

    class Response(SimpleNamespace):
        def iter_lines(self):
            readers.append(threading.current_thread())
            yield b"event: complete"
            yield b'data: {"percent": 100}'

    monkeypatch.setattr(
        fake,
        "pull_model_stream",
        LemonadeClient.pull_model_stream.__get__(fake),
    )
    monkeypatch.setattr(
        lemonade_client.requests,
        "post",
        lambda *a, **k: Response(status_code=200, close=lambda: None, raw=None),
    )
    assert _download(InitCommand(profile="gaia", yes=True))
    assert readers and threading.main_thread() not in readers
