# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The chat's resource strip: how loads are added up, the sampler, the route."""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui import resource_details as rd
from gaia.ui import resource_monitor as rm
from gaia.ui.routers import resources as resources_router

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine

UI = {"X-Gaia-UI": "1"}
GPU = "0x00000000_0x0000d938"
NPU = "0x00000000_0x0000f994"


@pytest.fixture(autouse=True)
def no_real_npu(monkeypatch):
    """Keep a PosixProbe off this machine's own NPU unless a test hands it one."""
    monkeypatch.setattr(rm, "linux_npus", lambda root=Path("/"): [])


def engine(pid: int, luid: str, eng: int, kind: str = "3d") -> str:
    return f"pid_{pid}_luid_{luid}_phys_0_eng_{eng}_engtype_{kind}"


# ── Adding up the counters ───────────────────────────────────────────────────


def test_adapter_load_is_its_busiest_engine_summed_over_processes():
    loads = rm.busiest_engine(
        [
            (engine(1, GPU, 0), 10.0),
            (engine(2, GPU, 0), 15.0),  # same 3D engine, another process
            (engine(3, GPU, 7, "video codec engine"), 20.0),
            (engine(4, NPU, 0, "compute"), 3.0),
        ]
    )
    assert loads == {GPU: 25.0, NPU: 3.0}


def test_adapter_load_caps_at_100_and_skips_unknown_instances():
    loads = rm.busiest_engine(
        [(engine(1, GPU, 0), 70.0), (engine(2, GPU, 0), 60.0), ("_Total", 99.0)]
    )
    assert loads == {GPU: 100.0}


def test_luid_match_is_case_insensitive():
    upper = GPU.replace("d938", "D938")
    assert rm.busiest_engine([(engine(1, upper, 0), 5.0)]) == {GPU: 5.0}


def test_adapter_memory_adds_dedicated_and_shared():
    used = rm.adapter_memory(
        [(f"luid_{GPU}_phys_0", 2048.0), ("garbage", 1.0)],
        [(f"luid_{GPU}_phys_0", 1024.0), (f"luid_{NPU}_phys_0", 512.0)],
    )
    assert used == {GPU: 3072, NPU: 512}


# ── Payload ──────────────────────────────────────────────────────────────────


def sample(cpu: float, gpu: float = 0.0, used: int = 4, total: int = 16) -> rm.Sample:
    return rm.Sample(
        cpu_percent=cpu,
        cpu_ghz=4.512,
        memory_used_bytes=used,
        memory_total_bytes=total,
        devices=[rm.DeviceSample(GPU, "Radeon", "gpu", gpu, memory_used_bytes=2**30)],
    )


def test_payload_before_first_sample_is_not_ready():
    assert rm.to_payload([], 1.0) == {"interval_ms": 1000, "ready": False}


def test_payload_carries_latest_reading_and_history_oldest_first():
    out = rm.to_payload([sample(10.04, 5), sample(20.06, 6, used=8)], 1.0)
    assert out["ready"] is True
    assert out["cpu"] == {
        "percent": 20.1,
        "ghz": 4.51,
        "history": [10.0, 20.1],
        "cores": [],
        "core_groups": [],
    }
    assert out["memory"] == {
        "used_bytes": 8,
        "total_bytes": 16,
        "percent": 50.0,
        "history": [25.0, 50.0],
        "swap_used_bytes": None,
        "swap_total_bytes": None,
        "pressure": None,
    }
    assert (out["thermal"], out["gaia"], out["detail_errors"]) == (None, None, {})
    assert out["devices"] == [
        {
            "id": GPU,
            "name": "Radeon",
            "kind": "gpu",
            "percent": 6.0,
            "memory_used_bytes": 2**30,
            "memory_shared": False,
            "history": [5.0, 6.0],
        }
    ]


def test_payload_validates_against_the_response_model():
    out = rm.to_payload([sample(1.0)], 1.0)
    assert resources_router.ResourceUsage(**out).cpu.percent == 1.0
    assert resources_router.ResourceUsage(**rm.to_payload([], 1.0)).devices == []


# ── Sampler ──────────────────────────────────────────────────────────────────


class FakeProbe:
    def __init__(self, fail_after: int | None = None):
        self.calls = 0
        self.closed = threading.Event()
        self.fail_after = fail_after

    def sample(self) -> rm.Sample:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise OSError("counter vanished")
        return sample(float(self.calls))

    def close(self) -> None:
        self.closed.set()


def test_sampler_starts_on_first_read_and_fills_history():
    probe = FakeProbe()
    sampler = rm.ResourceSampler(lambda: probe, interval_s=0.01)
    try:
        first = sampler.snapshot()
        assert first["ready"] is True
        time.sleep(0.1)
        later = sampler.snapshot()
        assert len(later["cpu"]["history"]) > 1
        assert later["cpu"]["history"] == sorted(later["cpu"]["history"])
    finally:
        sampler.stop()
    assert probe.closed.wait(1)


def test_sampler_history_is_capped():
    probe = FakeProbe()
    sampler = rm.ResourceSampler(lambda: probe, interval_s=0.001)
    try:
        sampler.snapshot()
        deadline = time.monotonic() + 5
        while probe.calls < rm.HISTORY_LEN + 10 and time.monotonic() < deadline:
            sampler.snapshot(wait_s=0)
            time.sleep(0.01)
        assert len(sampler.snapshot()["cpu"]["history"]) == rm.HISTORY_LEN
    finally:
        sampler.stop()


def test_sampler_stops_once_nobody_reads():
    now = [0.0]
    probe = FakeProbe()
    sampler = rm.ResourceSampler(
        lambda: probe, interval_s=0.01, idle_stop_s=5, clock=lambda: now[0]
    )
    sampler.snapshot()
    now[0] = 100.0  # nobody has asked for 100 s
    assert probe.closed.wait(2), "sampler kept running with nobody watching"
    calls = probe.calls
    time.sleep(0.05)
    assert probe.calls == calls


def test_sampler_restarts_after_stopping_idle():
    now = [0.0]
    probes: list[FakeProbe] = []

    def factory():
        probes.append(FakeProbe())
        return probes[-1]

    sampler = rm.ResourceSampler(
        factory, interval_s=0.01, idle_stop_s=5, clock=lambda: now[0]
    )
    sampler.snapshot()
    now[0] = 100.0
    assert probes[0].closed.wait(2)
    assert sampler.snapshot()["ready"] is True
    sampler.stop()
    assert len(probes) == 2


def test_sampler_reports_a_probe_that_cannot_open():
    def broken():
        raise rm.ResourceProbeError("PdhOpenQuery failed (0xc0000bb8)")

    sampler = rm.ResourceSampler(broken, interval_s=0.01)
    with pytest.raises(rm.ResourceProbeError, match="PdhOpenQuery failed"):
        sampler.snapshot()


def test_sampler_reports_a_failed_sample_instead_of_serving_stale_numbers():
    probe = FakeProbe(fail_after=1)
    sampler = rm.ResourceSampler(lambda: probe, interval_s=0.01)
    sampler.snapshot()
    assert probe.closed.wait(2)
    # The next read tries again and reports the failure, not the old sample.
    with pytest.raises(rm.ResourceProbeError, match="counter vanished"):
        sampler.snapshot()


def test_sampler_recovers_when_the_counters_come_back():
    probes = [FakeProbe(fail_after=0), FakeProbe()]
    sampler = rm.ResourceSampler(lambda: probes.pop(0), interval_s=0.01)
    with pytest.raises(rm.ResourceProbeError):
        sampler.snapshot()
    try:
        assert sampler.snapshot()["ready"] is True
    finally:
        sampler.stop()


def test_a_repeating_failure_logs_its_traceback_once(caplog):
    def broken():
        raise rm.ResourceProbeError("PdhAddEnglishCounter failed (0xc0000bb8)")

    sampler = rm.ResourceSampler(broken, interval_s=0.01)
    for _ in range(3):
        with pytest.raises(rm.ResourceProbeError):
            sampler.snapshot()
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1
    assert sum("again" in r.getMessage() for r in caplog.records) == 2


class MissingProbe(FakeProbe):
    """Returns no data on the calls named in *missing*."""

    def __init__(self, missing):
        super().__init__()
        self.missing = missing

    def sample(self) -> rm.Sample:
        self.calls += 1
        if self.missing(self.calls):
            raise rm.SampleMissed("CPU utility counter returned no data")
        return sample(float(self.calls))


def _wait_for_calls(probe, sampler, calls):
    deadline = time.monotonic() + 5
    while probe.calls < calls and time.monotonic() < deadline:
        sampler.snapshot(wait_s=0)
        time.sleep(0.01)


