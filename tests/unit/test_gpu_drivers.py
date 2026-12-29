# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The known-bad GPU driver table, the vulkan_coopmat setting, and the surfaces
that report them (gaia init --check, gaia init, the Agent UI API)."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gaia.config import GaiaConfig, GaiaConfigError
from gaia.llm import gpu_drivers
from gaia.llm.gpu_drivers import (
    COOPMAT_ENV,
    DRIVER_OVERRIDE_ENV,
    DriverVersionError,
    GpuDriver,
    build_driver_report,
    coopmat_env,
    gpu_driver_from_system_info,
    matching_issues,
    parse_driver_version,
)

STRIX = "AMD Radeon(TM) 8060S Graphics"
BAD = "32.0.12078.30"  # measured crashing
GOOD = "32.0.31041.1004"  # measured working


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(DRIVER_OVERRIDE_ENV, raising=False)
    monkeypatch.delenv(COOPMAT_ENV, raising=False)


def _adapters(monkeypatch, *adapters, platform="win32"):
    monkeypatch.setattr("gaia.llm.gpu_drivers.sys.platform", platform)
    monkeypatch.setattr(
        "gaia.llm.gpu_drivers.windows_display_adapters", lambda: list(adapters)
    )


def _info(name=STRIX, driver=None, os_version="Windows 11 Pro"):
    entry = {"name": name, "available": True}
    if driver is not None:
        entry["driver_version"] = driver
    return {"OS Version": os_version, "devices": {"amd_igpu": [entry]}}


class TestTable:
    def test_parse(self):
        assert parse_driver_version(" 32.0.12078.30 ") == (32, 0, 12078, 30)

    @pytest.mark.parametrize("text", ["", None, "32", "32.0.x", "v32.0.1", "32..1"])
    def test_parse_refuses_anything_but_dotted_numbers(self, text):
        with pytest.raises(DriverVersionError):
            parse_driver_version(text)

    @pytest.mark.parametrize(
        "name", [STRIX, "AMD Radeon(TM) 8050S", "Radeon(TM) 8040S"]
    )
    @pytest.mark.parametrize("version", [BAD, "32.0.11021.1", "31.0.1"])
    def test_strix_halo_on_windows_up_to_the_bad_driver_is_flagged(self, name, version):
        gpu = GpuDriver(name, version, "lemonade", "windows")
        assert [i.id for i in matching_issues(gpu)] == ["strix-halo-vulkan-coopmat"]

    @pytest.mark.parametrize("version", ["32.0.12078.31", "32.0.31016.2", GOOD, "33.0"])
    def test_newer_drivers_are_not_flagged(self, version):
        assert matching_issues(GpuDriver(STRIX, version, "lemonade", "windows")) == []

    def test_the_row_is_windows_only(self):
        for os_name in ("linux", "macos", None):
            assert matching_issues(GpuDriver(STRIX, BAD, "lemonade", os_name)) == []

    @pytest.mark.parametrize("name", ["AMD Radeon(TM) 890M", "NVIDIA GeForce RTX 4090"])
    def test_other_gpus_are_not_flagged(self, name):
        assert matching_issues(GpuDriver(name, BAD, "lemonade", "windows")) == []

    @pytest.mark.parametrize("version", [None, "unknown", ""])
    def test_an_unknown_driver_flags_nothing_and_says_so(self, version):
        gpu = GpuDriver(STRIX, version, None, "windows")
        assert matching_issues(gpu) == []
        assert "unknown" in gpu.describe() or "unreadable" in gpu.describe()


