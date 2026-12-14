# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Power, temperature and battery readings for the resource strip, on every OS.

The Linux and macOS readers take their sysfs roots and ioreg output as inputs,
so these run on any machine against recorded sensor files.
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from gaia.ui import resource_monitor as rm
from gaia.ui.routers import resources as resources_router

# ── Windows ──────────────────────────────────────────────────────────────────


class FakeQuery:
    """A PDH query whose arrays are set per counter name, or raise."""

    def __init__(self, arrays):
        self.arrays = arrays
        self.collected = 0
        self.closed = False

    def collect(self):
        self.collected += 1

    def array(self, name):
        value = self.arrays[name]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


def test_windows_power_is_the_package_meter_not_the_zero_total():
    query = FakeQuery(
        {
            "power": [
                ("RAPL_Package0_PKG", 33_500.0),
                ("_Total", 0.0),
                ("RAPL_Package0_Core0_CORE", 2_000.0),
            ]
        }
    )
    reading = rm.WindowsPower(query).read()
    assert reading == rm.PowerReading(watts=33.5, source="chip")
    assert query.collected == 1


def test_windows_power_waits_for_a_second_reading_of_a_rate():
    query = FakeQuery(
        {"power": rm.PdhStatusError("PdhGetFormattedCounterArray", 0xC0000BBA)}
    )
    assert rm.WindowsPower(query).read() is None


def test_windows_power_without_a_package_meter_has_no_reading():
    assert rm.WindowsPower(FakeQuery({"power": [("_Total", 0.0)]})).read() is None


def test_windows_power_raises_any_other_counter_failure():
    query = FakeQuery(
        {"power": rm.PdhStatusError("PdhGetFormattedCounterArray", 0xC0000BBC)}
    )
    with pytest.raises(rm.PdhStatusError):
        rm.WindowsPower(query).read()


@pytest.mark.parametrize("status", [0xC0000BB8, 0xC0000BB9])
def test_a_windows_without_the_counter_is_absent_not_an_error(monkeypatch, status):
    def missing(_paths):
        raise rm.PdhStatusError("PdhAddEnglishCounter", status)

    monkeypatch.setattr(rm, "_collected", missing)
    assert rm.open_windows_power() is rm.ABSENT
    assert rm.open_windows_heat() is rm.ABSENT


def test_a_windows_counter_that_breaks_is_an_error(monkeypatch):
    def broken(_paths):
        raise rm.PdhStatusError("PdhOpenQuery", 0xC0000BC0)

    monkeypatch.setattr(rm, "_collected", broken)
    with pytest.raises(rm.PdhStatusError):
        rm.open_windows_power()


def zones(temps_dk, limits=(), reasons=()):
    return FakeQuery(
        {
            "temp": [(f"\\_TZ.TZ0{i}", v) for i, v in enumerate(temps_dk)],
            "limit": [(f"\\_TZ.TZ0{i}", v) for i, v in enumerate(limits)],
            "reasons": [(f"\\_TZ.TZ0{i}", v) for i, v in enumerate(reasons)],
        }
    )


def test_windows_heat_is_the_hottest_zone_in_celsius():
    reading = rm.WindowsHeat(
        zones([3182.0, 3412.0], limits=[100.0, 100.0], reasons=[0, 0])
    ).read()
    assert reading.celsius == pytest.approx(68.05)
    assert reading.throttled is False
    assert reading.speed_percent == 100.0
    assert reading.source == "board" and reading.level is None


def test_windows_heat_ignores_zones_reporting_nothing_real():
    # 0 K and an absurd value are firmware placeholders, not temperatures.
    reading = rm.WindowsHeat(zones([0.0, 3182.0, 99999.0])).read()
    assert reading.celsius == pytest.approx(45.05)