def test_a_sample_with_no_data_is_skipped_and_logged_once_quietly(caplog):
    caplog.set_level("DEBUG", logger=rm.logger.name)
    probe = MissingProbe(lambda call: call in (3, 6))
    sampler = rm.ResourceSampler(lambda: probe, interval_s=0.01)
    try:
        sampler.snapshot()
        _wait_for_calls(probe, sampler, 8)
        history = sampler.snapshot()["cpu"]["history"]
    finally:
        sampler.stop()
    # One probe throughout: the history was never thrown away and restarted.
    assert 3.0 not in history and 6.0 not in history
    assert {1.0, 2.0, 4.0, 5.0, 7.0} <= set(history)
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING")]
    assert not [r for r in caplog.records if r.exc_info]
    assert sum("no data" in r.getMessage() for r in caplog.records) == 1


def test_a_counter_that_keeps_returning_no_data_is_reported(caplog):
    probe = MissingProbe(lambda call: call > 1)
    sampler = rm.ResourceSampler(lambda: probe, interval_s=0.001)
    sampler.snapshot()
    assert probe.closed.wait(5)
    assert probe.calls == 1 + rm.MAX_MISSED_SAMPLES
    # The next read tries again and reports it, as any other failed sample.
    with pytest.raises(rm.ResourceProbeError, match="returned no data"):
        sampler.snapshot()
    assert [r for r in caplog.records if r.levelname == "ERROR"]


def test_windows_cpu_counter_with_no_data_is_a_missed_sample():
    class _NoData:
        def collect(self):
            pass

        def value(self, _name):
            return None

    probe = rm.WindowsProbe.__new__(rm.WindowsProbe)
    probe._query = _NoData()

    with pytest.raises(rm.SampleMissed, match="CPU utility counter"):
        probe.sample()


# ── Linux sysfs ──────────────────────────────────────────────────────────────


def test_posix_probe_without_a_clock_reading_leaves_the_speed_blank(
    tmp_path, monkeypatch
):
    monkeypatch.delattr(psutil, "cpu_freq", raising=False)  # as on Apple silicon
    s = rm.PosixProbe(drm_root=tmp_path).sample()
    assert s.cpu_ghz is None
    assert 0 <= s.cpu_percent <= 100


def test_posix_probe_shows_cpu_and_memory_when_the_clock_read_breaks(
    tmp_path, monkeypatch, caplog
):
    def broken_cpu_freq():  # psutil 7.2 on Apple silicon
        raise SystemError("<built-in function cpu_freq> returned a result")

    monkeypatch.setattr(psutil, "cpu_freq", broken_cpu_freq, raising=False)
    probe = rm.PosixProbe(drm_root=tmp_path)
    with caplog.at_level(logging.DEBUG, logger=rm.logger.name):
        samples = [probe.sample() for _ in range(3)]
    assert all(s.cpu_ghz is None for s in samples)
    assert all(0 <= s.cpu_percent <= 100 for s in samples)
    assert samples[-1].memory_total_bytes > 0
    assert sum("clock speed" in r.getMessage() for r in caplog.records) == 1


def test_posix_probe_reads_amd_gpus_from_sysfs(tmp_path):
    dev = tmp_path / "card1" / "device"
    dev.mkdir(parents=True)
    (dev / "gpu_busy_percent").write_text("42\n")
    (dev / "mem_info_vram_used").write_text(str(2 * 2**30))
    (dev / "mem_info_gtt_used").write_text(str(2**30))
    (dev / "product_name").write_text("AMD Radeon 8060S\n")
    (tmp_path / "card1-DP-1").mkdir()  # a connector, not a GPU
    (tmp_path / "card0" / "device").mkdir(parents=True)  # no busy file: not AMD

    probe = rm.PosixProbe(drm_root=tmp_path)
    s = probe.sample()
    assert [(d.name, d.kind, d.percent, d.memory_used_bytes) for d in s.devices] == [
        ("AMD Radeon 8060S", "gpu", 42.0, 3 * 2**30)
    ]
    assert 0 <= s.cpu_percent <= 100
    assert s.memory_total_bytes == psutil.virtual_memory().total


def test_posix_probe_leaves_a_sleeping_gpu_asleep(tmp_path):
    dev = tmp_path / "card1" / "device"
    (dev / "power").mkdir(parents=True)
    (dev / "gpu_busy_percent").write_text("7")
    (dev / "power" / "runtime_status").write_text("suspended\n")
    probe = rm.PosixProbe(drm_root=tmp_path)
    # A read would fail, as on newer kernels.
    (dev / "gpu_busy_percent").unlink()
    (dev / "gpu_busy_percent").mkdir()
    [gpu] = probe.sample().devices
    assert (gpu.percent, gpu.memory_used_bytes) == (0.0, None)
    (dev / "power" / "runtime_status").write_text("active\n")
    for _ in range(rm.OptionalPart.MAX_FAILURES - 1):
        assert probe.sample().devices_error is None
    assert "gpu_busy_percent" in probe.sample().devices_error


def test_a_gpu_that_stops_reporting_says_why_and_cpu_still_shows(tmp_path, caplog):
    dev = tmp_path / "card0" / "device"
    dev.mkdir(parents=True)
    (dev / "gpu_busy_percent").write_text("1")
    probe = rm.PosixProbe(drm_root=tmp_path)
    (dev / "gpu_busy_percent").unlink()
    (dev / "gpu_busy_percent").mkdir()  # still listed, but unreadable
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert s.devices == []
    assert "gpu_busy_percent" in s.devices_error
    assert 0 <= s.cpu_percent <= 100
    # Once it gives up it stays off and logs that once, not every second.
    probe.sample()
    assert len([r for r in caplog.records if "unavailable" in r.getMessage()]) == 1
    payload = rm.to_payload([s], 1.0)
    assert payload["devices"] == [] and "gpu_busy_percent" in payload["devices_error"]


def test_an_optional_part_that_cannot_start_reports_why():
    def no_counters():
        raise rm.ResourceProbeError("PdhAddEnglishCounter failed (0xc0000bb8)")

    part = rm.OptionalPart("GPU and NPU", no_counters)
    for _ in range(rm.OptionalPart.MAX_FAILURES - 1):
        assert part.error is None
        assert part.read(lambda state: [1]) == []
    assert part.error == "PdhAddEnglishCounter failed (0xc0000bb8)"


def test_an_optional_part_closes_what_it_opened_when_a_read_breaks():
    closed = []
    part = rm.OptionalPart("network", lambda: "state", close=closed.append)

    def broken(state):
        raise OSError("adapter vanished")

    assert part.read(broken) == []
    assert closed == ["state"] and part.error is None
    part.close()
    assert closed == ["state"]  # closed once


def flaky_reads(*values):
    queue = list(values)

    def read(state):
        value = queue.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    return read, queue


def test_an_optional_part_reopens_after_one_failed_read(caplog):
    opened = []
    read, _ = flaky_reads(
        rm.ResourceProbeError("PdhCollectQueryData (0xc0000bba)"), [7]
    )

    def start():
        opened.append(len(opened))
        return opened[-1]

    part = rm.OptionalPart("GPU and NPU", start)
    assert part.read(read) == []
    assert part.error is None  # one bad tick doesn't show "Unavailable"
    assert part.read(read) == [7]
    assert opened == [0, 1]  # reopened on the next poll
    [retry] = [r for r in caplog.records if "retrying" in r.getMessage()]
    assert "0xc0000bba" in retry.getMessage()


def test_an_optional_part_gives_up_only_after_failures_in_a_row(caplog):
    n = rm.OptionalPart.MAX_FAILURES
    glitch = OSError("glitch")
    # One success between failures resets the count.
    read, left = flaky_reads(*[glitch] * (n - 1), [7], *[glitch] * n, ["unread"])
    starts = []
    part = rm.OptionalPart("GPU and NPU", lambda: starts.append(1) or "state")

    for _ in range(n - 1):
        assert part.read(read) == []
    assert part.read(read) == [7] and part.error is None
    for _ in range(n):
        assert part.read(read) == []
    assert part.error == "glitch"

    opened = len(starts)
    assert part.read(read) == [] and len(starts) == opened  # stays off
    assert left == [["unread"]]
    retries = [r for r in caplog.records if "retrying" in r.getMessage()]
    assert len(retries) == 2 * (n - 1)  # every failure is logged
    [gave_up] = [r for r in caplog.records if "giving up" in r.getMessage()]
    assert gave_up.levelname == "ERROR"


# ── Linux NPUs (amdxdna) ─────────────────────────────────────────────────────


