// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows

package catalog

import (
	"errors"
	"unsafe"

	"golang.org/x/sys/windows"

	"github.com/amd/gaia/tui/internal/control"
)

// memoryStatusEx is Win32's MEMORYSTATUSEX.
type memoryStatusEx struct {
	length               uint32
	memoryLoad           uint32
	totalPhys            uint64
	availPhys            uint64
	totalPageFile        uint64
	availPageFile        uint64
	totalVirtual         uint64
	availVirtual         uint64
	availExtendedVirtual uint64
}

var (
	kernel32                               = windows.NewLazySystemDLL("kernel32.dll")
	procGlobalMemoryStatusEx               = kernel32.NewProc("GlobalMemoryStatusEx")
	procGetPhysicallyInstalledSystemMemory = kernel32.NewProc("GetPhysicallyInstalledSystemMemory")
)

// smbiosRAMBytes is the RAM the firmware says is fitted, GPU carve-out included.
var smbiosRAMBytes = func() (uint64, error) {
	if err := procGetPhysicallyInstalledSystemMemory.Find(); err != nil {
		return 0, err
	}
	var kb uint64
	if ok, _, err := procGetPhysicallyInstalledSystemMemory.Call(uintptr(unsafe.Pointer(&kb))); ok == 0 {
		return 0, err
	}
	if kb == 0 {
		return 0, errors.New("GetPhysicallyInstalledSystemMemory reported 0 KB")
	}
	return kb * 1024, nil
}

// totalPhysBytes is ullTotalPhys: the RAM Windows can use, without the GPU carve-out.
var totalPhysBytes = func() (uint64, error) {
	status := memoryStatusEx{}
	status.length = uint32(unsafe.Sizeof(status))
	if ok, _, err := procGlobalMemoryStatusEx.Call(uintptr(unsafe.Pointer(&status))); ok == 0 {
		return 0, err
	}
	return status.totalPhys, nil
}

// installedRAMBytes is the fitted RAM; ullTotalPhys reads a 128 GB PC that
// gives its GPU 96 GB as 32, so it is only what is left when SMBIOS has no answer.
func installedRAMBytes() (uint64, error) {
	fitted, err := smbiosRAMBytes()
	if err == nil {
		return fitted, nil
	}
	usable, physErr := totalPhysBytes()
	if physErr != nil {
		return 0, physErr
	}
	control.Logf("features: Windows did not report the fitted RAM (%v); using the %.1f GiB it can use, which leaves out memory reserved for the GPU",
		err, float64(usable)/(1<<30))
	return usable, nil
}