def test_windows_heat_ignores_the_throttle_figures_of_a_placeholder_zone():
    # Zone 1 reports 0 K and a 0% limit: firmware with nothing real behind it.
    query = zones([3182.0, 0.0], limits=[100.0, 0.0], reasons=[0, 0])
    reading = rm.WindowsHeat(query).read()
    assert reading.throttled is False
    assert reading.speed_percent == 100.0


def test_windows_heat_with_only_placeholder_zones_has_no_reading():
    assert rm.WindowsHeat(zones([0.0])).read() is None


@pytest.mark.parametrize(
    "limits, reasons, throttled, speed",
    [
        ([62.0, 100.0], [0, 0], True, 62.0),  # held to 62% of full speed
        ([100.0], [4], True, 100.0),  # a throttle reason with no passive limit
        ([], [], None, None),  # this firmware reports neither
    ],
)
def test_windows_heat_says_when_it_is_slowing_to_cool(
    limits, reasons, throttled, speed
):
    reading = rm.WindowsHeat(zones([3500.0], limits, reasons)).read()
    assert reading.throttled is throttled
    assert reading.speed_percent == speed


# ── Linux ────────────────────────────────────────────────────────────────────


def hwmon(root: Path, n: int, name: str, files: dict) -> Path:
    dev = root / f"hwmon{n}"
    dev.mkdir(parents=True)
    (dev / "name").write_text(name + "\n")
    for leaf, value in files.items():
        (dev / leaf).write_text(f"{value}\n")
    return dev


def test_linux_heat_reads_the_amd_chip_sensor_by_its_label(tmp_path):
    hwmon(tmp_path, 0, "nvme", {"temp1_input": 41000})
    hwmon(
        tmp_path,
        1,
        "k10temp",
        {
            "temp1_input": 48000,
            "temp1_label": "Tccd1",
            "temp3_input": 63500,
            "temp3_label": "Tctl",
        },
    )
    reader = rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu")
    reading = reader.read()
    assert reading.celsius == 63.5 and reading.source == "cpu"
    assert reading.throttled is None  # AMD has no throttle counter to read


def test_linux_heat_prefers_the_die_over_the_fan_control_offset(tmp_path):
    # Zen 1/Zen+ X parts report Tctl with a +10..27 °C fan-control offset.
    hwmon(
        tmp_path,
        0,
        "k10temp",
        {
            "temp1_input": 72000,
            "temp1_label": "Tctl",
            "temp2_input": 52000,
            "temp2_label": "Tdie",
        },
    )
    assert (
        rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu").read().celsius == 52.0
    )


def test_linux_heat_prefers_the_cpu_driver_over_the_board_zone(tmp_path):
    hwmon(tmp_path, 0, "acpitz", {"temp1_input": 30000})
    hwmon(
        tmp_path,
        1,
        "coretemp",
        {"temp1_input": 71000, "temp1_label": "Package id 0", "temp2_input": 66000},
    )
    reading = rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu").read()
    assert reading.celsius == 71.0 and reading.source == "cpu"


def test_linux_heat_uses_the_board_zone_when_it_is_all_there_is(tmp_path):
    hwmon(tmp_path, 0, "acpitz", {"temp1_input": 44000})
    reading = rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu").read()
    assert reading.celsius == 44.0 and reading.source == "board"


def test_linux_without_a_temperature_sensor_is_absent(tmp_path):
    hwmon(tmp_path, 0, "nvme", {"temp1_input": 41000})
    assert rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu") is rm.ABSENT
    assert rm.open_linux_heat(hwmon=tmp_path / "missing", cpus=tmp_path) is rm.ABSENT


def test_linux_heat_says_it_is_slowing_when_intels_throttle_count_grows(tmp_path):
    hwmon(
        tmp_path, 0, "coretemp", {"temp1_input": 99000, "temp1_label": "Package id 0"}
    )
    counts = []
    for cpu in ("cpu0", "cpu1"):
        d = tmp_path / "cpu" / cpu / "thermal_throttle"
        d.mkdir(parents=True)
        (d / "package_throttle_count").write_text("5\n")
        counts.append(d / "package_throttle_count")
    reader = rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu")
    assert reader.read().throttled is None  # first reading is only a baseline
    assert reader.read().throttled is False  # unchanged
    counts[1].write_text("6\n")
    assert reader.read().throttled is True
    assert reader.read().throttled is False