def sensor(kind: int, value: int, label: str = "") -> bytes:
    return rm._SENSOR.pack(label.encode(), value, 0, 0, 0, b"", b"", 0, kind)


class FakeFcntl:
    """Answers DRM_IOCTL_AMDXDNA_GET_INFO the way the kernel does."""

    def __init__(self, sensors=(), error=None):
        self.sensors = b"".join(sensors)
        self.error = error
        self.calls = []

    def ioctl(self, fd, request, arg, mutate):
        param, size, address = rm._GET_INFO.unpack(arg)
        self.calls.append((fd, request, param, size, mutate))
        if self.error is not None:
            raise OSError(self.error, "fake")
        data = self.sensors[:size]
        ctypes.memmove(address, data, len(data))
        arg[:] = rm._GET_INFO.pack(param, len(data), address)
        return 0


def fake_fcntl(monkeypatch, **kwargs) -> FakeFcntl:
    fake = FakeFcntl(**kwargs)
    monkeypatch.setitem(sys.modules, "fcntl", fake)
    return fake


def test_npu_load_is_its_busiest_column(monkeypatch):
    fake = fake_fcntl(
        monkeypatch,
        sensors=[
            sensor(0, 1500, "Total Power"),  # mW, not a load
            sensor(1, 20, "Column 0 Utilization"),
            sensor(1, 65, "Column 1 Utilization"),
            sensor(1, 0, "Column 2 Utilization"),
        ],
    )
    assert rm.amdxdna_busy_percent(7) == 65.0
    [(fd, request, param, size, mutate)] = fake.calls
    # DRM_IOWR('d', 0x40 + DRM_AMDXDNA_GET_INFO, struct amdxdna_drm_get_info)
    assert (fd, request, param, mutate) == (7, 0xC0106447, 4, True)
    assert size == 9 * 168  # power plus 8 columns, each struct amdxdna_drm_query_sensor
    assert rm._SENSOR.size == 168


def test_npu_load_caps_at_100(monkeypatch):
    fake_fcntl(monkeypatch, sensors=[sensor(0, 1), sensor(1, 250)])
    assert rm.amdxdna_busy_percent(3) == 100.0


@pytest.mark.parametrize(
    "err", [errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY, errno.ENODEV]
)
def test_a_kernel_without_npu_usage_says_which_kernel_has_it(monkeypatch, err):
    # ENODEV is what amd_pmf_get_npu_data returns when amd_pmf isn't running.
    fake_fcntl(monkeypatch, error=err)
    with pytest.raises(rm.ResourceProbeError, match="Linux 7.1.*AMD PMF"):
        rm.amdxdna_busy_percent(3)


def test_a_driver_that_reports_only_power_says_it_has_no_usage(monkeypatch):
    fake_fcntl(monkeypatch, sensors=[sensor(0, 900, "Total Power")])
    with pytest.raises(rm.ResourceProbeError, match="Linux 7.1"):
        rm.amdxdna_busy_percent(3)


def test_another_driver_failure_names_the_cause(monkeypatch):
    fake_fcntl(monkeypatch, error=errno.EIO)
    with pytest.raises(rm.ResourceProbeError, match="couldn't report usage"):
        rm.amdxdna_busy_percent(3)


def test_npus_are_found_with_their_dev_nodes(monkeypatch, tmp_path):
    monkeypatch.undo()  # the real linux_npus, over a fake driver list
    from gaia.llm import npu_linux

    dev = tmp_path / "sys/class/accel/accel0/device"
    monkeypatch.setattr(npu_linux, "bound_devices", lambda root: [("accel0", dev)])
    assert rm.linux_npus(tmp_path) == [
        ("accel0", dev, tmp_path / "dev" / "accel" / "accel0")
    ]


class FakeNpu:
    """One NPU's sysfs power state, a clock, and the driver's answers."""

    def __init__(self, tmp_path, readings, status="active", autosuspend_ms="5000"):
        self.dev = tmp_path / "accel0"
        (self.dev / "power").mkdir(parents=True)
        if autosuspend_ms is not None:
            (self.dev / "power" / "autosuspend_delay_ms").write_text(autosuspend_ms)
        self.status(status)
        self.readings = list(readings)
        self.queried = []
        self.closed = []
        self.now = 100.0

    def status(self, value):
        (self.dev / "power" / "runtime_status").write_text(value + "\n")

    def busy(self, fd):
        self.queried.append(self.now)
        value = self.readings.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def reader(self):
        return rm.AmdxdnaNpus(
            [("accel0", self.dev, self.dev.parent / "dev/accel/accel0")],
            open_node=lambda node: 11,
            busy=self.busy,
            close_fd=self.closed.append,
            clock=lambda: self.now,
        )


def percents(reader):
    return [d.percent for d in reader.sample()]


def test_posix_probe_reads_the_npu_next_to_the_gpus(tmp_path):
    npu = FakeNpu(tmp_path, [12.0, 37.0])
    probe = rm.PosixProbe(drm_root=tmp_path / "drm", npus=npu.reader)
    s = probe.sample()
    assert [(d.key, d.name, d.kind, d.percent) for d in s.devices] == [
        ("npu_accel0", "AMD NPU (accel0)", "npu", 37.0)
    ]
    assert s.npus_error is None
    assert rm.to_payload([s], 1.0)["devices"][0]["kind"] == "npu"


def test_a_busy_npu_is_read_every_sample(tmp_path):
    npu = FakeNpu(tmp_path, [40.0, 55.0, 60.0])
    reader = npu.reader()
    for _ in range(2):
        npu.now += 1
        reader.sample()
    assert npu.queried == [100.0, 101.0, 102.0]


def test_an_idle_npu_is_left_to_fall_asleep(tmp_path):
    # Each query restarts the 5 s autosuspend timer; asking every second
    # would keep an idle NPU awake for as long as the strip is open.
    npu = FakeNpu(tmp_path, [0.0])
    reader = npu.reader()
    for _ in range(5):
        npu.now += 1
        assert percents(reader) == [0.0]
    npu.status("suspended")  # the timer ran out
    for _ in range(10):
        npu.now += 1
        assert percents(reader) == [0.0]
    assert npu.queried == [100.0]  # only the first look


def test_an_idle_npu_is_not_asked_before_its_timer_has_surely_fired(tmp_path):
    # The kernel may fire a 5 s timer up to 1.25 s late; asking at 6 s could
    # catch it still awake and restart the timer every time.
    npu = FakeNpu(tmp_path, [0.0])
    reader = npu.reader()
    for _ in range(8):
        npu.now += 1
        assert percents(reader) == [0.0]
    assert npu.queried == [100.0]


def test_an_idle_npu_something_else_keeps_awake_is_still_checked(tmp_path):
    # Still awake well after its timer: FastFlowLM holds it, so asking is free.
    npu = FakeNpu(tmp_path, [0.0, 0.0, 70.0, 80.0])
    reader = npu.reader()
    npu.now += 9.0  # 5 s x 1.5 + 1 s
    assert percents(reader) == [0.0]
    npu.now += 9.0
    assert percents(reader) == [70.0]
    npu.now += 1.0
    assert percents(reader) == [80.0]  # busy again: every sample
    assert npu.queried == [100.0, 109.0, 118.0, 119.0]


def test_a_suspending_npu_counts_as_asleep(tmp_path):
    npu = FakeNpu(tmp_path, [0.0])
    reader = npu.reader()
    npu.status("suspending")
    npu.now += 20
    assert percents(reader) == [0.0]
    assert npu.queried == [100.0]


def test_a_sleeping_npu_is_asked_once_then_left_asleep(tmp_path):
    # One look at start, so an unsupported driver says so rather than show 0%.
    npu = FakeNpu(tmp_path, [0.0], status="suspended")
    reader = npu.reader()
    for _ in range(3):
        npu.now += 10
        assert percents(reader) == [0.0]
    assert npu.queried == [100.0]


def test_a_sleeping_npu_on_a_driver_without_usage_says_so_at_once(tmp_path):
    npu = FakeNpu(tmp_path, [rm.ResourceProbeError(rm._NO_USAGE)], status="suspended")
    with pytest.raises(rm.ResourceProbeError, match="Linux 7.1"):
        npu.reader()


def test_an_npu_woken_by_something_else_is_read_once_the_wait_is_over(tmp_path):
    npu = FakeNpu(tmp_path, [0.0, 90.0], status="suspended")
    reader = npu.reader()
    npu.status("active")
    npu.now += 1
    assert percents(reader) == [0.0]  # maybe our own look keeping it up
    npu.now += 8
    assert percents(reader) == [90.0]