class TestDetection:
    def test_lemonade_reported_version_wins(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, GOOD))
        gpu = gpu_driver_from_system_info(_info(driver=BAD), local=True)
        assert (gpu.driver_version, gpu.driver_source) == (BAD, "lemonade")

    def test_local_windows_falls_back_to_the_registry(self, monkeypatch):
        _adapters(monkeypatch, ("Basic Display", "10.0"), (STRIX, BAD))
        gpu = gpu_driver_from_system_info(_info(), local=True)
        assert (gpu.driver_version, gpu.driver_source) == (BAD, "windows-registry")

    @pytest.mark.parametrize("platform", ["linux", "darwin"])
    def test_local_windows_report_on_another_os_reads_no_registry(
        self, monkeypatch, platform
    ):
        # A local endpoint can still report the OS on the other side of a VM.
        _adapters(monkeypatch, platform=platform)
        monkeypatch.setattr(
            gpu_drivers,
            "windows_display_adapters",
            lambda: pytest.fail("read the registry on a non-Windows host"),
        )
        gpu = gpu_driver_from_system_info(_info(), local=True)
        assert gpu.os == "windows"
        assert gpu.driver_version is None and gpu.driver_source is None

    def test_a_remote_server_is_never_guessed(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        gpu = gpu_driver_from_system_info(_info(), local=False)
        assert gpu.driver_version is None and matching_issues(gpu) == []

    def test_linux_server_reads_no_registry_and_flags_nothing(self, monkeypatch):
        _adapters(monkeypatch, platform="linux")
        monkeypatch.setattr(
            "gaia.llm.gpu_drivers.windows_display_adapters",
            lambda: pytest.fail("read the registry for a Linux server"),
        )
        gpu = gpu_driver_from_system_info(
            _info(driver=BAD, os_version="Linux 6.17 Ubuntu"), local=True
        )
        assert gpu.os == "linux" and matching_issues(gpu) == []

    def test_no_gpu_reported(self):
        assert gpu_driver_from_system_info({"devices": {}}, local=True) is None

    def test_override_replaces_the_detected_version(self, monkeypatch):
        monkeypatch.setenv(DRIVER_OVERRIDE_ENV, BAD)
        gpu = gpu_driver_from_system_info(_info(driver=GOOD), local=True)
        assert gpu.driver_source == DRIVER_OVERRIDE_ENV and matching_issues(gpu)
        assert DRIVER_OVERRIDE_ENV in gpu.describe()

    def test_a_malformed_override_raises(self, monkeypatch):
        monkeypatch.setenv(DRIVER_OVERRIDE_ENV, "latest")
        with pytest.raises(DriverVersionError, match=DRIVER_OVERRIDE_ENV):
            gpu_driver_from_system_info(_info(), local=True)


class TestCoopmatEnv:
    def test_auto_turns_coopmat_off_on_a_flagged_driver(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        assert coopmat_env(None, {}) == {COOPMAT_ENV: "1"}

    def test_auto_leaves_a_good_driver_alone(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, GOOD))
        assert coopmat_env(None, {}) == {}

    def test_off_and_on_override_the_table(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, GOOD))
        assert coopmat_env("off", {}) == {COOPMAT_ENV: "1"}
        _adapters(monkeypatch, (STRIX, BAD))
        assert coopmat_env("on", {}) == {}

    def test_an_exported_value_wins(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        assert coopmat_env("off", {COOPMAT_ENV: "0"}) == {}

    def test_off_windows_auto_adds_nothing(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD), platform="linux")
        assert coopmat_env(None, {}) == {}


