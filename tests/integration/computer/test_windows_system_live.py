# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live checks of the Windows system providers, through the real engine.

Runs only on Windows with ``GAIA_COMPUTER_LIVE=1``. Every change is read back,
undone through the engine's journal, and put back directly in a ``finally``
block if anything went wrong. Session actions (lock, sleep, restart, shut down,
sign out) are never performed; only their classification is checked.
Assertion messages never include the values read, which can be personal.
"""

import os
import sys

import pytest

from gaia.computer.engine import Computer, same_value
from gaia.computer.errors import NotSupported, Refused
from gaia.computer.gate import Gate, PersonApproval
from gaia.computer.model import Level, Risk
from gaia.computer.providers.windows import audio as audio_mod
from gaia.computer.providers.windows.audio import AudioProvider
from gaia.computer.providers.windows.display import DisplayProvider
from gaia.computer.providers.windows.media import MediaProvider
from gaia.computer.providers.windows.session import ADDRESS, SessionProvider
from gaia.computer.providers.windows.settings import SettingsProvider

pytestmark = pytest.mark.skipif(
    not (sys.platform == "win32" and os.environ.get("GAIA_COMPUTER_LIVE") == "1"),
    reason="live Windows test; set GAIA_COMPUTER_LIVE=1 on a Windows PC",
)


def _computer(*providers):
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    return Computer(list(providers), gate=gate)


def _flip(value):
    return "off" if same_value(value, "on") else "on"


def _other(a, b):
    return lambda value: b if same_value(value, a) else a


#: For each setting, the value to change it to, given its current value.
CHANGES = {
    "dark_mode": _flip,
    "mute": _flip,
    "microphone_mute": _flip,
    "transparency": _flip,
    "taskbar_autohide": _flip,
    "keep_awake": _flip,
    "volume": _other(35, 36),
    "microphone_volume": _other(35, 36),
    "screen_timeout": _other(17, 18),
    "screen_timeout_battery": _other(17, 18),
    "sleep_timeout": _other(45, 46),
    "sleep_timeout_battery": _other(45, 46),
    "mouse_speed": _other(11, 12),
    "power_mode": _other("best_performance", "balanced"),
    "time_zone": _other("Mountain Standard Time", "Central Standard Time"),
}


def _usable(provider, setting_id):
    entry = provider._entries[setting_id]
    if not provider._usable(entry):
        pytest.skip(f"{setting_id} is not offered on this PC")
    return entry


@pytest.mark.parametrize("setting_id", sorted(CHANGES))
def test_set_reads_back_and_undoes(setting_id):
    provider = SettingsProvider()
    entry = _usable(provider, setting_id)
    pc = _computer(provider)
    address = f"setting:{setting_id}"
    raw_before = entry.source.read()
    before = pc.get(address, "value")["value"]
    wanted = CHANGES[setting_id](before)
    try:
        done = pc.set(address, "value", wanted)
        assert done["confirmed"], "the change was not confirmed"
        assert same_value(done["now"], wanted), "the read-back differs"
        assert same_value(pc.get(address, "value")["value"], wanted)
        undo = pc.restore("last")
        assert undo["confirmed"], "the undo was not confirmed"
        assert same_value(pc.get(address, "value")["value"], before), "not restored"
    finally:
        if entry.source.read() != raw_before:
            entry.source.write(raw_before)
    assert entry.source.read() == raw_before


def test_save_settings_then_restore_puts_several_back():
    provider = SettingsProvider()
    ids = [
        i
        for i in ("dark_mode", "volume", "mouse_speed")
        if provider._usable(provider._entries[i])
    ]
    if len(ids) < 2:
        pytest.skip("too few settings offered on this PC")
    pc = _computer(provider)
    raw = {i: provider._entries[i].source.read() for i in ids}
    before = {i: pc.get(f"setting:{i}", "value")["value"] for i in ids}
    try:
        handle = pc.save("settings")["handle"]
        for i in ids:
            pc.set(f"setting:{i}", "value", CHANGES[i](before[i]))
        result = pc.restore(handle)
        assert result["confirmed"], "restore was not confirmed"
        assert len(result["restored"]) == len(ids)
        for i in ids:
            assert same_value(pc.get(f"setting:{i}", "value")["value"], before[i])
    finally:
        for i in ids:
            source = provider._entries[i].source
            if source.read() != raw[i]:
                source.write(raw[i])


def test_wallpaper_reports_whether_it_can_be_restored():
    from gaia.computer.providers.windows.settings import background_type

    provider = SettingsProvider()
    pc = _computer(provider)
    spec = provider.property_spec("setting:wallpaper", "value")
    if background_type() == 0:
        assert spec.restorable
        assert (
            pc.classify("set", {"address": "setting:wallpaper", "property": "value"})
            is Risk.REVERSIBLE
        )
    else:
        assert not spec.restorable
        assert "Settings > Personalization > Background" in spec.description
        assert (
            pc.classify("set", {"address": "setting:wallpaper", "property": "value"})
            is Risk.UNRESTORABLE
        )
        assert pc.needs_person(
            "set", {"address": "setting:wallpaper", "property": "value"}
        )


@pytest.mark.parametrize("setting_id", ["night_light", "do_not_disturb", "text_scale"])
def test_settings_without_an_api_are_findable_but_not_settable(setting_id):
    pc = _computer(SettingsProvider())
    found = pc.find("setting", setting_id.replace("_", " "))
    hit = [r for r in found["results"] if r["address"] == f"setting:{setting_id}"]
    assert hit and "ms-settings:" in hit[0]["note"] and "control" in hit[0]["note"]
    with pytest.raises(NotSupported, match="ms-settings:"):
        pc.set(f"setting:{setting_id}", "value", "on")


@pytest.mark.parametrize("setting_id", ["firewall", "user_account_control"])
def test_security_settings_are_read_only(setting_id):
    pc = _computer(SettingsProvider())
    value = pc.get(f"setting:{setting_id}", "value")["value"]
    assert value
    with pytest.raises(Refused):
        pc.set(f"setting:{setting_id}", "value", "off")
    assert pc.get(f"setting:{setting_id}", "value")["value"] == value


def test_default_output_device_switches_and_undoes():
    provider = AudioProvider()
    pc = _computer(provider)
    outputs = [
        d for d in audio_mod.list_devices() if d.flow == "output" and d.connected
    ]
    if len(outputs) < 2:
        pytest.skip("needs two connected output devices")
    original = audio_mod._current_defaults("output")
    other = next(d for d in outputs if not d.default)
    try:
        done = pc.set(f"device:audio/{other.key}", "default", True)
        assert done["confirmed"]
        assert audio_mod._current_defaults("output")[0] == other.endpoint_id
        undo = pc.restore("last")
        assert undo["confirmed"], "undo was not confirmed"
        assert audio_mod._current_defaults("output") == original
    finally:
        if audio_mod._current_defaults("output") != original:
            provider._restore_defaults(original)
    assert audio_mod._current_defaults("output") == original


def test_audio_devices_are_listed():
    pc = _computer(AudioProvider())
    found = pc.find("device", "", limit=25)
    assert found["total"] >= 1
    for result in found["results"]:
        assert result["address"].startswith("device:audio/")
        assert result["properties"]["type"] in ("output", "input")


def test_displays_report_mode_and_brightness_honestly():
    provider = DisplayProvider()
    pc = _computer(provider)
    found = pc.find("display")
    assert found["total"] >= 1
    for result in found["results"]:
        props = result["properties"]
        assert (
            "x" in props["resolution"]
            and props["refresh_hz"] > 0
            and props["scale"] >= 100
        )
        address = result["address"]
        if "brightness" in result.get("settable", []):
            before = props["brightness"]
            try:
                done = pc.set(address, "brightness", 40 if before != 40 else 45)
                assert done["confirmed"]
                assert pc.restore("last")["confirmed"]
            finally:
                if pc.get(address, "brightness")["value"] != before:
                    provider.set(address, "brightness", before)
        else:
            assert "brightness" in result["note"]
            with pytest.raises(NotSupported):
                pc.set(address, "brightness", 50)
    assert sum(1 for r in found["results"] if r["properties"]["primary"]) == 1


def test_media_sessions_read_without_error():
    pc = _computer(MediaProvider())
    found = pc.find("media")
    for result in found["results"]:
        assert set(result["properties"]) == {"app", "title", "artist", "playing"}


def test_session_reads_and_classifies_without_acting():
    pc = _computer(SessionProvider())
    props = pc.get(ADDRESS)["properties"]
    assert set(props) == {"battery", "on_mains", "uptime_hours", "pending_restart"}
    assert props["uptime_hours"] > 0
    for action in ("restart", "shut_down", "sign_out"):
        assert (
            pc.classify("act", {"address": ADDRESS, "action": action})
            is Risk.CONSEQUENTIAL
        )
        assert pc.needs_person("act", {"address": ADDRESS, "action": action})
    for action in ("lock", "sleep"):
        assert (
            pc.classify("act", {"address": ADDRESS, "action": action})
            is Risk.REVERSIBLE
        )