def test_a_linux_temperature_that_stops_reading_is_an_error(tmp_path):
    dev = hwmon(tmp_path, 0, "k10temp", {"temp1_input": 50000})
    reader = rm.open_linux_heat(hwmon=tmp_path, cpus=tmp_path / "cpu")
    (dev / "temp1_input").unlink()
    with pytest.raises(rm.ResourceProbeError, match="temp1_input"):
        reader.read()


def amdgpu(
    root: Path, n: int, micro_watts: int, leaf="power1_average", status="active"
):
    dev = hwmon(root, n, "amdgpu", {leaf: micro_watts})
    (dev / "device" / "power").mkdir(parents=True)
    (dev / "device" / "power" / "runtime_status").write_text(status + "\n")
    return dev


def test_linux_power_is_the_graphics_drivers_sensor(tmp_path):
    amdgpu(tmp_path, 0, 88_250_000)
    reader = rm.open_linux_power(hwmon=tmp_path, supply=tmp_path / "supply")
    assert reader.read() == rm.PowerReading(watts=88.25, source="graphics")


def test_linux_power_reads_power1_input_where_there_is_no_average(tmp_path):
    amdgpu(tmp_path, 0, 41_000_000, leaf="power1_input")
    reader = rm.open_linux_power(hwmon=tmp_path, supply=tmp_path / "supply")
    assert reader.read().watts == 41.0


def test_linux_power_adds_both_gpus_and_leaves_a_sleeping_one_asleep(tmp_path):
    amdgpu(tmp_path, 0, 30_000_000)
    sleeping = amdgpu(tmp_path, 1, 999_000_000, status="suspended")
    reader = rm.open_linux_power(hwmon=tmp_path, supply=tmp_path / "supply")
    (sleeping / "power1_average").unlink()  # reading it would fail or wake it
    assert reader.read().watts == 30.0


def test_a_sleeping_gpu_has_no_power_figure_not_zero(tmp_path):
    amdgpu(tmp_path, 0, 30_000_000, status="suspended")
    reader = rm.open_linux_power(hwmon=tmp_path, supply=tmp_path / "supply")
    assert reader.read() is None


def test_a_laptop_with_its_gpu_asleep_reads_the_battery(tmp_path):
    amdgpu(tmp_path / "hwmon", 0, 30_000_000, status="suspended")
    battery(tmp_path / "supply", "Discharging", power_now=11_500_000)
    reader = rm.open_linux_power(hwmon=tmp_path / "hwmon", supply=tmp_path / "supply")
    assert reader.read() == rm.PowerReading(watts=11.5, source="battery")


def battery(root: Path, status: str, **files) -> Path:
    bat = root / "BAT0"
    bat.mkdir(parents=True)
    (bat / "status").write_text(status + "\n")
    for leaf, value in files.items():
        (bat / leaf).write_text(f"{value}\n")
    return bat


def test_linux_power_without_a_gpu_sensor_is_a_discharging_batterys_draw(tmp_path):
    battery(tmp_path / "supply", "Discharging", power_now=14_200_000)
    reader = rm.open_linux_power(hwmon=tmp_path / "hwmon", supply=tmp_path / "supply")
    assert reader.read() == rm.PowerReading(watts=14.2, source="battery")


def test_linux_battery_power_from_current_and_voltage(tmp_path):
    battery(
        tmp_path / "supply",
        "Discharging",
        current_now=1_000_000,
        voltage_now=15_400_000,
    )
    reader = rm.open_linux_power(hwmon=tmp_path / "hwmon", supply=tmp_path / "supply")
    assert reader.read().watts == pytest.approx(15.4)


