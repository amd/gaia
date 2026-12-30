# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Choosing the models folder: checking it, switching GAIA's own Lemonade to
it, and keeping the choice across restarts."""

import json
import os
from pathlib import Path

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
        (lambda p: _write(p / "file.txt"), "isn't a folder"),
    ],
)
def test_an_unusable_folder_says_why(tmp_path, make, said):
    with pytest.raises(ModelsFolderError, match=said):
        resolve_models_folder(str(make(tmp_path)))


def test_the_cache_folder_above_huggingface_steps_into_it(tmp_path):
    hub = _hub(tmp_path / ".cache" / "huggingface" / "hub")
    _write(tmp_path / ".cache" / "other-app.db")
    assert resolve_models_folder(str(tmp_path / ".cache")) == hub.resolve()


def test_models_from_modelscope_count(tmp_path):
    (tmp_path / "modelscope--models--Qwen--Qwen3-0.6B-GGUF").mkdir()
    _write(tmp_path / "notes.txt")
    assert resolve_models_folder(str(tmp_path)) == tmp_path.resolve()


def test_an_empty_folder_is_used_as_it_is(tmp_path):
    assert resolve_models_folder(str(tmp_path)) == tmp_path.resolve()


@pytest.mark.parametrize(
    "files, folders",
    [
        ([".DS_Store", "desktop.ini", "Thumbs.db"], []),
        ([], ["System Volume Information", "$RECYCLE.BIN"]),
        ([], ["lost+found"]),
        ([".DS_Store"], [".Trashes", ".Spotlight-V100", ".fseventsd"]),
        (["._.Trashes", "._.DS_Store"], [".Trashes"]),
        ([], [".Trash-1000", "lost+found"]),
        (["CACHEDIR.TAG", "version.txt"], [".locks"]),
    ],
)
def test_a_new_drive_or_an_emptied_models_folder_counts_as_empty(
    tmp_path, files, folders
):
    for name in files:
        _write(tmp_path / name)
    for name in folders:
        (tmp_path / name).mkdir()
    assert resolve_models_folder(str(tmp_path)) == tmp_path.resolve()


@pytest.mark.parametrize("name", ["holiday.txt", ".hidden", "Projects"])
def test_a_folder_with_other_files_is_refused(tmp_path, own_server, sent, name):
    folder = tmp_path / "Documents"
    (folder / name).mkdir(parents=True)
    with pytest.raises(ModelsFolderError, match="Choose an empty folder") as refused:
        use_models_folder(str(folder))
    assert name in str(refused.value)
    assert sent == []
    assert GaiaConfig.load().lemonade_models_dir is None


def test_a_folder_that_cant_be_opened_says_so(tmp_path, monkeypatch):
    def refuse(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", refuse)
    with pytest.raises(ModelsFolderError, match="can't open"):
        resolve_models_folder(str(tmp_path))


@pytest.fixture
def locked(tmp_path):
    """A folder GAIA can't look into, with a folder inside."""
    folder = tmp_path / "locked"
    (folder / "models").mkdir(parents=True)
    folder.chmod(0)
    if os.access(folder, os.X_OK):
        folder.chmod(0o700)
        pytest.skip("this system or user can open every folder")
    yield folder
    folder.chmod(0o700)


@pytest.mark.parametrize("name", ["aaa", "models--a--locked"])
def test_models_are_found_beside_a_link_gaia_cant_follow(tmp_path, locked, name):
    hub = _hub(tmp_path / "hub")
    (hub / name).symlink_to(locked / "models")
    assert resolve_models_folder(str(hub)) == hub.resolve()


def test_a_folder_inside_a_locked_one_says_it_cant_be_opened(locked):
    with pytest.raises(ModelsFolderError, match="can't open"):
        resolve_models_folder(str(locked / "models"))


def test_a_chosen_folder_can_be_chosen_again(tmp_path, own_server, sent, monkeypatch):
    _free(monkeypatch, 500.0)
    drive = tmp_path / "models"
    drive.mkdir()
    use_models_folder(str(drive))
    (drive / ".locks").mkdir()
    use_models_folder(None)
    assert use_models_folder(str(drive)) == drive.resolve()
    assert GaiaConfig.load().lemonade_models_dir == str(drive.resolve())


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


def _free(monkeypatch, gb):
    from gaia.installer import model_choice

    monkeypatch.setattr(model_choice, "_free_gb_at", lambda path: gb)


def test_an_empty_folder_becomes_the_models_folder(
    tmp_path, own_server, sent, monkeypatch
):
    _free(monkeypatch, 500.0)
    drive = tmp_path / "models"
    drive.mkdir()
    assert use_models_folder(str(drive)) == drive.resolve()
    assert sent[0][2] == {"models_dir": str(drive.resolve())}
    assert GaiaConfig.load().lemonade_models_dir == str(drive.resolve())
    assert list(drive.iterdir()) == []


@pytest.mark.parametrize("filled", [False, True])
def test_a_folder_gaia_cant_write_to_is_refused(
    tmp_path, own_server, sent, monkeypatch, filled
):
    folder = _hub(tmp_path / "hub") if filled else tmp_path

    def refuse(self, data):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "write_bytes", refuse)
    with pytest.raises(ModelsFolderError, match="can't save files in"):
        use_models_folder(str(folder))
    assert sent == []
    assert GaiaConfig.load().lemonade_models_dir is None


def test_an_empty_folder_on_a_full_drive_is_refused(
    tmp_path, own_server, sent, monkeypatch
):
    _free(monkeypatch, 9.9)
    with pytest.raises(ModelsFolderError, match="Only 9.9 GB is free"):
        use_models_folder(str(tmp_path))
    assert sent == []
    assert GaiaConfig.load().lemonade_models_dir is None


@pytest.mark.parametrize("filled, free", [(True, 0.5), (False, 10.0), (False, None)])
def test_a_folder_with_models_or_enough_or_unknown_room_is_used(
    tmp_path, own_server, sent, monkeypatch, filled, free
):
    _free(monkeypatch, free)
    folder = tmp_path / "hub"
    folder.mkdir()
    if filled:
        _hub(folder)
    assert use_models_folder(str(folder)) == folder.resolve()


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


def test_every_lookup_without_a_choice_follows_hugging_face(tmp_path, monkeypatch):
    from gaia.installer import init_command, model_choice, uninstall_command

    def lookups():
        return {
            model_choice._hf_hub_cache(),
            Path(init_command._hf_hub_cache()),
            uninstall_command._huggingface_cache_dir(),
        }

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    assert lookups() == {tmp_path / "cache"}
    monkeypatch.delenv("HF_HUB_CACHE")
    assert lookups() == {tmp_path / "hf" / "hub"}
    monkeypatch.delenv("HF_HOME")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert lookups() == {tmp_path / ".cache" / "huggingface" / "hub"}


def test_a_saved_folder_is_ignored_on_the_users_server(tmp_path, monkeypatch):
    GaiaConfig.save_keys({"lemonade_models_dir": str(tmp_path)})
    monkeypatch.setattr(lemonade_choice, "describe", lambda: {"mode": "external"})
    assert models_folder.chosen_models_folder() is None
