# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reading GPUs, NPUs and memory limits from Windows.

Windows' libraries are stood in for here, so what GAIA makes of their answers
is checked on every OS. ``test_free_memory_fit.py`` asks the real ones.
"""

import ctypes
import shutil
import sys
from types import SimpleNamespace

import pytest

from gaia.llm import windows_commit, windows_gpu
from gaia.llm.windows_gpu import Adapter, PdhStatusError, ResourceProbeError

GB = 1024**3
RENDER, SOFTWARE, COMPUTE_ONLY = 1 << 0, 1 << 2, 1 << 11
MORE_DATA, NO_INSTANCE, NO_DATA = 0x800007D2, 0x800007D1, 0x800007D5
DEDICATED = {"dedicated": r"\GPU Adapter Memory(*)\Dedicated Usage"}


class FakeGdi:
    """D3DKMT over a list of ``(name, type bits)``; handles count from 1."""

    def __init__(self, *adapters, enum_status=0, query_status=0):
        self.adapters = adapters
        self.enum_status = enum_status
        self.query_status = query_status
        self.closed = []

    def D3DKMTEnumAdapters3(self, ref):
        request = ref._obj
        assert request.Filter == 1, "compute-only adapters (NPUs) must be asked for"
        request.NumAdapters = len(self.adapters)
        if request.pAdapters:
            for i in range(len(self.adapters)):
                request.pAdapters[i].hAdapter = i + 1
                request.pAdapters[i].AdapterLuid.LowPart = 0xA0 + i
        return self.enum_status

    def D3DKMTQueryAdapterInfo(self, ref):
        query = ref._obj
        name, bits = self.adapters[query.hAdapter - 1]
        if query.Type == 15:
            value = ctypes.c_uint32(bits)
            assert query.PrivateDriverDataSize == ctypes.sizeof(value)
        else:
            assert query.Type == 65
            value = ctypes.create_unicode_buffer(name)
        ctypes.memmove(
            query.pPrivateDriverData, ctypes.byref(value), ctypes.sizeof(value)
        )
        return self.query_status

    def D3DKMTCloseAdapter(self, ref):
        self.closed.append(ref._obj.value)
        return 0


class FakePdh:
    """One counter. *readings* are ``(instance, value, status)``."""

    def __init__(self, readings=(), *, single=None, **statuses):
        self.readings = readings
        self.single = single
        self.statuses = statuses
        self.closed = 0
        self._keep = []

    def PdhOpenQueryW(self, _source, _user, _query):
        return self.statuses.get("open", 0)

    def PdhAddEnglishCounterW(self, _query, _path, _user, _counter):
        return self.statuses.get("add", 0)

    def PdhCollectQueryData(self, _query):
        return self.statuses.get("collect", 0)

    def PdhGetFormattedCounterValue(self, _counter, _format, _type, ref):
        ref._obj.CStatus, ref._obj.doubleValue = self.single
        return self.statuses.get("value", 0)

    def PdhGetFormattedCounterArrayW(self, _counter, _format, size, count, buf):
        if "array" in self.statuses:
            return ctypes.c_int32(self.statuses["array"]).value  # as a DLL returns it
        items = windows_gpu._PdhItem * len(self.readings)
        size._obj.value, count._obj.value = ctypes.sizeof(items), len(self.readings)
        if buf is None:
            return ctypes.c_int32(MORE_DATA).value
        array = items.from_buffer(buf)
        self._keep.append(array)
        for item, (name, value, status) in zip(array, self.readings):
            item.szName = name
            item.FmtValue.CStatus, item.FmtValue.doubleValue = status, value
        return 0

    def PdhCloseQuery(self, _query):
        self.closed += 1
        return 0


@pytest.fixture
def windows(monkeypatch):
    """Serve these fakes from ``ctypes.WinDLL``."""

    def install(**dlls):
        monkeypatch.setattr(
            ctypes, "WinDLL", lambda name, **_kwargs: dlls[name], raising=False
        )

    return install


class TestAdapters:
    def test_a_gpu_and_an_npu_are_told_apart(self, windows):
        gdi = FakeGdi(
            ("AMD Radeon 8060S ", RENDER),
            ("NPU Compute Accelerator", RENDER | COMPUTE_ONLY),
        )
        windows(gdi32=gdi)
        assert windows_gpu.windows_adapters() == [
            Adapter("0x00000000_0x000000a0", "AMD Radeon 8060S", "gpu"),
            Adapter("0x00000000_0x000000a1", "NPU Compute Accelerator", "npu"),
        ]
        assert gdi.closed == [1, 2]

    def test_software_and_display_only_adapters_are_left_out(self, windows):
        windows(
            gdi32=FakeGdi(
                ("Microsoft Basic Render Driver", RENDER | SOFTWARE), ("Display", 0)
            )
        )
        assert windows_gpu.windows_adapters() == []

    def test_a_failed_listing_says_which_call_failed(self, windows):
        windows(gdi32=FakeGdi(enum_status=-1))
        with pytest.raises(ResourceProbeError, match="EnumAdapters3.*0xffffffff"):
            windows_gpu.windows_adapters()

    def test_adapters_are_closed_when_one_cannot_be_read(self, windows):
        gdi = FakeGdi(("a", RENDER), ("b", RENDER), query_status=5)
        windows(gdi32=gdi)
        with pytest.raises(ResourceProbeError, match="QueryAdapterInfo"):
            windows_gpu.windows_adapters()
        assert gdi.closed == [1, 2]


class TestGpuMemoryInUse:
    GPU = ("AMD Radeon RX 9070", RENDER)
    NPU = ("NPU", RENDER | COMPUTE_ONLY)

    def test_each_gpu_gets_its_own_readings_added_up(self, windows):
        pdh = FakePdh(
            [
                ("luid_0x00000000_0x000000A0_phys_0", 3.0 * GB, 0),
                ("luid_0x00000000_0x000000A0_phys_1", 1.0 * GB, 1),
                ("luid_0x00000000_0x000000A1_phys_0", 9.0 * GB, 0),  # the NPU
                ("luid_0x00000000_0x000000A0_phys_2", 7.0 * GB, 0xC0000BBA),  # invalid
                ("_total", 99.0 * GB, 0),
            ]
        )
        windows(gdi32=FakeGdi(self.GPU, self.NPU), pdh=pdh)
        assert windows_gpu.gpu_memory_in_use() == (("AMD Radeon RX 9070", 4.0),)
        assert pdh.closed == 1

    def test_shared_memory_is_read_from_its_own_counter(self, windows):
        pdh = FakePdh([("luid_0x00000000_0x000000A0_phys_0", 5.0 * GB, 0)])
        paths = []
        pdh.PdhAddEnglishCounterW = lambda _q, path, _u, _c: paths.append(path) or 0
        windows(gdi32=FakeGdi(self.GPU), pdh=pdh)
        assert windows_gpu.gpu_shared_memory_in_use() == (("AMD Radeon RX 9070", 5.0),)
        assert paths == [r"\GPU Adapter Memory(*)\Shared Usage"]
        assert pdh.closed == 1

    @pytest.mark.parametrize("status", [NO_INSTANCE, NO_DATA])
    def test_nothing_running_is_no_reading_not_an_error(self, windows, status):
        windows(gdi32=FakeGdi(self.GPU), pdh=FakePdh(array=status))
        assert windows_gpu.gpu_memory_in_use() == ()

    @pytest.mark.parametrize("step, closed", [("open", 0), ("add", 1), ("collect", 1)])
    def test_a_counter_that_will_not_start_raises_and_is_closed(
        self, windows, step, closed
    ):
        pdh = FakePdh(**{step: 0x800007D0})
        windows(gdi32=FakeGdi(self.GPU), pdh=pdh)
        with pytest.raises(PdhStatusError) as failed:
            windows_gpu.gpu_memory_in_use()
        assert failed.value.status == 0x800007D0
        assert pdh.closed == closed

    def test_a_failed_reading_raises_and_the_query_is_closed(self, windows):
        pdh = FakePdh(array=0xC0000BC6)
        windows(gdi32=FakeGdi(self.GPU), pdh=pdh)
        with pytest.raises(PdhStatusError, match="dedicated"):
            windows_gpu.gpu_memory_in_use()
        assert pdh.closed == 1

    @pytest.mark.parametrize(
        "reading, status, expected",
        [((0, 42.5), 0, 42.5), ((0xC0000BBA, 42.5), 0, None), ((0, 42.5), 1, None)],
    )
    def test_a_single_value_counts_only_when_windows_says_it_is_valid(
        self, windows, reading, status, expected
    ):
        pdh = FakePdh(single=reading, value=status)
        windows(pdh=pdh)
        assert windows_gpu._collected(DEDICATED).value("dedicated") == expected


class FakeRegistry:
    """``winreg`` with one key holding *values*."""

    HKEY_LOCAL_MACHINE = object()

    def __init__(self, values):
        self.values = values

    def OpenKey(self, _hive, path):
        assert path.endswith("Memory Management")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def QueryValueEx(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], 7


class TestCommitRoom:
    @pytest.fixture
    def pc(self, windows, monkeypatch):
        """A PC with 32 GB of RAM, a 40 GB limit and 30 GB promised."""

        def set_up(registry, ok=1):
            page = 4096

            def get_performance_info(ref, size):
                info = ref._obj
                assert size == info.cb == ctypes.sizeof(info)
                info.PageSize = page
                info.PhysicalTotal = 32 * GB // page
                info.CommitLimit = 40 * GB // page
                info.CommitTotal = 30 * GB // page
                return ok

            windows(psapi=SimpleNamespace(GetPerformanceInfo=get_performance_info))
            monkeypatch.setattr(ctypes, "get_last_error", lambda: 8, raising=False)
            monkeypatch.setitem(sys.modules, "winreg", FakeRegistry(registry))
            monkeypatch.setattr(
                shutil,
                "disk_usage",
                lambda _drive: SimpleNamespace(total=1000 * GB, free=500 * GB),
            )

        return set_up

    def test_a_fixed_paging_file_grows_to_its_maximum(self, pc):
        pc(
            {
                "PagingFiles": [r"c:\pagefile.sys 8192 24576"],
                "ExistingPageFiles": [r"\??\C:\pagefile.sys"],
            }
        )
        # 10 GB left now, and the file can grow from 8 GB to 24 GB.
        assert windows_commit.commit_room_gb() == pytest.approx(26 * GB / 1e9)

    def test_a_paging_file_windows_manages_grows_to_three_times_ram(self, pc):
        pc(
            {
                "PagingFiles": [r"?:\pagefile.sys"],
                "ExistingPageFiles": [r"\??\C:\pagefile.sys"],
            }
        )
        assert windows_commit.commit_room_gb() == pytest.approx(98 * GB / 1e9)

    def test_no_paging_file_leaves_only_what_is_free_now(self, pc):
        pc({})
        assert windows_commit.commit_room_gb() == pytest.approx(10 * GB / 1e9)

    def test_a_refused_query_is_an_error(self, pc):
        pc({}, ok=0)
        with pytest.raises(windows_commit.WindowsCommitError, match="error 8"):
            windows_commit.commit_room_gb()
