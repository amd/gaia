# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live CPU, memory, GPU, NPU, disk and network usage for the chat's resource strip."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import resource_monitor
from ..security import require_ui_header

router = APIRouter(tags=["system"])

_HISTORY = "Percent per sample, oldest first, one per interval_ms."


class CpuUsage(BaseModel):
    percent: float
    ghz: Optional[float] = Field(
        description="Current clock speed, when the OS reports it."
    )
    history: List[float] = Field(description=_HISTORY)
    cores: List[float] = Field(
        default_factory=list,
        description="Percent per logical core, in the OS's order.",
    )
    core_groups: List["CoreGroup"] = Field(
        default_factory=list,
        description="Kinds of core in the order of `cores`; empty when all are alike.",
    )


class CoreGroup(BaseModel):
    name: str = Field(description='The kind as the OS names it, such as "Performance".')
    count: int


class MemoryUsage(BaseModel):
    used_bytes: int
    total_bytes: int
    percent: float
    history: List[float] = Field(description=_HISTORY)
    swap_used_bytes: Optional[int] = None
    swap_total_bytes: Optional[int] = Field(
        default=None, description="0 when the PC has no swap or page file."
    )
    pressure: Optional[Literal["normal", "warning", "critical"]] = Field(
        default=None, description="macOS's memory pressure; null on other systems."
    )


class ProcessGroup(BaseModel):
    role: Literal["app", "backend", "agent", "tools", "model_server", "model_runtime"]
    names: List[str] = Field(description="The process names in the group.")
    count: int
    cpu_percent: float = Field(description="Share of the whole CPU.")
    memory_bytes: int = Field(
        description="Resident memory, added up; memory held on a GPU or NPU may not be in it."
    )


class GaiaUsage(BaseModel):
    cpu_percent: float
    memory_bytes: int
    cpu_history: List[float] = Field(
        description="Percent per sample that could be read, oldest first."
    )
    unreadable: int = Field(
        default=0,
        description="GAIA processes this account may not measure, left out of the totals.",
    )
    groups: List[ProcessGroup]


class DeviceUsage(BaseModel):
    id: str
    name: str
    kind: Literal["gpu", "npu"]
    percent: float = Field(description="Load of the device's busiest engine.")
    memory_used_bytes: Optional[int] = Field(
        description="Dedicated plus shared memory in use, when the OS reports it."
    )
    memory_shared: bool = Field(
        default=False,
        description="The memory in use is part of system memory (Apple silicon).",
    )
    history: List[float] = Field(description=_HISTORY)


class NetworkUsage(BaseModel):
    id: str
    name: str = Field(description='The connection\'s name, such as "Ethernet 3".')
    description: str = Field(description="The adapter's hardware name.")
    kind: Literal["ethernet", "wifi", "network"]
    send_bps: int = Field(description="Bits per second sent.")
    recv_bps: int = Field(description="Bits per second received.")
    send_history: List[int] = Field(description="Bits per second, oldest first.")
    recv_history: List[int] = Field(description="Bits per second, oldest first.")


class DiskUsage(BaseModel):
    read_bytes_per_s: int = Field(
        description="Bytes per second read, all physical disks."
    )
    write_bytes_per_s: int = Field(
        description="Bytes per second written, all physical disks."
    )
    read_history: List[int] = Field(description="Bytes per second, oldest first.")
    write_history: List[int] = Field(description="Bytes per second, oldest first.")


class ResourceUsage(BaseModel):
    interval_ms: int
    ready: bool = Field(description="False until the first sample is in.")
    cpu: Optional[CpuUsage] = None
    memory: Optional[MemoryUsage] = None
    devices: List[DeviceUsage] = Field(default_factory=list)
    networks: List[NetworkUsage] = Field(default_factory=list)
    thermal: Optional[Literal["nominal", "fair", "serious", "critical"]] = Field(
        default=None, description="macOS's thermal state; null on other systems."
    )
    gaia: Optional[GaiaUsage] = Field(
        default=None, description="GAIA's own processes, grouped by what they do."
    )
    detail_errors: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Why a detail can't be read, keyed by cores, core_groups, swap, "
            "pressure, thermal or gaia."
        ),
    )
    disk: Optional[DiskUsage] = None
    disk_error: Optional[str] = Field(
        default=None,
        description="Why disk activity can't be read, when CPU and memory still can.",
    )
    devices_error: Optional[str] = Field(
        default=None,
        description="Why GPUs and NPUs can't be read, when CPU and memory still can.",
    )
    networks_error: Optional[str] = Field(
        default=None,
        description="Why network adapters can't be read, when CPU and memory still can.",
    )
    npus_error: Optional[str] = Field(
        default=None,
        description="Why NPUs can't be read when they're read apart from GPUs (Linux).",
    )


# Reads this PC's hardware load, so a cross-site GET must not reach it.
@router.get(
    "/api/system/resources",
    response_model=ResourceUsage,
    dependencies=[Depends(require_ui_header)],
)
def get_resources() -> ResourceUsage:
    """Latest usage plus about a minute of history, sampled once a second."""
    try:
        return ResourceUsage(**resource_monitor.get_sampler().snapshot())
    except resource_monitor.ResourceProbeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
