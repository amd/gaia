# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GPU drivers known to break local models, and GAIA's answer to each.

:data:`KNOWN_DRIVER_ISSUES` is the one table the embedded Lemonade start,
``gaia init``, ``gaia diagnostics``, the Agent UI and the TUI all read, so they
cannot disagree about which drivers are bad. Each row is a driver that was
measured failing; nothing is listed on suspicion.

The driver version comes from Lemonade's ``driver_version`` on the GPU entry
when it reports one, else, for a server on this Windows PC, from the display
adapter's registry key. A remote server's driver is never guessed. A version
that is absent or unreadable is reported as unknown and flags nothing.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from gaia.logger import get_logger

log = get_logger(__name__)

#: llama.cpp's Vulkan switch: set to any value, it skips the cooperative-matrix kernels.
COOPMAT_ENV = "GGML_VK_DISABLE_COOPMAT"

#: Replaces the detected driver version, so the warning can be tested without
#: installing an old driver. Named in every report while set.
DRIVER_OVERRIDE_ENV = "GAIA_GPU_DRIVER_VERSION"

#: Where AMD publishes its graphics driver (AMD Software: Adrenalin Edition).
AMD_DRIVER_DOWNLOAD_URL = "https://www.amd.com/en/support/download/drivers.html"

#: Values of the ``vulkan_coopmat`` config key; ``None`` (unset) is automatic.
VULKAN_COOPMAT_CHOICES = ("on", "off")


class DriverVersionError(ValueError):
    """A driver version is not dotted numbers (``32.0.12078.30``)."""


def parse_driver_version(text: Any) -> Tuple[int, ...]:
    """``"32.0.12078.30"`` -> ``(32, 0, 12078, 30)``; raises on anything else."""
    raw = str(text).strip() if text is not None else ""
    parts = raw.split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts):
        raise DriverVersionError(
            f"driver version {text!r} is not dotted numbers like 32.0.12078.30"
        )
    return tuple(int(p) for p in parts)


def _padded(a: Tuple[int, ...], b: Tuple[int, ...]) -> Tuple[tuple, tuple]:
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)), b + (0,) * (width - len(b))


@dataclass(frozen=True)
class KnownDriverIssue:
    """One row of :data:`KNOWN_DRIVER_ISSUES`."""

    id: str
    #: Matched against the GPU name Lemonade or Windows reports.
    gpu_pattern: "re.Pattern[str]"
    #: ``"windows"`` or ``"linux"``: the OS the GPU's driver runs on.
    os: str
    #: The newest driver measured failing; it and every older one match.
    last_bad_driver: str
    #: A driver measured working, named in the advice to update.
    known_good_driver: str
    symptom: str
    #: Turning Vulkan cooperative matrix off avoids it.
    coopmat_workaround: bool

    def affects(self, gpu_name: str, os_name: Optional[str], version: str) -> bool:
        """Whether this row matches; raises DriverVersionError on a bad version."""
        if os_name != self.os or not self.gpu_pattern.search(gpu_name or ""):
            return False
        found, last_bad = _padded(
            parse_driver_version(version), parse_driver_version(self.last_bad_driver)
        )
        return found <= last_bad


KNOWN_DRIVER_ISSUES: Tuple[KnownDriverIssue, ...] = (
    # Measured on a Radeon 8060S: 32.0.12078.30 crashed Qwen3.6 on its first
    # token and slowed Gemma 4; 32.0.31016.2 and 32.0.31041.1004 ran both.
    KnownDriverIssue(
        id="strix-halo-vulkan-coopmat",
        gpu_pattern=re.compile(r"Radeon\(TM\) 80[4-6]0S", re.IGNORECASE),
        os="windows",
        last_bad_driver="32.0.12078.30",
        known_good_driver="32.0.31041.1004",
        symptom=(
            "local models can crash on their first reply or run slowly on "
            "the GPU's fast math path"
        ),
        coopmat_workaround=True,
    ),
)


