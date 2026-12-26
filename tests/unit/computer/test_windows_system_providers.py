# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pure-logic tests of the Windows system providers. Run on any OS.

Every operating-system call is replaced by an in-memory stand-in; the real
engine, gate and journal drive the providers.
"""

import dataclasses
from typing import Any, Dict, List

import pytest

from gaia.computer.engine import Computer, same_value
from gaia.computer.errors import (
    ComputerError,
    NotConfirmed,
    NotFound,
    NotSupported,
    Refused,
)
from gaia.computer.gate import Gate, PersonApproval
from gaia.computer.model import Level, Risk
from gaia.computer.providers.windows import audio, display, media, session, settings
from gaia.computer.providers.windows.settings import (
    CATALOGUE,
    Choice,
    ImageFile,
    Minutes,
    Named,
    Number,
    OnOff,
    Profiles,
    Setting,
    SettingsProvider,
    Source,
    matches,
)


def _computer(*providers):
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    for provider in providers:
        provider.available = lambda: True
    return Computer(list(providers), gate=gate, verify_seconds=0.05)


class Memory(Source):
    """A raw value held in memory; optionally ignores writes or fails to read."""

    def __init__(self, raw: Any, *, sticky: bool = False, broken: bool = False):
        self.raw, self.sticky, self.broken, self.writes = raw, sticky, broken, []

    def read(self) -> Any:
        if self.broken:
            raise OSError("device gone")
        return self.raw

    def write(self, raw: Any) -> None:
        self.writes.append(raw)
        if not self.sticky:
            self.raw = raw


def _entry(setting_id: str, **changes) -> Setting:
    entry = next(s for s in CATALOGUE if s.id == setting_id)
    return dataclasses.replace(entry, **changes)


# -- the catalogue -------------------------------------------------------------


def test_switching_audio_devices_cannot_redirect_undo(monkeypatch):
    active = ["speaker"]
    volumes = {"speaker": 70, "headset": 40}

    def read(flow, what, expected_id):
        assert not expected_id or expected_id == active[0]
        return volumes[active[0]]

    def write(flow, what, value, expected_id):
        assert expected_id == active[0]
        volumes[expected_id] = value

    monkeypatch.setattr(audio, "has_default_endpoint", lambda flow: True)
    monkeypatch.setattr(audio, "endpoint_identity", lambda flow: active[0])
    monkeypatch.setattr(audio, "read_endpoint", read)
    monkeypatch.setattr(audio, "write_endpoint", write)
    computer = _computer(SettingsProvider((_entry("volume"),)))
    computer.set("setting:volume", "value", 40)
    active[0] = "headset"
    result = computer.restore("last")
    assert not result["confirmed"]
    assert "target changed" in result["not_restored"][0]
    assert volumes == {"speaker": 40, "headset": 40}


def test_partial_theme_failure_never_reports_both_values_changed():
    class BrokenPart(Memory):
        def write(self, raw):
            raise OSError("write failed")

    source = settings.Together((Memory(1), BrokenPart(1)))
    computer = _computer(SettingsProvider((_entry("dark_mode", source=source),)))
    with pytest.raises(ComputerError, match="Only part"):
        computer.set("setting:dark_mode", "value", "on")
    assert source.read() == (0, 1)
    assert not computer.journal.entries()[-1].confirmed


def test_catalogue_ids_are_unique_and_addressable():
    ids = [s.id for s in CATALOGUE]
    assert len(ids) == len(set(ids))
    assert all(i.replace("_", "").isalnum() for i in ids)
    for wanted in (
        "dark_mode",
        "wallpaper",
        "volume",
        "mute",
        "microphone_volume",
        "microphone_mute",
        "screen_timeout",
        "sleep_timeout",
        "taskbar_autohide",
        "transparency",
        "power_mode",
        "keep_awake",
        "time_zone",
        "night_light",
        "do_not_disturb",
    ):
        assert wanted in ids


@pytest.mark.parametrize(
    "query, expected",
    [
        ("dark mode", "dark_mode"),
        ("turn on dark mode", "dark_mode"),
        ("light theme", "dark_mode"),
        ("wallpaper", "wallpaper"),
        ("blue light", "night_light"),
        ("dnd", "do_not_disturb"),
        ("screen off", "screen_timeout"),
        ("uac", "user_account_control"),
        ("caffeine", "keep_awake"),
        ("timezone", "time_zone"),
    ],
)
def test_find_matches_id_name_and_aliases(query, expected):
    hits = [s.id for s in CATALOGUE if matches(s, query)]
    assert expected in hits


def test_find_requires_every_meaningful_word():
    assert [s.id for s in CATALOGUE if matches(s, "mic mute")] == ["microphone_mute"]
    assert not [s for s in CATALOGUE if matches(s, "spaceship")]
    assert all(matches(s, "") for s in CATALOGUE)


def test_settings_without_an_api_say_how_to_change_them():
    no_api = [s for s in CATALOGUE if s.source is None]
    assert {s.id for s in no_api} >= {"night_light", "do_not_disturb"}
    for entry in no_api:
        assert not entry.settable
        note = entry.note_now()
        assert "ms-settings:" in note and "control" in note


def test_security_settings_are_refused():
    for setting_id in ("firewall", "user_account_control"):
        assert _entry(setting_id).risk_now() is Risk.REFUSED


# -- codecs ----------------------------------------------------------------------


def test_on_off_coerces_common_words_and_rejects_others():
    codec = OnOff(1, 0)
    assert [codec.encode(v) for v in ("on", "True", "yes", 1, True)] == [1] * 5
    assert [codec.encode(v) for v in ("off", "false", "0", False)] == [0] * 4
    assert codec.decode(1) == "on" and codec.decode(0) == "off"
    with pytest.raises(NotSupported):
        codec.encode("maybe")


def test_number_checks_range_and_accepts_percent_text():
    codec = Number(0, 100, "%")
    assert codec.encode("40") == 40 and codec.encode("40%") == 40
    assert codec.encode(33.6) == 34
    for bad in ("101", "-1", "loud"):
        with pytest.raises(NotSupported):
            codec.encode(bad)


def test_minutes_round_trip_through_seconds():
    codec = Minutes()
    assert codec.encode("never") == 0
    assert codec.encode("1.5") == 90 and codec.decode(90) == 1.5
    assert codec.encode(20) == 1200 and codec.decode(1200) == 20
    with pytest.raises(NotSupported):
        codec.encode("soon")


def test_dark_mode_choice_covers_mixed_states():
    codec = _entry("dark_mode").codec
    assert codec.encode("on") == (0, 0) and codec.encode("off") == (1, 1)
    assert codec.decode((0, 1)) == "apps_only"
    assert codec.encode("Apps only") == (0, 1)
    with pytest.raises(NotSupported, match="Choices"):
        codec.encode("purple")


def test_choice_labels_can_be_built_at_call_time():
    codec = Choice(lambda: {"g1": "Balanced", "g2": "High performance"})
    assert codec.encode("high performance") == "g2"
    assert codec.values() == ("Balanced", "High performance")


def test_named_suggests_close_matches():
    codec = Named(lambda: ["Pacific Standard Time", "Mountain Standard Time"])
    assert codec.encode("pacific standard time") == "Pacific Standard Time"
    with pytest.raises(NotSupported, match="Did you mean"):
        codec.encode("Pacific Time")


def test_profiles_summarise_mixed_states():
    codec = Profiles(("domain", "private", "public"))
    assert codec.decode((1, 1, 1)) == "on"
    assert codec.decode((0, 0, 0)) == "off"
    assert codec.decode((1, 1, 0)) == "domain on, private on, public off"


FIXED, REMOTE = settings.DRIVE_FIXED, 4


def _picture(value, *, drives=None, links=None, files=(), size=1000, touched=None):
    """Validate *value* with fake drive types, links and files; record each touch."""
    drives = drives or {}
    links = links or {}
    touched = touched if touched is not None else []

    def kind_of(root):
        touched.append(("drive", root))
        return drives.get(root, FIXED)

    def link_target(path):
        touched.append(("link", path))
        return links.get(path)

    def is_file(path):
        touched.append(("file", path))
        return path in files

    return settings.resolve_local_picture(
        value,
        types=settings._IMAGE_TYPES,
        kind_of=kind_of,
        link_target=link_target,
        is_file=is_file,
        size_of=lambda path: size,
        max_bytes=10_000,
    )


@pytest.mark.parametrize(
    "value",
    [
        r"\\attacker\share\a.jpg",
        "//attacker/share/a.jpg",
        r"\/attacker/share/a.jpg",
        r"\\?\C:\Pictures\a.jpg",
        r"\\.\C:\Pictures\a.jpg",
        r"\\?\UNC\attacker\share\a.jpg",
        "file://attacker/share/a.jpg",
        "https://example.com/a.jpg",
        "a.jpg",
        r"Pictures\a.jpg",
        "C:a.jpg",
        r"C:\Pictures\a.jpg:hidden",
        r"C:\Pictures\a:b.jpg",
        r"C:\Pictures\a.exe",
        r"%LOGONSERVER%\share\a.jpg",
        "",
        "C:\\Pictures\\a\x00.jpg",
    ],
)
def test_picture_path_refused_before_touching_anything(value):
    touched = []
    with pytest.raises(NotSupported):
        _picture(value, touched=touched)
    assert touched == []


@pytest.mark.parametrize("kind", [REMOTE, 0, 1, 5])
def test_picture_on_a_network_or_unknown_drive_is_refused(kind):
    touched = []
    with pytest.raises(NotSupported, match="not a local disk"):
        _picture(r"Z:\Pictures\a.jpg", drives={"Z:\\": kind}, touched=touched)
    assert touched == [("drive", "Z:\\")]


@pytest.mark.parametrize(
    "target",
    [
        r"\\?\UNC\attacker\share",
        r"\\attacker\share",
        r"\??\UNC\attacker\share",
        r"Z:\mapped",
    ],
)
def test_links_to_the_network_are_refused_before_being_followed(target):
    touched = []
    links = {r"C:\Pictures": target}
    with pytest.raises(NotSupported):
        _picture(
            r"C:\Pictures\a.jpg", drives={"Z:\\": REMOTE}, links=links, touched=touched
        )
    assert ("link", r"C:\Pictures\a.jpg") not in touched
    assert not [t for t in touched if t[0] == "file"]


def test_link_loops_are_refused():
    links = {r"C:\a": r"C:\b", r"C:\b": r"C:\a"}
    with pytest.raises(NotSupported, match="too many links"):
        _picture(r"C:\a\x.jpg", links=links)


def test_links_are_resolved_and_the_final_target_checked():
    real = r"D:\Real\beach.jpg"
    touched = []
    links = {r"C:\Pictures": r"\\?\D:\Real"}
    path = _picture(
        r"C:\Pictures\beach.jpg", links=links, files=(real,), touched=touched
    )
    assert path == real
    assert [t[1] for t in touched if t[0] == "drive"] == ["C:\\", "D:\\"]
    relative = {r"C:\Pictures\link": r"..\Other"}
    other = r"C:\Other\a.png"
    assert _picture(r"C:\Pictures\link\a.png", links=relative, files=(other,)) == other


def test_picture_must_exist_and_be_small_enough():
    with pytest.raises(NotSupported, match="no picture"):
        _picture(r"C:\Pictures\gone.jpg")
    huge = r"C:\Pictures\huge.jpg"
    with pytest.raises(NotSupported, match="MB"):
        _picture(huge, files=(huge,), size=50_000_000)


def test_wallpaper_codec_uses_the_guard():
    codec = ImageFile(kind_of=lambda root: REMOTE, link_target=lambda p: None)
    with pytest.raises(NotSupported, match="not a local disk"):
        codec.encode(r"Z:\Pictures\a.jpg")
    with pytest.raises(NotSupported):
        codec.encode(r"\\attacker\share\a.jpg")


def test_only_the_wallpaper_takes_a_path():
    path_codecs = [s.id for s in CATALOGUE if isinstance(s.codec, ImageFile)]
    assert path_codecs == ["wallpaper"]
    for entry in CATALOGUE:
        assert (
            isinstance(
                entry.codec,
                (ImageFile, OnOff, Number, Minutes, Choice, Named, Profiles),
            )
            or not entry.settable
        )


# -- the provider through the engine ---------------------------------------------


def _fake_catalogue(**sources: Source):
    return tuple(
        _entry(setting_id, source=source, probe=lambda: True)
        for setting_id, source in sources.items()
    )


def test_set_reads_back_and_restore_last_undoes():
    dark = Memory((1, 1))
    pc = _computer(SettingsProvider(_fake_catalogue(dark_mode=dark)))
    done = pc.set("setting:dark_mode", "value", "on")
    assert done["confirmed"] and done["was"] == "off" and done["now"] == "on"
    assert dark.raw == (0, 0)
    assert pc.restore("last")["confirmed"]
    assert dark.raw == (1, 1)


def test_save_settings_restores_every_change_since():
    dark, volume = Memory((1, 1)), Memory(70)
    pc = _computer(SettingsProvider(_fake_catalogue(dark_mode=dark, volume=volume)))
    pc.set("setting:volume", "value", "20")
    handle = pc.save("settings")["handle"]
    pc.set("setting:dark_mode", "value", "on")
    pc.set("setting:volume", "value", 55)
    result = pc.restore(handle)
    assert result["confirmed"] and len(result["restored"]) == 2
    assert dark.raw == (1, 1) and volume.raw == 20


def test_a_change_that_does_not_stick_is_not_confirmed():
    pc = _computer(SettingsProvider(_fake_catalogue(volume=Memory(70, sticky=True))))
    with pytest.raises(NotConfirmed):
        pc.set("setting:volume", "value", 30)


def test_out_of_range_and_unknown_values_fail_before_writing():
    volume, dark = Memory(70), Memory((1, 1))
    pc = _computer(SettingsProvider(_fake_catalogue(volume=volume, dark_mode=dark)))
    with pytest.raises(NotSupported):
        pc.set("setting:volume", "value", 150)
    with pytest.raises(NotSupported):
        pc.set("setting:dark_mode", "value", "purple")
    assert volume.writes == [] and dark.writes == []


def test_find_lists_values_units_and_choices():
    pc = _computer(
        SettingsProvider(
            _fake_catalogue(screen_timeout=Memory(600), dark_mode=Memory((0, 1)))
        )
    )
    results = {r["address"]: r for r in pc.find("setting")["results"]}
    assert results["setting:screen_timeout"]["properties"] == {
        "value": 10,
        "unit": "minutes (0 = never)",
    }
    dark = results["setting:dark_mode"]["properties"]
    assert dark["value"] == "apps_only" and "windows_only" in dark["choices"]


def test_unrestorable_state_is_classified_and_noted(monkeypatch):
    monkeypatch.setattr(settings, "background_type", lambda: 3)
    pc = _computer(SettingsProvider(_fake_catalogue(wallpaper=Memory("C:/old.jpg"))))
    args = {"address": "setting:wallpaper", "property": "value"}
    assert pc.classify("set", args) is Risk.UNRESTORABLE
    assert pc.needs_person("set", args)
    assert "Windows Spotlight" in pc.get("setting:wallpaper")["note"]
    monkeypatch.setattr(settings, "background_type", lambda: 0)
    assert pc.classify("set", args) is Risk.REVERSIBLE


def test_time_zone_is_admin_without_the_privilege(monkeypatch):
    catalogue = (_entry("time_zone", source=Memory("UTC"), note=""),)
    provider = SettingsProvider(catalogue)
    pc = _computer(provider)
    args = {"address": "setting:time_zone", "property": "value"}
    monkeypatch.setattr(settings, "has_privilege", lambda name: False)
    assert pc.classify("set", args) is Risk.ADMIN
    monkeypatch.setattr(settings, "has_privilege", lambda name: True)
    assert pc.classify("set", args) is Risk.REVERSIBLE


def test_refused_and_not_settable_entries():
    catalogue = _fake_catalogue(firewall=Memory((1, 1, 1)), text_scale=Memory(100)) + (
        _entry("night_light"),
    )
    pc = _computer(SettingsProvider(catalogue))
    with pytest.raises(Refused):
        pc.set("setting:firewall", "value", "off")
    for setting_id in ("text_scale", "night_light"):
        with pytest.raises(NotSupported, match="ms-settings:"):
            pc.set(f"setting:{setting_id}", "value", "on")
    found = {r["address"]: r for r in pc.find("setting")["results"]}
    assert "settable" not in found["setting:firewall"]
    assert "value" not in found["setting:night_light"].get("properties", {})
    with pytest.raises(NotSupported, match="ms-settings:nightlight"):
        pc.get("setting:night_light", "value")


def test_entries_that_fail_their_probe_are_not_offered():
    catalogue = (
        _entry("screen_timeout_battery", source=Memory(300), probe=lambda: False),
    )
    pc = _computer(SettingsProvider(catalogue))
    assert pc.find("setting")["total"] == 0
    with pytest.raises(NotFound):
        pc.get("setting:screen_timeout_battery", "value")


def test_a_failed_read_is_reported_in_the_note():
    pc = _computer(SettingsProvider(_fake_catalogue(volume=Memory(1, broken=True))))
    result = pc.find("setting")["results"][0]
    assert "Reading it failed" in result["note"] and "value" not in result.get(
        "properties", {}
    )


# -- audio -----------------------------------------------------------------------


class _DirectCom:
    def call(self, fn, timeout=0):
        return fn()


@pytest.fixture
def fake_audio(monkeypatch):
    state: Dict[str, Any] = {"default": ("{0.0.0.00000000}.{aaaa}",) * 2}
    devices = [
        ("{0.0.0.00000000}.{AAAA}", "Speakers", "output", True),
        ("{0.0.0.00000000}.{bbbb}", "Headphones", "output", True),
        ("{0.0.0.00000000}.{cccc}", "Old headset", "output", False),
        ("{0.0.1.00000000}.{dddd}", "Microphone", "input", True),
    ]
    state["default"] = (devices[0][0],) * 2

    def listing() -> List[audio.AudioDevice]:
        return [
            audio.AudioDevice(
                i, n, f, i == state["default"][0] if f == "output" else True, c
            )
            for i, n, f, c in devices
        ]

    def set_default(endpoint_id, roles=audio.ROLES):
        current = list(state["default"])
        for role in roles:
            current[role] = endpoint_id
        state["default"] = tuple(current)

    monkeypatch.setattr(audio, "COM", _DirectCom())
    monkeypatch.setattr(audio, "list_devices", listing)
    monkeypatch.setattr(audio, "_current_defaults", lambda flow: state["default"])
    monkeypatch.setattr(audio, "_set_default", set_default)
    return state


def test_audio_device_keys_are_the_stable_guid():
    assert audio.device_key("{0.0.0.00000000}.{AbCd-12}") == "abcd-12"


def test_audio_find_and_switch_default_then_undo(fake_audio):
    pc = _computer(audio.AudioProvider())
    found = pc.find("device", "headphones")["results"]
    assert [r["address"] for r in found] == ["device:audio/bbbb"]
    assert found[0]["properties"] == {
        "name": "Headphones",
        "type": "output",
        "default": False,
        "connected": True,
    }
    done = pc.set("device:audio/bbbb", "default", "on")
    assert done["confirmed"] and fake_audio["default"][0].endswith("{bbbb}")
    assert pc.restore("last")["confirmed"]
    assert fake_audio["default"][0].endswith("{AAAA}")


def test_audio_default_cannot_be_cleared_without_a_successor(fake_audio):
    pc = _computer(audio.AudioProvider())
    with pytest.raises(NotSupported, match="always has one default"):
        pc.set("device:audio/aaaa", "default", "off")


def test_unplugged_device_is_not_settable(fake_audio):
    pc = _computer(audio.AudioProvider())
    resource = pc.get("device:audio/cccc")
    assert "settable" not in resource and "Unplugged" in resource["note"]
    with pytest.raises(NotSupported):
        pc.set("device:audio/cccc", "default", True)


def test_other_device_addresses_are_not_audio(fake_audio):
    provider = audio.AudioProvider()
    with pytest.raises(NotFound):
        provider.describe("device:usb/1234")


# -- display ---------------------------------------------------------------------


def test_display_helpers():
    assert display.display_number("\\\\.\\DISPLAY12") == 12
    assert (
        display.wmi_instance_prefix("\\\\?\\DISPLAY#BOE0900#4&2f&0&UID8#{e6f07b5f}")
        == "display\\boe0900\\4&2f&0&uid8"
    )
    for low, high in ((0, 100), (0, 255), (10, 90)):
        for pct in (0, 37, 50, 100):
            back = display.to_percent(low, display.from_percent(low, high, pct), high)
            assert abs(back - pct) <= 1


class _FakeBrightness(display.Brightness):
    def __init__(self, value):
        self.value = value

    def read(self):
        return self.value

    def write(self, percent):
        # Like a monitor with 50 steps: odd percents land on the even one below.
        self.value = percent - percent % 2
        return self.value


def _displays():
    return [
        display.Display(1, "\\\\.\\DISPLAY1", "Panel", 2560, 1600, 120, 150, True),
        display.Display(2, "\\\\.\\DISPLAY2", "Monitor", 1920, 1080, 60, 100, False),
    ]


def test_display_brightness_only_where_supported(monkeypatch):
    provider = display.DisplayProvider()
    panel = _FakeBrightness(70)
    monkeypatch.setattr(provider, "_displays", _displays)
    monkeypatch.setattr(
        provider,
        "_support_of",
        lambda d: (panel, "") if d.number == 1 else (None, display.NO_BRIGHTNESS),
    )
    pc = _computer(provider)
    found = {r["address"]: r for r in pc.find("display")["results"]}
    assert found["display:1"]["properties"]["brightness"] == 70
    assert found["display:1"]["properties"]["scale"] == 150
    assert "brightness" not in found["display:2"]["properties"]
    assert "DDC/CI" in found["display:2"]["note"]
    assert pc.set("display:1", "brightness", "40")["confirmed"] and panel.value == 40
    assert pc.set("display:1", "brightness", "41")["now"] == 40
    assert pc.restore("last")["confirmed"] and panel.value == 40
    assert pc.restore("last")["confirmed"] and panel.value == 70
    with pytest.raises(NotSupported, match="DDC/CI"):
        pc.set("display:2", "brightness", 50)
    with pytest.raises(NotSupported):
        pc.set("display:1", "resolution", "800x600")
    assert [r["address"] for r in pc.find("display", "primary")["results"]] == [
        "display:1"
    ]


def test_display_summary_reuses_probe_but_brightness_and_reconnect_are_live(
    monkeypatch,
):
    from types import SimpleNamespace

    reads = []
    now = [1.0]
    external = dataclasses.replace(_displays()[1], handle=9)
    provider = display.DisplayProvider()
    monkeypatch.setattr(provider, "_displays", lambda: [external])
    monkeypatch.setattr(display, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def read(handle, fn):
        assert fn is display._ddc_range
        reads.append(handle)
        return 0, len(reads), 100

    monkeypatch.setattr(display, "_with_physical", read)
    assert provider.find("display", "")[0].properties["brightness"] == 1
    assert provider.describe("display:2").properties["brightness"] == 1
    assert provider.get("display:2", "brightness") == 2
    assert provider.describe("display:2").properties["brightness"] == 2
    now[0] += display.DDC_SUMMARY_TTL + 0.001
    assert provider.describe("display:2").properties["brightness"] == 3
    external = dataclasses.replace(external, handle=12)
    assert provider.describe("display:2").properties["brightness"] == 4
    assert reads == [9, 9, 9, 12]


@pytest.mark.parametrize("fail", [False, True])
def test_ddc_write_discards_previous_summary_even_on_error(monkeypatch, fail):
    values = iter([70, 30])

    def physical(handle, fn):
        if fn is display._ddc_range:
            return 0, next(values), 100
        if fail:
            raise ComputerError("monitor busy")
        return 30

    monkeypatch.setattr(display, "_with_physical", physical)
    monitor = display.DdcBrightness(9)
    assert monitor.read() == 70
    if fail:
        with pytest.raises(ComputerError, match="monitor busy"):
            monitor.write(30)
    else:
        assert monitor.write(30) == 30
    assert monitor.summary() == 30


def test_only_built_in_panels_ask_wmi_and_say_why_not(monkeypatch):
    asked = []

    def wmi_fails():
        asked.append(1)
        raise ComputerError("WMI says: Not supported")

    monkeypatch.setattr(display, "wmi_panels", wmi_fails)
    monkeypatch.setattr(
        display.DdcBrightness,
        "read",
        lambda self: (_ for _ in ()).throw(NotSupported("x")),
    )
    provider = display.DisplayProvider()
    external, panel = _displays()[1], dataclasses.replace(_displays()[0], built_in=True)
    assert provider._support_of(external) == (None, display.NO_BRIGHTNESS)
    assert asked == []
    found, why = provider._support_of(panel)
    assert found is None and "Not supported" in why and asked == [1]
    provider._support_of(panel)
    assert asked == [1], "the answer is cached"


# -- media -----------------------------------------------------------------------


def test_media_helpers():
    assert media.app_name("Spotify.exe") == "Spotify"
    assert (
        media.app_name("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic")
        == "ZuneMusic"
    )
    assert media.session_keys(["a", "b", "a"]) == ["a", "b", "a#2"]
    before = media.Playing("a", "A", "Song", "Band", media.PAUSED, ("play",))
    playing = dataclasses.replace(before, status=media.PLAYING)
    assert media.is_done("play", before, playing)
    assert not media.is_done("pause", before, playing)
    assert not media.is_done("next", before, playing)
    assert media.is_done("next", before, dataclasses.replace(before, title="Other"))
    assert not media.is_done("play", before, None)


def test_media_offers_only_enabled_actions(monkeypatch):
    provider = media.MediaProvider()
    item = media.Playing(
        "Spotify.exe", "Spotify", "Song", "Band", media.PLAYING, ("pause", "next")
    )
    monkeypatch.setattr(provider, "_all", lambda: [item])
    pc = _computer(provider)
    result = pc.find("media", "spotify")["results"][0]
    assert result["address"] == "media:Spotify.exe" and result["actions"] == [
        "pause",
        "next",
    ]
    assert result["properties"]["playing"] is True
    assert (
        pc.classify("act", {"address": "media:Spotify.exe", "action": "pause"})
        is Risk.REVERSIBLE
    )
    with pytest.raises(NotSupported):
        pc.act("media:Spotify.exe", "play")


def test_media_find_is_empty_when_nothing_plays(monkeypatch):
    provider = media.MediaProvider()
    monkeypatch.setattr(provider, "_all", lambda: [])
    assert _computer(provider).find("media")["total"] == 0


def test_media_action_reports_what_it_confirmed(monkeypatch):
    provider = media.MediaProvider()
    item = media.Playing("app", "App", "Song", "", media.PLAYING, ("pause",))
    monkeypatch.setattr(provider, "_all", lambda: [item])
    monkeypatch.setattr(
        media,
        "_in_new_thread",
        lambda make, what, timeout: {
            "confirmed": False,
            "detail": "the playback state did not change",
        },
    )
    with pytest.raises(NotConfirmed, match="did not change"):
        _computer(provider).act("media:app", "pause")


# -- session ---------------------------------------------------------------------


def test_session_helpers():
    assert session.battery_text(128, 255) == "no battery"
    assert session.battery_text(255, 255) == "no battery"
    assert session.battery_text(8, 54) == "54% (charging)"
    assert session.battery_text(1, 80) == "80%"
    assert session.on_mains_value(1) is True and session.on_mains_value(255) is None


@pytest.fixture
def fake_session(monkeypatch):
    calls: List[str] = []
    for name, action in list(session.ACTIONS.items()):
        monkeypatch.setitem(
            session.ACTIONS,
            name,
            dataclasses.replace(
                action, run=lambda n=name: calls.append(n) or {"confirmed": True}
            ),
        )
    provider = session.SessionProvider(
        read=lambda: {
            "battery": "no battery",
            "on_mains": True,
            "uptime_hours": 3.5,
            "pending_restart": False,
        }
    )
    return _computer(provider), calls


def test_session_actions_are_classified(fake_session):
    pc, calls = fake_session
    for action in ("restart", "shut_down", "sign_out"):
        args = {"address": session.ADDRESS, "action": action}
        assert pc.classify("act", args) is Risk.CONSEQUENTIAL
        assert pc.needs_person("act", args)
    for action in ("lock", "sleep"):
        assert (
            pc.classify("act", {"address": session.ADDRESS, "action": action})
            is Risk.REVERSIBLE
        )
    assert (
        pc.classify("act", {"address": session.ADDRESS, "action": "explode"})
        is Risk.CONSEQUENTIAL
    )
    assert calls == []


def test_session_reads_and_dispatches(fake_session):
    pc, calls = fake_session
    assert pc.get(session.ADDRESS, "battery")["value"] == "no battery"
    assert pc.find("session", "restart")["total"] == 1
    assert pc.find("session", "spaceship")["total"] == 0
    assert pc.act(session.ADDRESS, "lock")["confirmed"]
    assert calls == ["lock"]
    with pytest.raises(NotSupported):
        pc.act(session.ADDRESS, "hibernate")
    with pytest.raises(NotSupported):
        pc.set(session.ADDRESS, "battery", "100%")


def test_same_value_matches_provider_outputs():
    assert same_value(True, "on") and same_value("off", False)
    assert same_value(20, "20") and same_value("Balanced", "balanced")


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e999", "40; rm"])
def test_numbers_refuse_non_finite_and_junk(value):
    for codec in (Number(0, 100), Minutes()):
        with pytest.raises(NotSupported):
            codec.encode(value)


def test_find_offers_the_closest_catalogue_entries_for_a_wordy_query(monkeypatch):
    # The wallpaper entry asks the registry what kind of background is set.
    monkeypatch.setattr(settings, "background_type", lambda: 0)
    pc = _computer(
        SettingsProvider(
            _fake_catalogue(
                wallpaper=Memory("C:/old.jpg"),
                volume=Memory(40),
                mute=Memory(0),
                do_not_disturb=Memory(0),
                dark_mode=Memory((1, 1)),
            )
        )
    )
    out = pc.find("setting", "wallpaper background picture frame")
    assert out["results"][0]["address"] == "setting:wallpaper"
    assert "closest" in out["note"]
    out = pc.find("setting", "sound volume mute")
    assert {r["address"] for r in out["results"]} == {"setting:volume", "setting:mute"}
    out = pc.find("setting", "do not disturb focus notifications")
    assert out["results"][0]["address"] == "setting:do_not_disturb"
    out = pc.find("setting", "spaceship rocket")
    assert out["results"] == [] and "closest" not in out["note"]