def test_a_charging_battery_is_not_a_power_draw(tmp_path):
    battery(tmp_path / "supply", "Charging", power_now=30_000_000)
    reader = rm.open_linux_power(hwmon=tmp_path / "hwmon", supply=tmp_path / "supply")
    assert reader.read() is None


def test_linux_without_any_power_sensor_is_absent(tmp_path):
    assert rm.open_linux_power(hwmon=tmp_path / "h", supply=tmp_path / "s") is rm.ABSENT


def test_a_linux_gpu_power_sensor_that_stops_reading_is_an_error(tmp_path):
    dev = amdgpu(tmp_path, 0, 30_000_000)
    reader = rm.open_linux_power(hwmon=tmp_path, supply=tmp_path / "supply")
    (dev / "power1_average").unlink()
    with pytest.raises(rm.ResourceProbeError, match="power1_average"):
        reader.read()


# ── macOS ────────────────────────────────────────────────────────────────────


def test_a_macs_power_is_its_whole_system_input_when_reported():
    reading = rm.mac_power_reading(
        {"ExternalConnected": True, "PowerTelemetryData": {"SystemPowerIn": 23_456}}
    )
    assert reading == rm.PowerReading(watts=23.456, source="system")


def test_an_unplugged_macbook_reads_its_battery_draw():
    # ioreg prints the negative current as its unsigned 64-bit pattern.
    amps = 2**64 - 1_500
    reading = rm.mac_power_reading(
        {"ExternalConnected": False, "Amperage": amps, "Voltage": 12_000}
    )
    assert reading == rm.PowerReading(watts=18.0, source="battery")


def test_a_plugged_in_mac_without_telemetry_has_no_power_reading():
    assert (
        rm.mac_power_reading(
            {"ExternalConnected": True, "Amperage": 900, "Voltage": 12_500}
        )
        is None
    )


def test_a_charging_unplugged_reading_is_not_a_draw():
    assert (
        rm.mac_power_reading(
            {"ExternalConnected": False, "Amperage": 500, "Voltage": 12_000}
        )
        is None
    )


def test_a_desktop_mac_has_no_power_reading():
    assert rm.open_macos_power(read=lambda: []) is rm.ABSENT


def test_a_macbook_is_asked_for_power_every_few_seconds_not_every_second():
    calls = []

    def read():
        calls.append(1)
        return [{"PowerTelemetryData": {"SystemPowerIn": 10_000 + len(calls)}}]

    reader = rm.open_macos_power(read=read)
    calls.clear()
    got = [reader.read() for _ in range(rm.MacPower.EVERY * 2)]
    assert len(calls) == 2
    assert all(g is not None for g in got)


@pytest.mark.parametrize(
    "state, level, throttled",
    [
        (0, "normal", False),
        (1, "fair", False),
        (2, "serious", True),
        (3, "critical", True),
    ],
)
def test_macos_heat_is_a_level_and_serious_means_slowing(state, level, throttled):
    reading = rm.open_macos_heat(state=lambda: state).read()
    assert (reading.celsius, reading.level, reading.throttled, reading.source) == (
        None,
        level,
        throttled,
        "system",
    )


def test_an_unknown_macos_heat_state_is_an_error():
    with pytest.raises(rm.ResourceProbeError, match="thermal state 7"):
        rm.open_macos_heat(state=lambda: 7).read()


def test_mac_gpu_load_is_read_every_other_sample():
    calls = []

    def read():
        calls.append(1)
        load = len(calls) * 10
        return [
            {
                "model": "Apple M3",
                "PerformanceStatistics": {"Device Utilization %": load},
            }
        ]

    gpus = rm.macos_gpus(read)
    loads = [gpus()[0].percent for _ in range(4)]
    assert len(calls) == 2
    assert loads == [10.0, 10.0, 20.0, 20.0]