@dataclass(frozen=True)
class GpuDriver:
    """A GPU and its driver, as far as known."""

    name: str
    #: The raw version, or ``None`` when nothing reported one.
    driver_version: Optional[str]
    #: ``"lemonade"``, ``"windows-registry"``, :data:`DRIVER_OVERRIDE_ENV` or None.
    driver_source: Optional[str]
    #: ``"windows"``, ``"linux"``, ``"macos"``, ``"other"``, or None when unknown.
    os: Optional[str]

    @property
    def readable(self) -> bool:
        if self.driver_version is None:
            return False
        try:
            parse_driver_version(self.driver_version)
        except DriverVersionError:
            return False
        return True

    def describe(self) -> str:
        """``"AMD Radeon(TM) 8060S Graphics, driver 32.0.12078.30"``."""
        if self.driver_version is None:
            return f"{self.name}, driver version unknown"
        if not self.readable:
            return f"{self.name}, driver version {self.driver_version!r} unreadable"
        if self.driver_source == DRIVER_OVERRIDE_ENV:
            return (
                f"{self.name}, driver {self.driver_version} "
                f"(set by {DRIVER_OVERRIDE_ENV}, for testing)"
            )
        return f"{self.name}, driver {self.driver_version}"

    def to_json(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "driver_version": self.driver_version,
            "driver_source": self.driver_source,
            "driver_readable": self.readable,
            "os": self.os,
        }


def matching_issues(gpu: Optional[GpuDriver]) -> List[KnownDriverIssue]:
    """The rows *gpu* hits; an unknown or unreadable version hits none."""
    if gpu is None or not gpu.readable:
        return []
    assert gpu.driver_version is not None
    return [
        issue
        for issue in KNOWN_DRIVER_ISSUES
        if issue.affects(gpu.name, gpu.os, gpu.driver_version)
    ]


def _override(name: str) -> Optional[str]:
    value = os.environ.get(DRIVER_OVERRIDE_ENV, "").strip()
    if not value:
        return None
    try:
        parse_driver_version(value)
    except DriverVersionError as e:
        raise DriverVersionError(
            f"{DRIVER_OVERRIDE_ENV}={value!r} is not a driver version ({e}). "
            "Set it like 32.0.12078.30, or unset it."
        ) from e
    log.warning(
        "%s=%s replaces the detected driver of %s (testing only)",
        DRIVER_OVERRIDE_ENV,
        value,
        name,
    )
    return value


def _this_os() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux" if sys.platform.startswith("linux") else "other"


def windows_display_adapters() -> List[Tuple[str, str]]:
    """``(DriverDesc, DriverVersion)`` of every display adapter Windows records."""
    from gaia.llm.display_adapters import iter_display_adapters

    return [
        (
            str(values["DriverDesc"]),
            str(values["DriverVersion"]) if "DriverVersion" in values else "",
        )
        for values in iter_display_adapters("DriverVersion")
    ]


def local_gpu_drivers() -> List[GpuDriver]:
    """Every display adapter on this PC with its driver; empty off Windows."""
    if sys.platform != "win32":
        return []
    drivers = []
    for name, version in windows_display_adapters():
        override = _override(name)
        drivers.append(
            GpuDriver(
                name=name,
                driver_version=override or version.strip() or None,
                driver_source=(
                    DRIVER_OVERRIDE_ENV
                    if override
                    else "windows-registry" if version.strip() else None
                ),
                os="windows",
            )
        )
    return drivers


def _server_os(info: Mapping[str, Any], local: bool) -> Optional[str]:
    reported = str(info.get("OS Version") or "").lower()
    if reported:
        if "windows" in reported:
            return "windows"
        if "mac" in reported or "darwin" in reported:
            return "macos"
        return "linux" if "linux" in reported or "ubuntu" in reported else "other"
    return _this_os() if local else None