class TestReport:
    def test_flagged_and_worked_around_on_gaias_server(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        report = build_driver_report(_info(), None, gaia_server=True, environ={})
        data = report.to_json()
        assert data["problem"]["id"] == "strix-halo-vulkan-coopmat"
        assert data["problem"]["known_good_driver"] == GOOD
        assert data["workaround_in_effect"] is True
        assert BAD in data["summary"]

    def test_coopmat_kept_on_is_not_worked_around(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        report = build_driver_report(_info(), "on", gaia_server=True, environ={})
        assert report.issues and not report.workaround_in_effect

    def test_the_running_servers_recorded_state_wins(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        report = build_driver_report(
            _info(), None, gaia_server=True, running_coopmat_off=False, environ={}
        )
        assert not report.workaround_in_effect

    def test_a_server_gaia_does_not_run_is_never_worked_around(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, BAD))
        report = build_driver_report(
            _info(driver=BAD),
            "off",
            gaia_server=False,
            server_url="http://127.0.0.1:13305",
            environ={},
        )
        assert report.issues and not report.workaround_in_effect

    def test_without_system_info_the_registry_stands_in(self, monkeypatch):
        _adapters(monkeypatch, ("Basic Display", "1.0"), (STRIX, BAD))
        report = build_driver_report(None, None, gaia_server=True, environ={})
        assert report.gpu.name == STRIX and report.issues

    def test_unknown_driver_reports_unknown_and_flags_nothing(self, monkeypatch):
        _adapters(monkeypatch, (STRIX, ""))
        report = build_driver_report(_info(), None, gaia_server=True, environ={})
        assert report.to_json()["problem"] is None
        assert "unknown" in report.summary()


class TestConfigKey:
    @pytest.mark.parametrize(
        "value, stored",
        [("off", "off"), ("ON", "on"), ("auto", None), ("default", None), ("", None)],
    )
    def test_set(self, value, stored):
        config = GaiaConfig()
        config.set("vulkan_coopmat", value)
        assert config.vulkan_coopmat == stored

    def test_set_refuses_other_words(self):
        with pytest.raises(GaiaConfigError, match="vulkan_coopmat"):
            GaiaConfig().set("vulkan_coopmat", "maybe")

    def test_save_and_load(self, tmp_path):
        path = tmp_path / "config.json"
        GaiaConfig.save_key("vulkan_coopmat", "off", path)
        assert GaiaConfig.load(path).vulkan_coopmat == "off"

    def test_a_bad_value_on_disk_raises(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text('{"vulkan_coopmat": "sometimes"}', encoding="utf-8")
        with pytest.raises(GaiaConfigError, match="vulkan_coopmat"):
            GaiaConfig.load(path)


class _FakeEmbedded:
    def __init__(self, running=True, off=False):
        self.calls = []
        self.start_options = None
        self._status = SimpleNamespace(
            running=running,
            coopmat_disabled=off,
            port=1234,
            owner_pid=None,
            owner_started=None,
        )

    def status(self):
        return self._status

    def stop(self, allow_live_owner=False):
        if self._status.owner_pid is not None and not allow_live_owner:
            from gaia.llm.lemonade_embedded import EmbeddedLemonadeOwnedElsewhere

            raise EmbeddedLemonadeOwnedElsewhere("owned by a live daemon")
        self.calls.append("stop")

    def start(self, **kwargs):
        self.start_options = kwargs
        self.calls.append(("start", kwargs["port"]))


class TestApply:
    @pytest.fixture
    def embedded(self, monkeypatch):
        fake = _FakeEmbedded()
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade", lambda *a, **k: fake
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.configured_lemonade_url", lambda: None
        )
        return fake

    def test_restarts_when_the_setting_changed(self, embedded, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.vulkan_workarounds", lambda: {COOPMAT_ENV: "1"}
        )
        assert gpu_drivers.apply_vulkan_coopmat() is True
        assert embedded.calls == ["stop", ("start", 1234)]

    @pytest.mark.parametrize("was_off", [False, True])
    def test_restart_hands_the_server_back_to_its_daemon(
        self, embedded, monkeypatch, was_off
    ):
        monkeypatch.delenv(COOPMAT_ENV, raising=False)
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.vulkan_workarounds",
            lambda: {} if was_off else {COOPMAT_ENV: "1"},
        )
        embedded._status.coopmat_disabled = was_off
        embedded._status.owner_pid = 12345
        embedded._status.owner_started = 1724000000.5

        assert gpu_drivers.apply_vulkan_coopmat() is True
        assert embedded.calls == ["stop", ("start", 1234)]
        assert embedded.start_options == {
            "port": 1234,
            "install_if_missing": False,
            "owner_pid": 12345,
            "owner_started": 1724000000.5,
        }

    def test_leaves_a_server_already_matching(self, embedded, monkeypatch):
        monkeypatch.setattr("gaia.llm.lemonade_embedded.vulkan_workarounds", dict)
        assert gpu_drivers.apply_vulkan_coopmat() is False
        assert embedded.calls == []

    def test_leaves_a_stopped_server(self, embedded, monkeypatch):
        embedded._status.running = False
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.vulkan_workarounds", lambda: {COOPMAT_ENV: "1"}
        )
        assert gpu_drivers.apply_vulkan_coopmat() is False

    def test_never_touches_a_server_gaia_does_not_run(self, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.configured_lemonade_url",
            lambda: "http://127.0.0.1:9",
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade",
            lambda *a, **k: pytest.fail("touched GAIA's server"),
        )
        assert gpu_drivers.apply_vulkan_coopmat() is False


class TestEmbeddedStart:
    def test_vulkan_workarounds_reads_the_setting(self, monkeypatch, tmp_path):
        from gaia.llm.lemonade_embedded import vulkan_workarounds

        _adapters(monkeypatch, (STRIX, GOOD))
        monkeypatch.setattr(gpu_drivers, "load_vulkan_coopmat", lambda: "off")
        assert vulkan_workarounds() == {COOPMAT_ENV: "1"}

    def test_a_corrupt_config_stops_the_start_loudly(self, monkeypatch):
        from gaia.llm.lemonade_embedded import (
            EmbeddedLemonadeError,
            vulkan_workarounds,
        )

        def broken():
            raise GaiaConfigError("config.json is not JSON")

        monkeypatch.setattr(gpu_drivers, "load_vulkan_coopmat", broken)
        with pytest.raises(EmbeddedLemonadeError, match="vulkan_coopmat"):
            vulkan_workarounds()