def test_mac_gpu_load_comes_from_the_accelerators_statistics():
    entries = [
        {
            "model": "Apple M3 Pro",
            "PerformanceStatistics": {
                "Device Utilization %": 37,
                "In use system memory": 2**30,
            },
        },
        {"PerformanceStatistics": {}},  # an accelerator with no load reported
    ]
    assert rm.mac_gpu_samples(entries) == [
        rm.DeviceSample("ioaccel0", "Apple M3 Pro", "gpu", 37.0, 2**30)
    ]


def test_ioreg_output_is_parsed_as_a_list_of_property_dicts():
    payload = plistlib.dumps([{"ExternalConnected": True}])
    fake = lambda *a, **k: SimpleNamespace(stdout=payload)  # noqa: E731
    assert rm._ioreg("-n", "AppleSmartBattery", run=fake) == [
        {"ExternalConnected": True}
    ]
    empty = lambda *a, **k: SimpleNamespace(stdout=b"")  # noqa: E731
    assert rm._ioreg("-n", "AppleSmartBattery", run=empty) == []


def test_ioreg_that_fails_or_prints_garbage_is_an_error():
    def fails(*_a, **_k):
        raise subprocess.CalledProcessError(1, "ioreg")

    with pytest.raises(rm.ResourceProbeError, match="ioreg"):
        rm._ioreg("-n", "AppleSmartBattery", run=fails)
    garbage = lambda *a, **k: SimpleNamespace(stdout=b"not a plist")  # noqa: E731
    with pytest.raises(rm.ResourceProbeError, match="unreadable"):
        rm._ioreg("-n", "AppleSmartBattery", run=garbage)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Foundation")
def test_this_macs_thermal_state_is_a_known_level():
    assert 0 <= rm._macos_thermal_state()() <= 3


# ── Battery, and putting it together ─────────────────────────────────────────


@pytest.mark.parametrize(
    "battery, on_battery",
    [
        (None, None),
        (SimpleNamespace(percent=80, secsleft=0, power_plugged=False), True),
        (SimpleNamespace(percent=80, secsleft=0, power_plugged=True), False),
        (SimpleNamespace(percent=80, secsleft=0, power_plugged=None), None),
    ],
)
def test_on_battery_is_unplugged_and_none_without_a_battery(
    monkeypatch, battery, on_battery
):
    monkeypatch.setattr(psutil, "sensors_battery", lambda: battery)
    assert rm.read_on_battery() is on_battery