def gpu_driver_from_system_info(
    info: Mapping[str, Any], *, local: bool
) -> Optional[GpuDriver]:
    """The GPU the UI names and its driver, from a ``/system-info`` body.

    ``None`` when no available GPU is reported. *local* says the server runs on
    this PC, the only case its registry may be read.
    """
    from gaia.llm.lemonade_manager import primary_gpu_entry

    if not isinstance(info, Mapping):
        return None
    entry = primary_gpu_entry(info.get("devices") or {})
    name = str((entry or {}).get("name") or "").strip()
    if not name:
        return None
    os_name = _server_os(info, local)
    override = _override(name)
    if override:
        return GpuDriver(name, override, DRIVER_OVERRIDE_ENV, os_name)
    version = str(entry.get("driver_version") or "").strip() or None
    source = "lemonade" if version else None
    # A loopback endpoint can forward a Windows server from another OS.
    if version is None and local and os_name == "windows" and sys.platform == "win32":
        for adapter_name, adapter_version in windows_display_adapters():
            if adapter_name == name and adapter_version.strip():
                version, source = adapter_version.strip(), "windows-registry"
                break
    return GpuDriver(name, version, source, os_name)


def coopmat_env(setting: Optional[str], environ: Mapping[str, str]) -> Dict[str, str]:
    """What GAIA adds to its own Lemonade's environment for Vulkan coopmat.

    A :data:`COOPMAT_ENV` the user exported wins. ``"off"`` turns coopmat off,
    ``"on"`` leaves it on, and unset turns it off only on a GPU and driver a
    row of :data:`KNOWN_DRIVER_ISSUES` fixes that way.
    """
    if COOPMAT_ENV in environ or setting == "on":
        return {}
    if setting == "off":
        return {COOPMAT_ENV: "1"}
    for gpu in local_gpu_drivers():
        if any(i.coopmat_workaround for i in matching_issues(gpu)):
            return {COOPMAT_ENV: "1"}
    return {}


def load_vulkan_coopmat() -> Optional[str]:
    """``vulkan_coopmat`` from the GAIA config; a corrupt file raises."""
    from gaia.config import GaiaConfig

    return GaiaConfig.load().vulkan_coopmat


@dataclass(frozen=True)
class DriverReport:
    """The GPU-driver status every surface shows."""

    gpu: Optional[GpuDriver]
    issues: Tuple[KnownDriverIssue, ...]
    #: ``vulkan_coopmat`` from the config; None is automatic.
    vulkan_coopmat: Optional[str]
    #: GAIA runs the Lemonade Server, so ``vulkan_coopmat`` reaches it.
    gaia_server: bool
    #: GAIA's server runs (or will next start) with coopmat off.
    coopmat_off: bool

    @property
    def workaround_in_effect(self) -> bool:
        return (
            self.gaia_server
            and self.coopmat_off
            and all(i.coopmat_workaround for i in self.issues)
        )

    def summary(self) -> str:
        """One line for the CLI and diagnostics."""
        if self.gpu is None:
            return "GPU: none reported"
        line = f"GPU: {self.gpu.describe()}"
        if not self.issues:
            return line
        line += f". Known driver problem: {self.issues[0].symptom}"
        if self.workaround_in_effect:
            return line + (
                ". GAIA runs its model server with a slower, safe GPU setting "
                "(Vulkan cooperative matrix off) until the driver is updated."
            )
        return line + "."

    def to_json(self) -> Dict[str, Any]:
        issue = self.issues[0] if self.issues else None
        return {
            "gpu": self.gpu.to_json() if self.gpu else None,
            "summary": self.summary(),
            "problem": (
                {
                    "id": issue.id,
                    "symptom": issue.symptom,
                    "known_good_driver": issue.known_good_driver,
                    "coopmat_workaround": issue.coopmat_workaround,
                    "download_url": AMD_DRIVER_DOWNLOAD_URL,
                }
                if issue
                else None
            ),
            "vulkan_coopmat": self.vulkan_coopmat,
            "gaia_server": self.gaia_server,
            "coopmat_off": self.coopmat_off,
            "workaround_in_effect": self.workaround_in_effect,
        }