def test_a_missing_autosuspend_delay_uses_the_drivers_own(tmp_path):
    npu = FakeNpu(tmp_path, [0.0, 0.0], autosuspend_ms=None)
    reader = npu.reader()
    npu.now += 8
    reader.sample()
    assert len(npu.queried) == 1
    npu.now += 1
    reader.sample()
    assert len(npu.queried) == 2


def test_an_npu_that_never_autosuspends_is_asked_a_second_after_a_query(tmp_path):
    npu = FakeNpu(tmp_path, [0.0, 0.0], autosuspend_ms="-1")
    reader = npu.reader()
    npu.now += 0.5
    assert percents(reader) == [0.0] and len(npu.queried) == 1
    npu.now += 1.0
    reader.sample()
    assert len(npu.queried) == 2


def test_an_npu_that_cannot_report_usage_says_why_and_the_gpu_still_shows(tmp_path):
    drm = tmp_path / "drm"
    gpu = drm / "card1" / "device"
    gpu.mkdir(parents=True)
    (gpu / "gpu_busy_percent").write_text("42")
    npu = FakeNpu(tmp_path, [rm.ResourceProbeError(rm._NO_USAGE)] * 10)

    probe = rm.PosixProbe(drm_root=drm, npus=npu.reader)
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert [d.kind for d in s.devices] == ["gpu"]
    assert s.devices_error is None
    assert "Linux 7.1" in s.npus_error
    # Each attempt closes the device it opened again.
    assert npu.closed == [11] * rm.OptionalPart.MAX_FAILURES
    payload = rm.to_payload([s], 1.0)
    assert "Linux 7.1" in payload["npus_error"]
    resources_router.ResourceUsage(**payload)


def test_an_npu_that_breaks_later_closes_and_says_why(tmp_path):
    boom = rm.ResourceProbeError("boom")
    npu = FakeNpu(tmp_path, [3.0, 5.0, boom, 9.0, 4.0, *[boom] * 10])
    probe = rm.PosixProbe(drm_root=tmp_path / "drm", npus=npu.reader)
    assert probe.sample().devices[0].percent == 5.0
    s = probe.sample()
    assert s.devices == [] and s.npus_error is None
    assert npu.closed == [11]
    # Reopened on the next poll: the open reads 9.0, the sample 4.0.
    assert probe.sample().devices[0].percent == 4.0
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert s.devices == [] and s.npus_error == "boom"
    assert npu.closed == [11] * (1 + rm.OptionalPart.MAX_FAILURES)


def test_a_gpu_that_fails_does_not_hand_its_history_to_the_npu():
    gpu = rm.DeviceSample("gpu0", "Radeon", "gpu", 90.0)
    npu = rm.DeviceSample("npu_accel0", "AMD NPU (accel0)", "npu", 10.0)
    before = rm.Sample(1.0, None, 1, 2, devices=[gpu, npu])
    after = rm.Sample(1.0, None, 1, 2, devices=[npu], devices_error="gone")
    [out] = rm.to_payload([before, after], 1.0)["devices"]
    assert out["id"] == "npu_accel0" and out["history"] == [10.0, 10.0]


def test_an_npu_that_cannot_be_opened_says_so(tmp_path):
    with pytest.raises(rm.ResourceProbeError, match="Can't open"):
        rm._open_npu(tmp_path / "dev/accel/accel9")


def test_an_npu_this_account_may_not_open_says_how_to_fix_it(tmp_path, monkeypatch):
    def refuse(path, flags):
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(rm.os, "open", refuse)
    from gaia.llm import npu_linux

    monkeypatch.setattr(npu_linux, "_group_name", lambda gid: "render")
    node = tmp_path / "accel0"
    node.write_text("")
    with pytest.raises(rm.ResourceProbeError) as e:
        rm._open_npu(node)
    assert "can't open the NPU" in str(e.value)
    assert "render group" in str(e.value)


def test_closing_the_probe_closes_the_npu(tmp_path):
    npu = FakeNpu(tmp_path, [0.0])
    probe = rm.PosixProbe(drm_root=tmp_path / "drm", npus=npu.reader)
    probe.close()
    assert npu.closed == [11]


def test_closing_keeps_going_when_one_npu_will_not_close(tmp_path, caplog):
    closed = []

    def close_fd(fd):
        if fd == 1:
            raise OSError(errno.EBADF, "Bad file descriptor")
        closed.append(fd)

    fds = iter([1, 2])
    dev = tmp_path / "accel0"
    (dev / "power").mkdir(parents=True)
    (dev / "power" / "runtime_status").write_text("suspended\n")
    reader = rm.AmdxdnaNpus(
        [("accel0", dev, dev), ("accel1", dev, dev)],
        open_node=lambda node: next(fds),
        busy=lambda fd: 0.0,
        close_fd=close_fd,
    )
    reader.close()
    assert closed == [2]
    assert "closing NPU accel0 failed" in caplog.text


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="needs a Linux NPU driver"
)
def test_this_pcs_npu_answers_the_query(monkeypatch):
    """The real driver contract, on a PC with an amdxdna NPU this account can open."""
    monkeypatch.undo()  # this machine's own NPU
    found = [f for f in rm.linux_npus() if os.access(f[2], os.R_OK | os.W_OK)]
    if not found:
        pytest.skip("no amdxdna NPU this account can open")
    fd = rm._open_npu(found[0][2])
    try:
        percent = rm.amdxdna_busy_percent(fd)
    except rm.ResourceProbeError as e:
        if "Linux 7.1" in str(e):
            pytest.skip(f"this kernel has no NPU usage sensor: {e}")
        raise
    finally:
        os.close(fd)
    assert 0.0 <= percent <= 100.0


# ── Route ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(resources_router.router)
    return TestClient(app)


def test_route_needs_the_ui_header(client):
    # conftest gives every TestClient the header; blank it to send none.
    res = client.get("/api/system/resources", headers={"X-Gaia-UI": ""})
    assert res.status_code == 403


def test_route_returns_the_snapshot(client, monkeypatch):
    class Stub:
        def snapshot(self):
            return rm.to_payload([sample(12.0, 3.0)], 1.0)

    monkeypatch.setattr(rm, "get_sampler", lambda: Stub())
    body = client.get("/api/system/resources", headers=UI).json()
    assert body["cpu"]["percent"] == 12.0
    assert body["devices"][0]["kind"] == "gpu"


def test_route_turns_a_probe_failure_into_503(client, monkeypatch):
    class Stub:
        def snapshot(self):
            raise rm.ResourceProbeError("Could not read this PC's resource usage: boom")

    monkeypatch.setattr(rm, "get_sampler", lambda: Stub())
    res = client.get("/api/system/resources", headers=UI)
    assert res.status_code == 503
    assert "boom" in res.json()["detail"]


# ── The real counters on this PC ─────────────────────────────────────────────


class _FakePdh:
    def __init__(self, status: int):
        self.status = status

    def PdhGetFormattedCounterArrayW(self, *args):
        return self.status


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PDH")
@pytest.mark.parametrize("status", [0, 0x800007D1, 0x800007D5])
def test_counter_array_is_empty_while_no_engine_is_in_use(status):
    query = rm._PdhQuery({"engine": r"\GPU Engine(*)\Utilization Percentage"})
    real, query._pdh = query._pdh, _FakePdh(status)
    try:
        assert query.array("engine") == []
    finally:
        query._pdh = real
        query.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PDH")
def test_counter_array_raises_on_a_real_failure():
    query = rm._PdhQuery({"engine": r"\GPU Engine(*)\Utilization Percentage"})
    real, query._pdh = query._pdh, _FakePdh(0xC0000BC6)
    try:
        with pytest.raises(rm.ResourceProbeError, match="0xc0000bc6"):
            query.array("engine")
    finally:
        query._pdh = real
        query.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows performance counters")
def test_windows_probe_reads_real_counters():
    adapters = rm.windows_adapters()
    assert all(a.kind in ("gpu", "npu") and a.name for a in adapters)
    assert "Microsoft Basic Render Driver" not in [a.name for a in adapters]
    probe = rm.WindowsProbe()
    try:
        time.sleep(1)
        s = probe.sample()
    finally:
        probe.close()
    assert 0 <= s.cpu_percent <= 100
    assert s.cpu_ghz is None or 0.2 < s.cpu_ghz < 7
    vm = psutil.virtual_memory()
    assert s.memory_total_bytes == vm.total
    assert abs(s.memory_used_bytes - (vm.total - vm.available)) < 2 * 2**30
    assert [d.key for d in s.devices] == [a.key for a in adapters]
    assert all(0 <= d.percent <= 100 for d in s.devices)
    assert s.networks == [] or all(n.kind and n.name for n in s.networks)
    assert s.devices_error is None and s.networks_error is None