class TestCurrentReport:
    @pytest.fixture(autouse=True)
    def own_server(self, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.configured_lemonade_url", lambda: None
        )
        monkeypatch.setattr(gpu_drivers, "load_vulkan_coopmat", lambda: "on")
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.status",
            lambda self: pytest.fail("probed the server on a status poll"),
        )

    @pytest.mark.parametrize(
        "state, off",
        [
            ({"port": 1, "coopmat_disabled": True}, True),
            ({"port": 1, "coopmat_disabled": False}, False),
            # Stopped, or started by a GAIA that didn't record it: the setting decides.
            ({"port": 1}, False),
            (None, False),
        ],
    )
    def test_reads_the_record_and_never_probes(self, monkeypatch, state, off):
        monkeypatch.setattr(
            "gaia.llm.lemonade_client._read_embedded_lemonade_state", lambda: state
        )
        assert gpu_drivers.current_driver_report(_info()).coopmat_off is off


class TestInitCheck:
    def test_a_slow_lemonade_is_asked_for_hardware_facts_only(self, monkeypatch):
        """Offline, a full /system-info read takes Lemonade a minute."""
        from gaia.installer import init_command

        seen = []
        monkeypatch.setattr(gpu_drivers, "current_driver_report", seen.append)
        client = SimpleNamespace(get_hardware_info=lambda first_wait: {"devices": {}})
        init_command.gpu_driver_report(client)
        assert seen == [{"devices": {}}]

    def test_every_check_answer_carries_the_gpu_driver(self, monkeypatch):
        from gaia.installer import init_command

        _adapters(monkeypatch, (STRIX, BAD))
        monkeypatch.setattr(
            init_command,
            "_check_setup_status",
            lambda *a, **k: init_command.SetupStatus(ready=False, reasons=["x"]),
        )
        monkeypatch.setattr(gpu_drivers, "load_vulkan_coopmat", lambda: None)
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.configured_lemonade_url",
            lambda: "http://127.0.0.1:9",
        )
        data = init_command.check_setup_status().to_json()
        assert data["gpu_driver"]["gpu"]["name"] == STRIX
        assert data["gpu_driver"]["problem"]["id"] == "strix-halo-vulkan-coopmat"
        # A server GAIA does not run gets no workaround.
        assert data["gpu_driver"]["workaround_in_effect"] is False

    def test_vulkan_coopmat_flag_is_validated(self):
        from gaia.installer.init_command import InitCommand

        with pytest.raises(ValueError, match="vulkan-coopmat"):
            InitCommand(vulkan_coopmat="sometimes")


class _Printer:
    """The InitCommand output methods _check_gpu_driver uses."""

    def __init__(self, yes=False, flag=None, answer=True):
        self.lines = []
        self.yes = yes
        self.verbose = False
        self.vulkan_coopmat = flag
        self.saved = []
        self.asked = []
        self._answer = answer

    def _print(self, m):
        self.lines.append(m)

    _print_warning = _print_success = _print

    def _prompt_yes_no(self, prompt, default=True):
        self.asked.append(prompt)
        return self._answer

    def _save_vulkan_coopmat(self, value):
        self.saved.append(value)