def _is_loopback(url: Optional[str]) -> bool:
    from urllib.parse import urlparse

    if not url:
        return True
    return urlparse(url).hostname in ("localhost", "127.0.0.1", "::1")


def build_driver_report(
    system_info: Optional[Mapping[str, Any]],
    vulkan_coopmat: Optional[str],
    *,
    gaia_server: bool,
    server_url: Optional[str] = None,
    running_coopmat_off: Optional[bool] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> DriverReport:
    """The :class:`DriverReport` for the server GAIA uses.

    *system_info* is Lemonade's ``/system-info`` body, or None when it could
    not be read; this PC's registry then stands in for GAIA's own server.
    *running_coopmat_off* is what GAIA's running server was started with, when
    known; otherwise what its next start would use is reported.
    """
    environ = os.environ if environ is None else environ
    local = gaia_server or _is_loopback(server_url)
    gpu = (
        gpu_driver_from_system_info(system_info, local=local)
        if system_info is not None
        else None
    )
    if gpu is None and system_info is None and local:
        gpu = _primary_local_driver(local_gpu_drivers())
    issues = tuple(matching_issues(gpu))
    if not gaia_server:
        off = False
    elif running_coopmat_off is not None:
        off = running_coopmat_off
    else:
        off = COOPMAT_ENV in environ or bool(coopmat_env(vulkan_coopmat, environ))
    return DriverReport(
        gpu=gpu,
        issues=issues,
        vulkan_coopmat=vulkan_coopmat,
        gaia_server=gaia_server,
        coopmat_off=off,
    )


def _primary_local_driver(drivers: Iterable[GpuDriver]) -> Optional[GpuDriver]:
    """The flagged adapter if any, else the first AMD one, else the first."""
    drivers = list(drivers)
    for gpu in drivers:
        if matching_issues(gpu):
            return gpu
    amd = [g for g in drivers if "radeon" in g.name.lower() or "amd" in g.name.lower()]
    return (amd or drivers or [None])[0]


def current_driver_report(system_info: Optional[Mapping[str, Any]]) -> DriverReport:
    """:func:`build_driver_report` for this install's server and config."""
    from gaia.llm.lemonade_client import (
        _read_embedded_lemonade_state,
        configured_lemonade_url,
    )

    server_url = configured_lemonade_url()
    running_off = None
    if server_url is None:
        # The record only: EmbeddedLemonade.status() waits on a busy server.
        running_off = (_read_embedded_lemonade_state() or {}).get("coopmat_disabled")
    return build_driver_report(
        system_info,
        load_vulkan_coopmat(),
        gaia_server=server_url is None,
        server_url=server_url,
        running_coopmat_off=running_off,
    )


def apply_vulkan_coopmat() -> bool:
    """Restart GAIA's running server if its coopmat state differs from the setting.

    Returns True when it restarted. A stopped server, or one GAIA does not run,
    is left alone: the next start reads the setting.
    """
    from gaia.llm.lemonade_client import configured_lemonade_url
    from gaia.llm.lemonade_embedded import EmbeddedLemonade, vulkan_workarounds

    if configured_lemonade_url() is not None:
        return False
    embedded = EmbeddedLemonade()
    status = embedded.status()
    if not status.running:
        return False
    wanted = COOPMAT_ENV in os.environ or bool(vulkan_workarounds())
    if bool(status.coopmat_disabled) == wanted:
        return False
    log.info(
        "Restarting GAIA's Lemonade Server with Vulkan cooperative matrix %s",
        "off" if wanted else "on",
    )
    # This restart hands the server straight back to the same daemon below.
    embedded.stop(allow_live_owner=True)
    embedded.start(
        port=status.port,
        install_if_missing=False,
        owner_pid=status.owner_pid,
        owner_started=status.owner_started,
    )
    return True