# ── Network ──────────────────────────────────────────────────────────────────


class _Counters:
    def __init__(self, *reads):
        self._reads = list(reads)

    def __call__(self):
        return self._reads.pop(0)


def _nic(sent: int, recv: int, name: str = "Ethernet 3"):
    return {"net_a": (name, "Realtek 2.5GbE", "ethernet", sent, recv)}


def test_network_rate_is_bits_per_second_between_reads():
    clock = iter([0.0, 2.0])
    rates = rm.NetworkRates(
        _Counters(_nic(1000, 5000), _nic(1250, 6000)), clock=lambda: next(clock)
    )
    [net] = rates.sample()
    assert (net.name, net.kind, net.send_bps, net.recv_bps) == (
        "Ethernet 3",
        "ethernet",
        1000.0,  # 250 bytes in 2 s
        4000.0,
    )


def test_a_newly_connected_adapter_starts_at_zero():
    clock = iter([0.0, 1.0])
    rates = rm.NetworkRates(
        _Counters({}, _nic(10**9, 10**9)), clock=lambda: next(clock)
    )
    [net] = rates.sample()
    assert (net.send_bps, net.recv_bps) == (0.0, 0.0)


def test_a_counter_reset_does_not_go_negative():
    clock = iter([0.0, 1.0])
    rates = rm.NetworkRates(
        _Counters(_nic(5000, 5000), _nic(100, 100)), clock=lambda: next(clock)
    )
    [net] = rates.sample()
    assert (net.send_bps, net.recv_bps) == (0.0, 0.0)


def test_payload_carries_network_history_by_adapter():
    def at(send: float, recv: float, present: bool = True) -> rm.Sample:
        s = sample(1.0)
        if present:
            s.networks = [
                rm.NetworkSample("net_a", "Wi-Fi", "Intel", "wifi", send, recv)
            ]
        return s

    out = rm.to_payload([at(0, 0, present=False), at(10.4, 20.6), at(30, 40)], 1.0)
    assert out["networks"] == [
        {
            "id": "net_a",
            "name": "Wi-Fi",
            "description": "Intel",
            "kind": "wifi",
            "send_bps": 30,
            "recv_bps": 40,
            "send_history": [0, 10, 30],
            "recv_history": [0, 21, 40],
        }
    ]
    assert resources_router.ResourceUsage(**out).networks[0].kind == "wifi"


def test_posix_networks_keeps_hardware_interfaces_that_are_up(tmp_path, monkeypatch):
    for name in ("eth0", "wlan0", "eth1"):
        (tmp_path / name / "device").mkdir(parents=True)
    (tmp_path / "wlan0" / "wireless").mkdir()
    (tmp_path / "docker0").mkdir()  # virtual: no device link
    stat = lambda up: SimpleNamespace(isup=up)  # noqa: E731
    io = lambda s, r: SimpleNamespace(bytes_sent=s, bytes_recv=r)  # noqa: E731
    monkeypatch.setattr(
        psutil,
        "net_if_stats",
        lambda: {
            "eth0": stat(True),
            "wlan0": stat(True),
            "eth1": stat(False),
            "docker0": stat(True),
            "lo": stat(True),
        },
    )
    monkeypatch.setattr(
        psutil,
        "net_io_counters",
        lambda pernic: {
            n: io(1, 2) for n in ("eth0", "wlan0", "eth1", "docker0", "lo")
        },
    )
    assert rm.posix_networks(tmp_path) == {
        "net_eth0": ("eth0", "eth0", "ethernet", 1, 2),
        "net_wlan0": ("wlan0", "wlan0", "wifi", 1, 2),
    }


@pytest.mark.skipif(sys.platform != "win32", reason="Windows performance counters")
def test_windows_cpu_and_memory_survive_missing_gpu_counters():
    def no_gpus():
        raise AttributeError("function 'D3DKMTEnumAdapters3' not found")

    def no_networks():
        raise rm.ResourceProbeError("GetIfTable2 failed (0x00000032)")

    probe = rm.WindowsProbe(open_gpus=no_gpus, read_networks=no_networks)
    try:
        time.sleep(1)
        for _ in range(rm.OptionalPart.MAX_FAILURES):
            s = probe.sample()
    finally:
        probe.close()
    assert 0 <= s.cpu_percent <= 100 and s.memory_total_bytes > 0
    assert s.devices == [] and "D3DKMTEnumAdapters3" in s.devices_error
    assert s.networks == [] and "GetIfTable2" in s.networks_error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows IP Helper")
def test_windows_networks_lists_connected_hardware_adapters_only():
    nets = rm.windows_networks()
    names = [name for name, *_ in nets.values()]
    assert not any(n.startswith(("vEthernet", "Loopback")) for n in names)
    assert all(
        kind in ("ethernet", "wifi", "network") for _, _, kind, _, _ in nets.values()
    )
    # Not cross-checked against psutil: on Azure VMs the accelerated-networking
    # adapter is up here but not in psutil's view, and both are correct.
    assert all(name for name in names)
    assert all(sent >= 0 and recv >= 0 for *_, sent, recv in nets.values())


# ── Disk rates ───────────────────────────────────────────────────────────────


class _DiskCounters:
    def __init__(self, *reads):
        self._reads = list(reads)
        self.now = 0.0

    def read(self):
        return self._reads.pop(0)

    def clock(self):
        return self.now


def test_disk_rate_is_bytes_per_second_between_reads():
    c = _DiskCounters((1000, 5000), (3000, 5000), (3000, 9000))
    rates = rm.DiskRates(c.read, c.clock)
    c.now = 2.0
    first = rates.sample()
    assert (first.read_bytes_per_s, first.write_bytes_per_s) == (1000.0, 0.0)
    c.now = 2.5
    second = rates.sample()
    assert (second.read_bytes_per_s, second.write_bytes_per_s) == (0.0, 8000.0)


def test_a_disk_counter_reset_does_not_go_negative():
    c = _DiskCounters((9000, 9000), (100, 9500))
    rates = rm.DiskRates(c.read, c.clock)
    c.now = 1.0
    s = rates.sample()
    assert (s.read_bytes_per_s, s.write_bytes_per_s) == (0.0, 500.0)


def _io(read, write):
    return SimpleNamespace(read_bytes=read, write_bytes=write)


def test_a_pc_with_no_disk_counters_says_so(monkeypatch):
    monkeypatch.setattr(psutil, "disk_io_counters", lambda perdisk=False: None)
    with pytest.raises(rm.ResourceProbeError, match="no disk counters"):
        rm.psutil_disk_bytes()


def test_disk_bytes_add_up_every_disk(monkeypatch, tmp_path):
    disks = {"disk0": _io(100, 10), "disk1": _io(5, 1)}
    monkeypatch.setattr(psutil, "disk_io_counters", lambda perdisk=False: disks)
    assert rm.psutil_disk_bytes(tmp_path / "no-sysfs") == (105, 11)


def test_linux_disk_bytes_leave_out_devices_layered_on_a_disk(monkeypatch, tmp_path):
    # An encrypted install: the same read shows on nvme0n1 and again on dm-0.
    disks = {"nvme0n1": _io(100, 10), "dm-0": _io(100, 10), "zram0": _io(50, 50)}
    monkeypatch.setattr(psutil, "disk_io_counters", lambda perdisk=False: disks)
    for name in disks:
        (tmp_path / name).mkdir()
    (tmp_path / "nvme0n1" / "device").mkdir()
    assert rm.psutil_disk_bytes(tmp_path) == (100, 10)


def test_linux_with_only_virtual_block_devices_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(
        psutil, "disk_io_counters", lambda perdisk=False: {"loop0": _io(1, 1)}
    )
    (tmp_path / "loop0").mkdir()
    with pytest.raises(rm.ResourceProbeError, match="no hardware disk"):
        rm.psutil_disk_bytes(tmp_path)


def test_posix_probe_reads_disk_activity(tmp_path):
    s = rm.PosixProbe(drm_root=tmp_path).sample()
    assert s.disk_error is None
    assert s.disk.read_bytes_per_s >= 0 and s.disk.write_bytes_per_s >= 0


def test_disk_that_cannot_be_read_says_why_and_cpu_still_shows(tmp_path, monkeypatch):
    monkeypatch.setattr(psutil, "disk_io_counters", lambda perdisk=False: None)
    probe = rm.PosixProbe(drm_root=tmp_path)
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert s.disk is None
    assert "no disk counters" in s.disk_error
    assert 0 <= s.cpu_percent <= 100
    payload = rm.to_payload([s], 1.0)
    assert payload["disk"] is None and "no disk counters" in payload["disk_error"]
    resources_router.ResourceUsage(**payload)


