# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Setup's "Use models already on this PC": checking the folder, switching
GAIA's own Lemonade to it, and keeping the choice across restarts."""

import json

import pytest

from gaia import config as config_mod
from gaia.config import GaiaConfig
from gaia.llm import lemonade_choice, models_folder
from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError
from gaia.llm.lemonade_embedded import EmbeddedLemonade
from gaia.llm.models_folder import (
    ModelsFolderError,
    resolve_models_folder,
    use_models_folder,
)


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", path)
    return path


@pytest.fixture
def own_server(monkeypatch):
    monkeypatch.setattr(lemonade_choice, "describe", lambda: {"mode": "gaia"})


@pytest.fixture
def sent(monkeypatch):
    """What GAIA posted to Lemonade."""
    calls = []

    def send(self, method, url, data=None, timeout=0):
        calls.append((method, url, data))
        return {"status": "success"}

    monkeypatch.setattr(LemonadeClient, "_send_request", send)
    return calls


def _hub(root):
    (root / "models--unsloth--gemma-4-E4B-it-GGUF" / "snapshots").mkdir(parents=True)
    return root


def test_a_hub_folder_is_used_as_it_is(tmp_path):
    hub = _hub(tmp_path / "hub")
    assert resolve_models_folder(str(hub)) == hub.resolve()


def test_the_folder_above_hub_steps_into_it(tmp_path):
    # Lemonade finds nothing in the parent: it reads models--* directly.
    _hub(tmp_path / "huggingface" / "hub")
    found = resolve_models_folder(str(tmp_path / "huggingface"))
    assert found == (tmp_path / "huggingface" / "hub").resolve()


@pytest.mark.parametrize(
    "make, said",
    [
        (lambda p: p / "missing", "isn't a folder"),
        (lambda p: p, "No Lemonade models are in"),
        (lambda p: _write(p / "file.txt"), "isn't a folder"),
    ],
)
def test_an_unusable_folder_says_why(tmp_path, make, said):
    with pytest.raises(ModelsFolderError, match=said):
        resolve_models_folder(str(make(tmp_path)))


def _write(path):
    path.write_text("x", encoding="utf-8")
    return path


@pytest.mark.parametrize("raw", ["", "   ", "relative/hub"])
def test_a_blank_or_partial_path_is_refused(raw):
    with pytest.raises(ModelsFolderError):
        resolve_models_folder(raw)


def test_a_quoted_pasted_path_still_works(tmp_path):
    hub = _hub(tmp_path / "hub")
    assert resolve_models_folder(f'"{hub}"') == hub.resolve()


def test_choosing_a_folder_switches_the_server_and_saves_it(tmp_path, own_server, sent):
    hub = _hub(tmp_path / "hub")
    assert use_models_folder(str(tmp_path)) == hub.resolve()
    method, url, data = sent[0]
    assert (method, url.split("/internal/")[1]) == ("post", "set")
    assert "/api/" not in url
    assert data == {"models_dir": str(hub.resolve())}
    assert GaiaConfig.load().lemonade_models_dir == str(hub.resolve())


def test_clearing_goes_back_to_lemonades_default(tmp_path, own_server, sent):
    use_models_folder(str(_hub(tmp_path / "hub")))
    assert use_models_folder(None) is None
    assert sent[-1][2] == {"models_dir": "auto"}
    assert GaiaConfig.load().lemonade_models_dir is None


def test_a_refused_switch_saves_nothing(tmp_path, own_server, monkeypatch):
    def refuse(self, *args, **kwargs):
        raise LemonadeClientError("401 wrong key")

    monkeypatch.setattr(LemonadeClient, "_send_request", refuse)
    with pytest.raises(ModelsFolderError, match="didn't take the models folder"):
        use_models_folder(str(_hub(tmp_path / "hub")))
    assert GaiaConfig.load().lemonade_models_dir is None


def test_the_users_own_server_is_left_alone(tmp_path, monkeypatch, sent):
    monkeypatch.setattr(lemonade_choice, "describe", lambda: {"mode": "external"})
    with pytest.raises(ModelsFolderError, match="your own Lemonade Server"):
        use_models_folder(str(_hub(tmp_path / "hub")))
    assert sent == []
    assert GaiaConfig.load().lemonade_models_dir is None


def test_gaias_lemonade_starts_with_the_chosen_folder(tmp_path, own_server, sent):
    hub = _hub(tmp_path / "hub")
    use_models_folder(str(hub))
    written = EmbeddedLemonade(home=tmp_path / "gaia").write_config()
    assert json.loads(written.read_text(encoding="utf-8"))["models_dir"] == str(
        hub.resolve()
    )


def test_gaias_lemonade_starts_with_the_default_when_none_is_chosen(tmp_path):
    written = EmbeddedLemonade(home=tmp_path / "gaia").write_config()
    assert json.loads(written.read_text(encoding="utf-8"))["models_dir"] == "auto"


def test_free_space_is_measured_where_the_models_go(tmp_path, own_server, sent):
    from gaia.installer import init_command, model_choice

    hub = _hub(tmp_path / "hub")
    use_models_folder(str(hub))
    assert model_choice._hf_hub_cache() == hub.resolve()
    assert init_command._hf_hub_cache() == str(hub.resolve())


def test_a_saved_folder_is_ignored_on_the_users_server(tmp_path, monkeypatch):
    GaiaConfig.save_keys({"lemonade_models_dir": str(tmp_path)})
    monkeypatch.setattr(lemonade_choice, "describe", lambda: {"mode": "external"})
    assert models_folder.chosen_models_folder() is None