class FixedSensor:
    def __init__(self, value):
        self.value = value
        self.closed = False

    def read(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def close(self):
        self.closed = True


def test_one_broken_sensor_leaves_the_others_reading():
    power = rm.PowerReading(40.0, "chip")
    sensors = rm.Sensors(
        open_power=lambda: FixedSensor(power),
        open_heat=lambda: FixedSensor(OSError("sensor gone")),
        on_battery=lambda: True,
    )
    assert sensors.read() == (power, None, True)


def test_a_sensor_that_keeps_failing_says_why():
    sensors = rm.Sensors(
        open_power=lambda: FixedSensor(
            rm.ResourceProbeError("could not read power1_average")
        ),
        open_heat=lambda: FixedSensor(None),
        on_battery=lambda: None,
    )
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        sensors.read()
    assert "power1_average" in sensors.power_error
    assert sensors.heat_error is None


def test_payload_says_why_power_or_temperature_stopped_reading():
    s = reading(1.0)
    s.power_error = "could not read power1_average"
    out = rm.to_payload([s], 1.0)
    assert out["power"] is None
    assert out["power_error"] == "could not read power1_average"
    assert out["temperature_error"] is None
    resources_router.ResourceUsage(**out)


def test_closing_sensors_closes_what_they_opened():
    power, heat = FixedSensor(None), FixedSensor(None)
    sensors = rm.Sensors(
        open_power=lambda: power, open_heat=lambda: heat, on_battery=lambda: None
    )
    sensors.close()
    assert power.closed and heat.closed


def test_the_posix_probe_carries_its_sensor_readings(tmp_path):
    heat = rm.HeatReading(52.0, None, False, None, "cpu")
    probe = rm.PosixProbe(
        drm_root=tmp_path,
        sensors=lambda: rm.Sensors(
            open_power=lambda: FixedSensor(rm.PowerReading(21.0, "graphics")),
            open_heat=lambda: FixedSensor(heat),
            on_battery=lambda: False,
        ),
    )
    s = probe.sample()
    probe.close()
    assert (s.power, s.heat, s.on_battery) == (
        rm.PowerReading(21.0, "graphics"),
        heat,
        False,
    )


def test_the_posix_probe_reads_mac_gpus_through_the_accelerator(tmp_path):
    probe = rm.PosixProbe(
        drm_root=tmp_path,
        sensors=rm.Sensors,
        mac_gpus=lambda: (
            lambda: [rm.DeviceSample("ioaccel0", "Apple M3", "gpu", 12.0)]
        ),
    )
    s = probe.sample()
    probe.close()
    assert [(d.name, d.percent) for d in s.devices] == [("Apple M3", 12.0)]


def reading(cpu: float, power=None, heat=None, on_battery=None) -> rm.Sample:
    return rm.Sample(
        cpu_percent=cpu,
        cpu_ghz=None,
        memory_used_bytes=4,
        memory_total_bytes=16,
        power=power,
        heat=heat,
        on_battery=on_battery,
    )


def test_payload_has_no_power_or_temperature_where_the_pc_has_none():
    out = rm.to_payload([reading(1.0)], 1.0)
    assert (
        out["power"] is None
        and out["temperature"] is None
        and out["on_battery"] is None
    )
    resources_router.ResourceUsage(**out)


def test_payload_carries_power_and_temperature_with_gaps_as_null():
    heat = rm.HeatReading(64.06, None, True, 62.0, "board")
    out = rm.to_payload(
        [
            reading(1.0, power=rm.PowerReading(33.54, "chip"), heat=heat),
            reading(2.0, power=None, heat=None),
            reading(
                3.0, power=rm.PowerReading(92.01, "chip"), heat=heat, on_battery=False
            ),
        ],
        1.0,
    )
    assert out["power"] == {
        "watts": 92.0,
        "source": "chip",
        "history": [33.5, None, 92.0],
    }
    assert out["temperature"] == {
        "celsius": 64.1,
        "level": None,
        "throttled": True,
        "speed_percent": 62,
        "source": "board",
        "history": [64.1, None, 64.1],
    }
    assert out["on_battery"] is False
    parsed = resources_router.ResourceUsage(**out)
    assert parsed.temperature.speed_percent == 62


def test_payload_gives_macos_heat_as_a_level_with_its_index_as_history():
    levels = [
        rm.HeatReading(None, lvl, lvl in ("serious", "critical"), None, "system")
        for lvl in ("normal", "serious")
    ]
    out = rm.to_payload(
        [reading(1.0, heat=levels[0]), reading(2.0, heat=levels[1])], 1.0
    )
    assert out["temperature"]["celsius"] is None
    assert out["temperature"]["level"] == "serious"
    assert out["temperature"]["history"] == [0.0, 2.0]
    resources_router.ResourceUsage(**out)


def test_payload_power_history_drops_readings_from_another_source():
    out = rm.to_payload(
        [
            reading(1.0, power=rm.PowerReading(60.0, "graphics")),
            reading(2.0, power=rm.PowerReading(14.0, "battery")),
        ],
        1.0,
    )
    assert out["power"]["history"] == [None, 14.0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows performance counters")
def test_this_pcs_windows_sensors_read_without_admin():
    probe = rm.WindowsProbe()
    try:
        time.sleep(1.1)
        s = probe.sample()
    finally:
        probe.close()
    # A PC may lack either sensor; whatever it reports must be a real number.
    if s.power is not None:
        assert s.power.source == "chip" and 0 < s.power.watts < 1000
    if s.heat is not None:
        assert 0 < s.heat.celsius < 150 and s.heat.source == "board"