def test_payload_carries_disk_history_oldest_first():
    def sample(read, write):
        return rm.Sample(
            cpu_percent=1.0,
            cpu_ghz=None,
            memory_used_bytes=1,
            memory_total_bytes=2,
            disk=rm.DiskSample(read, write) if read is not None else None,
        )

    payload = rm.to_payload([sample(None, None), sample(10.4, 0), sample(2048, 512)], 1)
    assert payload["disk"] == {
        "read_bytes_per_s": 2048,
        "write_bytes_per_s": 512,
        # A sample taken before the disk could be read counts as no activity.
        "read_history": [0, 10, 2048],
        "write_history": [0, 0, 512],
    }
    assert resources_router.ResourceUsage(**payload).disk.read_history == [0, 10, 2048]


# ── macOS GPUs ───────────────────────────────────────────────────────────────

APPLE_STATS = {
    "Device Utilization %": 37,
    "Renderer Utilization %": 30,
    "In use system memory": 25 * 2**30,
    "Alloc system memory": 34 * 2**30,
}


def test_a_mac_gpu_is_its_device_utilization_and_memory_in_use():
    [gpu] = rm.mac_gpu_samples([("gpu_1ce", "Apple M5 Pro", APPLE_STATS)])
    assert (gpu.key, gpu.name, gpu.kind) == ("gpu_1ce", "Apple M5 Pro", "gpu")
    assert (gpu.percent, gpu.memory_used_bytes) == (37.0, 25 * 2**30)


def test_a_mac_gpu_named_in_c_string_data_is_decoded():
    stats = {"Device Utilization %": 5, "In use system memory": 2**30}
    [gpu] = rm.mac_gpu_samples([("gpu_2", b"Intel Iris Plus Graphics\x00", stats)])
    assert gpu.name == "Intel Iris Plus Graphics"
    # Off Apple silicon that figure is system memory, not the card's, so none is shown.
    assert gpu.memory_used_bytes is None


def test_an_apple_gpu_with_no_memory_figure_shows_none_not_zero():
    [gpu] = rm.mac_gpu_samples([("a", "Apple M1", {"Device Utilization %": 5})])
    assert gpu.memory_used_bytes is None


def test_a_mac_gpu_without_a_load_figure_does_not_hide_the_one_with_it():
    entries = [
        ("igpu", "Intel UHD Graphics 630", {"Device Utilization %": 12}),
        ("dgpu", "AMD Radeon Pro 5500M", {}),  # powered down
    ]
    assert [d.name for d in rm.mac_gpu_samples(entries)] == ["Intel UHD Graphics 630"]


def test_a_mac_gpu_load_stays_between_0_and_100():
    over = rm.mac_gpu_samples([("a", "GPU", {"Device Utilization %": 140})])
    assert over[0].percent == 100.0


def test_a_mac_with_no_gpu_in_the_registry_says_so():
    with pytest.raises(rm.ResourceProbeError, match="lists no GPU"):
        rm.mac_gpu_samples([])


@pytest.mark.parametrize(
    "stats",
    [None, {}, {"Device Utilization %": "busy"}, {"Device Utilization %": True}],
)
def test_a_mac_gpu_driver_without_a_load_figure_says_which(stats):
    with pytest.raises(rm.ResourceProbeError, match="Apple M5 Pro.*Device Utilization"):
        rm.mac_gpu_samples([("gpu_1", "Apple M5 Pro", stats)])


class _FakeGpus:
    def __init__(self, entries):
        self.entries = entries
        self.closed = False

    def sample(self):
        return rm.mac_gpu_samples(self.entries)

    def close(self):
        self.closed = True


def test_posix_probe_reads_the_gpus_it_is_given(tmp_path):
    gpus = _FakeGpus([("gpu_1", "Apple M5 Pro", APPLE_STATS)])
    probe = rm.PosixProbe(drm_root=tmp_path, gpus=lambda: gpus)
    s = probe.sample()
    assert [(d.name, d.percent) for d in s.devices] == [("Apple M5 Pro", 37.0)]
    assert s.devices_error is None
    probe.close()
    assert gpus.closed


def test_a_mac_gpu_that_cannot_be_read_says_why_and_cpu_still_shows(tmp_path):
    gpus = _FakeGpus([("gpu_1", "Apple M5 Pro", {})])
    probe = rm.PosixProbe(drm_root=tmp_path, gpus=lambda: gpus)
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert s.devices == []
    assert "Apple M5 Pro" in s.devices_error
    assert 0 <= s.cpu_percent <= 100


def test_registry_data_in_an_unknown_shape_costs_only_the_gpu_tile(tmp_path):
    class _Garbled(_FakeGpus):
        def sample(self):
            raise ValueError("Invalid file")  # as plistlib raises

    probe = rm.PosixProbe(drm_root=tmp_path, gpus=lambda: _Garbled([]))
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = probe.sample()
    assert "Invalid file" in s.devices_error
    assert s.memory_total_bytes > 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS I/O Registry")
def test_this_macs_gpu_answers_the_registry():
    gpus = rm.MacGpus()
    devices = gpus.sample()
    assert devices, "every Mac has a GPU"
    for d in devices:
        assert d.kind == "gpu" and d.name
        assert 0 <= d.percent <= 100
        assert d.memory_used_bytes is None or d.memory_used_bytes >= 0
    # The registry id keys the history, so it must not change between reads.
    assert [d.key for d in gpus.sample()] == [d.key for d in devices]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS I/O Registry")
def test_the_default_probe_on_a_mac_shows_its_gpu():
    probe = rm.default_probe()
    try:
        s = probe.sample()
    finally:
        probe.close()
    assert s.devices_error is None
    assert [d.kind for d in s.devices] == ["gpu"] * len(s.devices) and s.devices


# ── Linux GPUs GAIA cannot read ──────────────────────────────────────────────


def test_a_linux_gpu_that_publishes_no_usage_is_named_not_hidden(tmp_path, caplog):
    (tmp_path / "card0" / "device").mkdir(parents=True)  # an Intel or NVIDIA card
    (tmp_path / "card0-HDMI-A-1").mkdir()
    with caplog.at_level(logging.INFO, logger=rm.logger.name):
        probe = rm.PosixProbe(drm_root=tmp_path)
        s = probe.sample()  # said at once: waiting won't make the driver publish it
    assert s.devices == []
    assert "card0" in s.devices_error and "AMD" in s.devices_error
    assert "HDMI" not in s.devices_error
    # An expected state on such a PC: one plain line, no error and no traceback.
    said = [r for r in caplog.records if "GPU" in r.getMessage()]
    assert [r.levelno for r in said] == [logging.INFO] and said[0].exc_info is None


def test_a_pc_with_no_graphics_card_shows_no_gpu_tile_and_no_error(tmp_path):
    probe = rm.PosixProbe(drm_root=tmp_path)
    for _ in range(rm.OptionalPart.MAX_FAILURES + 1):
        s = probe.sample()
    assert s.devices == [] and s.devices_error is None


# ── The detail view: cores, memory pressure, thermal state ───────────────────


def test_apple_core_kinds_are_listed_slowest_first_as_macos_numbers_them():
    ints = {
        "hw.nperflevels": 2,
        "hw.perflevel0.logicalcpu": 6,
        "hw.perflevel1.logicalcpu": 12,
    }
    names = {"hw.perflevel0.name": "Super", "hw.perflevel1.name": "Performance"}
    groups = rd.mac_core_groups(ints.__getitem__, names.__getitem__)
    assert [(g.name, g.count) for g in groups] == [("Performance", 12), ("Super", 6)]


def test_a_mac_with_one_kind_of_core_lists_no_kinds():
    assert rd.mac_core_groups(lambda name: 1, lambda name: "Performance") == []


def test_an_intel_mac_with_no_performance_levels_lists_no_kinds():
    def missing(name):
        raise FileNotFoundError(2, f"sysctl {name}")

    assert rd.mac_core_groups(missing, missing) == []


@pytest.mark.parametrize(
    "level, word", [(1, "normal"), (2, "warning"), (4, "critical")]
)
def test_memory_pressure_is_worded_as_macos_levels_it(level, word):
    assert rd.mac_memory_pressure(lambda name: level) == word


def test_an_unknown_memory_pressure_level_is_an_error_not_a_guess():
    with pytest.raises(ValueError, match="unknown memory pressure level \\(3\\)"):
        rd.mac_memory_pressure(lambda name: 3)