class TestInitRun:
    @pytest.fixture
    def run(self, monkeypatch):
        from gaia.installer import init_command

        def go(report, printer, tty=True):
            monkeypatch.setattr(gpu_drivers, "apply_vulkan_coopmat", lambda: False)
            monkeypatch.setattr(init_command, "gpu_driver_report", lambda c: report)
            monkeypatch.setattr(init_command, "stdin_is_tty", lambda: tty)
            monkeypatch.setattr(
                "gaia.llm.lemonade_client.LemonadeClient", lambda **k: None
            )
            init_command.InitCommand._check_gpu_driver(printer)
            return "\n".join(printer.lines)

        return go

    def _report(self, monkeypatch, setting, gaia_server=True):
        _adapters(monkeypatch, (STRIX, BAD))
        return build_driver_report(
            _info(), setting, gaia_server=gaia_server, environ={}
        )

    def test_a_good_driver_is_one_line(self, monkeypatch, run):
        _adapters(monkeypatch, (STRIX, GOOD))
        report = build_driver_report(_info(), None, gaia_server=True, environ={})
        out = run(report, _Printer())
        assert out == f"   GPU: {STRIX}, driver {GOOD}"

    def test_worked_around_names_gpu_driver_and_fix_without_asking(
        self, monkeypatch, run
    ):
        printer = _Printer()
        out = run(self._report(monkeypatch, None), printer)
        assert STRIX in out and BAD in out and GOOD in out
        assert printer.asked == [] and printer.saved == []

    def test_coopmat_kept_on_offers_the_workaround(self, monkeypatch, run):
        printer = _Printer()
        run(self._report(monkeypatch, "on"), printer)
        assert printer.asked and printer.saved == ["off"]

    def test_declining_keeps_the_setting(self, monkeypatch, run):
        printer = _Printer(answer=False)
        run(self._report(monkeypatch, "on"), printer)
        assert printer.saved == []

    @pytest.mark.parametrize("yes, tty", [(True, True), (False, False)])
    def test_unattended_never_overrides_the_users_on(self, monkeypatch, run, yes, tty):
        printer = _Printer(yes=yes)
        out = run(self._report(monkeypatch, "on"), printer, tty=tty)
        assert printer.asked == [] and printer.saved == []
        assert "may crash" in out

    def test_a_users_own_server_is_told_the_variable(self, monkeypatch, run):
        printer = _Printer()
        out = run(self._report(monkeypatch, "off", gaia_server=False), printer)
        assert f"{COOPMAT_ENV}=1" in out and printer.asked == []


class TestApi:
    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        from gaia.ui.server import create_app

        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.setenv("GAIA_CONFIG_FILE", str(tmp_path / "config.json"))
        # TestClient is not the local PC; the refusal has its own test.
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        return TestClient(
            create_app(db_path=":memory:"),
            base_url="http://127.0.0.1",
            headers={"X-Gaia-UI": "1"},
        )

    def test_status_carries_the_driver_report(self, monkeypatch):
        from gaia.ui.routers.system import _gpu_driver_status

        _adapters(monkeypatch, (STRIX, BAD))
        monkeypatch.setattr(
            gpu_drivers,
            "current_driver_report",
            lambda info: build_driver_report(info, None, gaia_server=True, environ={}),
        )
        status = _gpu_driver_status(_info())
        assert status.problem.known_good_driver == GOOD
        assert status.workaround_in_effect is True

    def test_status_skips_the_check_on_a_bad_override(self, monkeypatch):
        from gaia.ui.routers.system import _gpu_driver_status

        monkeypatch.setenv(DRIVER_OVERRIDE_ENV, "nope")
        monkeypatch.setattr(gpu_drivers, "load_vulkan_coopmat", lambda: None)
        assert _gpu_driver_status(_info()) is None

    def test_settings_saves_and_applies_vulkan_coopmat(self, client, monkeypatch):
        applied = []
        monkeypatch.setattr(
            gpu_drivers, "apply_vulkan_coopmat", lambda: applied.append(1) or True
        )
        r = client.put("/api/settings", json={"vulkan_coopmat": "off"})
        assert r.status_code == 200, r.text
        assert GaiaConfig.load().vulkan_coopmat == "off" and applied
        r = client.put("/api/settings", json={"vulkan_coopmat": "auto"})
        assert r.status_code == 200 and GaiaConfig.load().vulkan_coopmat is None

    def test_settings_refuses_a_request_from_another_device(self, client, monkeypatch):
        from fastapi import HTTPException

        def refuse(_request):
            raise HTTPException(status_code=403, detail="not this PC")

        monkeypatch.setattr("gaia.ui.routers.system.security.require_local_pc", refuse)
        monkeypatch.setattr(
            gpu_drivers, "apply_vulkan_coopmat", lambda: pytest.fail("applied")
        )
        r = client.put("/api/settings", json={"vulkan_coopmat": "off"})
        assert r.status_code == 403 and GaiaConfig.load().vulkan_coopmat is None

    def test_settings_refuses_other_values(self, client):
        r = client.put("/api/settings", json={"vulkan_coopmat": "maybe"})
        assert r.status_code == 422