def test_thermal_states_are_named_and_an_unknown_one_is_an_error():
    assert [rd.thermal_name(i) for i in range(4)] == [
        "nominal",
        "fair",
        "serious",
        "critical",
    ]
    with pytest.raises(ValueError, match="unknown thermal state"):
        rd.thermal_name(7)


def test_windows_core_loads_are_ordered_by_core_and_leave_out_totals():
    loads = rm.core_loads(
        [
            ("0,10", 30.0),
            ("0,2", 120.0),
            ("0,_Total", 50.0),
            ("_Total", 50.0),
            ("0,0", 5),
        ]
    )
    assert loads == [5.0, 100.0, 30.0]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sysctl")
def test_this_macs_details_can_be_read():
    assert rd.mac_memory_pressure() in ("normal", "warning", "critical")
    assert rd.MacThermal().state() in ("nominal", "fair", "serious", "critical")
    groups = rd.core_groups()
    if groups:  # Apple silicon
        assert sum(g.count for g in groups) == psutil.cpu_count()
        assert all(g.name for g in groups)


class _Cores:
    def __init__(self, loads):
        self.loads = loads

    def sample(self):
        return self.loads

    def close(self):
        pass


def _blank():
    return rm.Sample(
        cpu_percent=1.0, cpu_ghz=None, memory_used_bytes=1, memory_total_bytes=2
    )


def test_details_fill_in_cores_swap_and_gaias_processes():
    details = rm.HostDetails(
        lambda: _Cores([10.0, 20.0]), lambda: "http://x:1", mac=False
    )
    s = details.fill(_blank())
    assert s.cpu_cores == [10.0, 20.0]
    assert s.swap_total_bytes is not None and s.swap_used_bytes <= s.swap_total_bytes
    assert [g.role for g in s.gaia][:1] == ["backend"]
    # Not a Mac: no pressure or thermal state, and that is not an error.
    assert (s.memory_pressure, s.thermal, s.core_groups) == (None, None, [])
    assert s.detail_errors == {}


def test_a_detail_that_cannot_be_read_says_why_and_the_rest_still_show():
    def broken():
        raise OSError("PdhAddEnglishCounter failed")

    details = rm.HostDetails(broken, lambda: "http://x:1", mac=False)
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = details.fill(_blank())
    assert s.cpu_cores == []
    assert "PdhAddEnglishCounter" in s.detail_errors["cores"]
    assert s.gaia and s.swap_total_bytes is not None
    payload = rm.to_payload([s], 1.0)
    assert payload["cpu"]["cores"] == [] and "cores" in payload["detail_errors"]
    resources_router.ResourceUsage(**payload)


def test_core_kinds_that_do_not_match_the_cores_read_are_left_out():
    details = rm.HostDetails(lambda: _Cores([1.0] * 4), lambda: "http://x:1", mac=False)
    details._groups = [rd.CoreGroup("Efficiency", 4), rd.CoreGroup("Performance", 4)]
    assert details.fill(_blank()).core_groups == []
    details._groups = [rd.CoreGroup("Efficiency", 2), rd.CoreGroup("Performance", 2)]
    assert [g.count for g in details.fill(_blank()).core_groups] == [2, 2]


# ── GAIA's own processes ─────────────────────────────────────────────────────


class _Proc:
    """A stand-in for psutil.Process in a made-up process tree."""

    def __init__(self, pid, name, cpu=0.0, rss=0, cmdline=(), listens=(), parent=None):
        self.pid, self._name, self.cpu, self.rss = pid, name, cpu, rss
        self._cmdline, self._listens, self._parent = list(cmdline), listens, parent
        self._children = []
        self.gone = False
        self.denied = False
        if parent is not None:
            parent._children.append(self)

    def _check(self):
        if self.gone:
            raise psutil.NoSuchProcess(self.pid)
        if self.denied:
            raise psutil.AccessDenied(self.pid)

    def is_running(self):
        return not self.gone

    def name(self):
        self._check()
        return self._name

    def cmdline(self):
        return self._cmdline

    def parent(self):
        return self._parent

    def parents(self):
        out, p = [], self._parent
        while p is not None:
            out.append(p)
            p = p._parent
        return out

    def children(self, recursive=False):
        out = []
        for c in self._children:
            out.append(c)
            out.extend(c.children(recursive=True))
        return out

    def cpu_percent(self, _interval):
        self._check()
        return self.cpu

    def memory_info(self):
        self._check()
        return SimpleNamespace(rss=self.rss)

    def net_connections(self, kind="tcp"):
        return [
            SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=p))
            for p in self._listens
        ]


def _gaia_tree():
    app = _Proc(1, "gaia-desktop", cpu=8.0, rss=100)
    _Proc(2, "GAIA Helper (Renderer)", cpu=16.0, rss=200, parent=app)
    backend = _Proc(3, "gaia", cpu=40.0, rss=300, parent=app)
    daemon = _Proc(
        4,
        "gaia",
        cpu=0.0,
        rss=50,
        cmdline=["gaia", "-m", "gaia.daemon"],
    )  # started detached, so it is nobody's child
    backend.daemon = daemon
    _Proc(5, "gaia-agent", cpu=80.0, rss=400, parent=daemon)
    _Proc(6, "node", cpu=4.0, rss=60, cmdline=["node", "mcp-server.js"], parent=backend)
    server = _Proc(7, "lemond", cpu=2.0, rss=70, listens=(13305,))
    _Proc(8, "llama-server", cpu=400.0, rss=24_000, parent=server)
    other = _Proc(9, "lemond", cpu=99.0, rss=999, listens=(9000,))  # another install
    return app, backend, [app, server, other]


def _groups(procs):
    return {
        g.role: (g.count, g.cpu_percent, g.memory_bytes, g.names)
        for g in procs.sample()
    }


def _gaia(backend, app=None, url="http://localhost:13305/api/v1", daemon=None, **kw):
    return rd.GaiaProcesses(
        lambda: url,
        backend,
        cpu_count=8,
        app=lambda: app,
        daemon=lambda: daemon,
        **kw,
    )


def test_gaias_processes_are_grouped_by_what_they_do(monkeypatch):
    app, backend, everything = _gaia_tree()
    monkeypatch.setattr(psutil, "process_iter", lambda: everything)
    assert _groups(_gaia(backend, app, daemon=backend.daemon)) == {
        "app": (2, 3.0, 300, ["gaia-desktop", "GAIA Helper (Renderer)"]),
        # CPU is a share of all 8 cores, as the CPU tile counts it.
        "backend": (2, 5.0, 350, ["gaia"]),
        "agent": (1, 10.0, 400, ["gaia-agent"]),
        "tools": (1, 0.5, 60, ["node"]),
        "model_server": (1, 0.25, 70, ["lemond"]),
        "model_runtime": (1, 50.0, 24_000, ["llama-server"]),
    }


def test_the_daemon_is_found_from_its_record_not_from_its_parent(monkeypatch):
    from gaia.daemon import instance

    daemon = _Proc(4, "gaia", cmdline=["gaia", "-m", "gaia.daemon"])
    reused = _Proc(5, "Safari")  # a stale record whose pid went to another program
    monkeypatch.setattr(psutil, "Process", {4: daemon, 5: reused}.get)
    record = SimpleNamespace(pid=4)
    monkeypatch.setattr(instance, "read_instance", lambda: record)
    assert rd.daemon_process() is daemon
    record.pid = 5
    assert rd.daemon_process() is None
    monkeypatch.setattr(instance, "read_instance", lambda: None)
    assert rd.daemon_process() is None


def test_a_backend_no_app_started_counts_no_desktop_app(monkeypatch):
    # Run from a terminal: the parent is a shell, whatever it is called.
    shell = _Proc(1, "gaia-dev-shell", cpu=8.0, rss=100)
    backend = _Proc(3, "gaia", cpu=8.0, rss=300, parent=shell)
    monkeypatch.setattr(psutil, "process_iter", lambda: [])
    assert list(_groups(_gaia(backend))) == ["backend"]


def test_an_agent_the_desktop_app_started_counts_as_the_agent(monkeypatch):
    app = _Proc(1, "gaia-desktop", cpu=8.0, rss=100)
    backend = _Proc(3, "gaia", cpu=8.0, rss=300, parent=app)
    _Proc(5, "gaia-agent", cpu=8.0, rss=400, parent=app)
    monkeypatch.setattr(psutil, "process_iter", lambda: [])
    assert {r: v[0] for r, v in _groups(_gaia(backend, app)).items()} == {
        "app": 1,
        "backend": 1,
        "agent": 1,
    }


def test_the_desktop_app_is_the_process_that_names_itself(monkeypatch):
    assert rd.app_process({}) is None
    assert rd.app_process({"GAIA_APP_PID": "not-a-pid"}) is None
    assert rd.app_process({"GAIA_APP_PID": str(os.getpid())}).pid == os.getpid()

    def gone(pid):
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", gone)
    assert rd.app_process({"GAIA_APP_PID": "4242"}) is None


def test_a_model_server_on_another_pc_or_port_is_not_counted(monkeypatch):
    app, backend, everything = _gaia_tree()
    monkeypatch.setattr(psutil, "process_iter", lambda: everything)
    remote = _gaia(backend, app, url="https://models.example.com/api/v1")
    assert "model_server" not in _groups(remote)
    elsewhere = _gaia(backend, app, url="http://127.0.0.1:4000/api/v1")
    assert "model_runtime" not in _groups(elsewhere)


def test_gaias_own_model_server_under_the_backend_counts_as_the_server(monkeypatch):
    backend = _Proc(3, "gaia", cpu=8.0, rss=300)
    server = _Proc(7, "lemond", cpu=8.0, rss=70, listens=(13305,), parent=backend)
    _Proc(8, "llama-server", cpu=80.0, rss=9_000, parent=server)
    monkeypatch.setattr(psutil, "process_iter", lambda: [backend, server])
    assert {r: v[0] for r, v in _groups(_gaia(backend)).items()} == {
        "backend": 1,
        "model_server": 1,
        "model_runtime": 1,
    }


def test_a_model_server_that_exits_while_being_looked_up_costs_nothing_else(
    monkeypatch,
):
    backend = _Proc(3, "gaia", cpu=8.0, rss=300)
    server = _Proc(7, "lemond", cpu=8.0, rss=70, listens=(13305,))
    monkeypatch.setattr(rd, "find_model_server", lambda port: server)
    server.cpu_percent = lambda _i: (_ for _ in ()).throw(psutil.NoSuchProcess(7))
    assert list(_groups(_gaia(backend))) == ["backend"]


def test_a_process_that_exits_drops_out_and_a_new_one_is_first_read_a_sample_later(
    monkeypatch,
):
    app, backend, everything = _gaia_tree()
    monkeypatch.setattr(psutil, "process_iter", lambda: everything)
    now = [0.0]
    daemon = backend.daemon
    procs = _gaia(backend, app, daemon=daemon, clock=lambda: now[0])
    [agent] = daemon.children()
    agent.gone = True
    assert "agent" not in _groups(procs)
    _Proc(10, "gaia-agent", cpu=8.0, rss=1, parent=daemon)
    assert "agent" not in _groups(procs)  # not looked up again yet
    now[0] = rd.MEMBERS_REFRESH_S
    # Found at the end of this sample and read on the next: a reading taken the
    # moment a process is found measures no time at all.
    assert "agent" not in _groups(procs)
    assert _groups(procs)["agent"] == (1, 1.0, 1, ["gaia-agent"])


def test_a_process_gaia_may_not_measure_is_counted_as_unreadable_not_as_zero(
    monkeypatch,
):
    app, backend, everything = _gaia_tree()
    monkeypatch.setattr(psutil, "process_iter", lambda: everything)
    now = [0.0]
    procs = _gaia(backend, app, clock=lambda: now[0])
    helper = app.children()[0]
    helper.denied = True
    assert _groups(procs)["app"] == (1, 1.0, 100, ["gaia-desktop"])
    assert procs.unreadable == 1
    # Not asked again every few seconds, so the total doesn't flicker.
    now[0] = rd.MEMBERS_REFRESH_S
    _groups(procs)
    helper.denied = False
    assert _groups(procs)["app"][0] == 1 and procs.unreadable == 1
    helper.gone = True
    now[0] = 2 * rd.MEMBERS_REFRESH_S
    _groups(procs)
    assert procs.unreadable == 0


def test_one_process_cannot_read_busier_than_a_whole_cpu():
    backend = _Proc(3, "gaia", cpu=6400.0, rss=1)  # a first tick on a coarse clock
    assert _groups(_gaia(backend, url="https://elsewhere/v1"))["backend"][1] == 100.0


def test_local_port_is_none_for_a_server_somewhere_else():
    assert rd.local_port("http://localhost:13305/api/v1") == 13305
    assert rd.local_port("http://127.0.0.1/api/v1") == 80
    assert rd.local_port("https://lemonade.example.com:8443/v1") is None


def test_this_backends_own_process_is_measured():
    procs = rd.GaiaProcesses(lambda: "http://localhost:1/api/v1", daemon=lambda: None)
    [backend] = [g for g in procs.sample() if g.role == "backend"]
    assert backend.count >= 1 and backend.memory_bytes > 0


def test_payload_carries_gaias_processes_and_their_history():
    def with_gaia(cpu, mem):
        s = _blank()
        s.gaia = [
            rd.ProcessGroup("backend", ["gaia"], 1, cpu, mem),
            rd.ProcessGroup("model_runtime", ["llama-server"], 1, 50.0, 1000),
        ]
        s.cpu_cores = [5.04, 80.0]
        s.core_groups = [rd.CoreGroup("Efficiency", 1), rd.CoreGroup("Performance", 1)]
        s.swap_used_bytes, s.swap_total_bytes = 3, 9
        s.memory_pressure, s.thermal = "warning", "fair"
        return s

    payload = rm.to_payload([_blank(), with_gaia(1.0, 10), with_gaia(2.26, 20)], 1.0)
    assert payload["gaia"]["cpu_percent"] == 52.3
    assert payload["gaia"]["memory_bytes"] == 1020
    # The sample taken before GAIA's processes were read is a gap, not a 0.
    assert payload["gaia"]["cpu_history"] == [51.0, 52.3]
    assert payload["gaia"]["unreadable"] == 0
    assert [g["role"] for g in payload["gaia"]["groups"]] == [
        "backend",
        "model_runtime",
    ]
    assert payload["cpu"]["cores"] == [5.0, 80.0]
    assert payload["cpu"]["core_groups"] == [
        {"name": "Efficiency", "count": 1},
        {"name": "Performance", "count": 1},
    ]
    assert payload["memory"]["pressure"] == "warning" and payload["thermal"] == "fair"
    model = resources_router.ResourceUsage(**payload)
    assert model.gaia.groups[1].names == ["llama-server"]
    assert (model.memory.swap_used_bytes, model.memory.swap_total_bytes) == (3, 9)


def test_one_missed_read_of_gaias_processes_keeps_the_reading_before_it():
    read, missed = _blank(), _blank()
    read.gaia = [rd.ProcessGroup("backend", ["gaia"], 1, 4.0, 10)]
    payload = rm.to_payload([read, missed], 1.0)
    assert payload["gaia"]["cpu_percent"] == 4.0
    assert payload["gaia"]["cpu_history"] == [4.0]


def test_gaias_processes_that_keep_failing_are_reported_not_shown_stale():
    read, failed = _blank(), _blank()
    read.gaia = [rd.ProcessGroup("backend", ["gaia"], 1, 4.0, 10)]
    failed.detail_errors = {"gaia": "access denied"}
    payload = rm.to_payload([read, failed], 1.0)
    assert payload["gaia"] is None and payload["detail_errors"] == {
        "gaia": "access denied"
    }


def test_a_gaia_process_read_that_breaks_costs_only_its_tile():
    class _Broken:
        unreadable = 0

        def sample(self):
            raise psutil.AccessDenied(1)

    details = rm.HostDetails(lambda: _Cores([1.0]), lambda: "http://x:1", mac=False)
    details._parts["gaia"] = rm.OptionalPart("GAIA process", _Broken)
    for _ in range(rm.OptionalPart.MAX_FAILURES):
        s = details.fill(_blank())
    assert s.gaia == [] and "gaia" in s.detail_errors
    assert s.cpu_cores == [1.0]


def test_core_kinds_are_read_again_until_they_can_be(monkeypatch):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("sysctl busy")
        return [rd.CoreGroup("Performance", 1), rd.CoreGroup("Super", 1)]

    monkeypatch.setattr(rd, "core_groups", flaky)
    monkeypatch.setattr(rd, "mac_memory_pressure", lambda: "normal")
    monkeypatch.setattr(rd, "MacThermal", lambda: SimpleNamespace(state=lambda: "fair"))
    details = rm.HostDetails(lambda: _Cores([1.0, 2.0]), lambda: "http://x:1", mac=True)
    assert details.fill(_blank()).core_groups == []
    s = details.fill(_blank())
    assert [g.name for g in s.core_groups] == ["Performance", "Super"]
    assert (s.memory_pressure, s.thermal) == ("normal", "fair")
    details.fill(_blank())
    assert len(calls) == 2  # read once it worked, not every second
