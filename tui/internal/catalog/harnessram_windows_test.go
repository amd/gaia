// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows

package catalog

import (
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/control"
)

// The fitted RAM counts memory the firmware gives the GPU, which ullTotalPhys leaves out.
func TestInstalledRAMIsTheFittedRAMNotWhatWindowsCanUse(t *testing.T) {
	origFitted, origUsable := smbiosRAMBytes, totalPhysBytes
	t.Cleanup(func() { smbiosRAMBytes, totalPhysBytes = origFitted, origUsable })
	// A 128 GB Strix Halo with 96 GB given to the GPU.
	smbiosRAMBytes = func() (uint64, error) { return 128 << 30, nil }
	totalPhysBytes = func() (uint64, error) { return 31_600 << 20, nil }
	if got, err := installedRAMBytes(); err != nil || got != 128<<30 {
		t.Fatalf("installed RAM = %d (err=%v), want the fitted 128 GiB", got, err)
	}
	t.Setenv(HarnessRAMEnv, "")
	if mode, _ := AutoHarnessMode(HarnessHost{RAMGB: mustRAM(t)}); mode != "full" {
		t.Errorf("a 128 GB PC resolves to %s, want full", mode)
	}
}

func mustRAM(t *testing.T) *float64 {
	t.Helper()
	orig := osInstalledRAMBytes
	t.Cleanup(func() { osInstalledRAMBytes = orig })
	osInstalledRAMBytes = installedRAMBytes
	gb, err := InstalledRAMGB()
	if err != nil || gb == nil {
		t.Fatalf("RAM = %v err=%v", gb, err)
	}
	return gb
}

// With no SMBIOS answer the usable RAM stands in, and the log says which figure it is.
func TestInstalledRAMFallsBackToUsableRAMAndSaysSo(t *testing.T) {
	origFitted, origUsable := smbiosRAMBytes, totalPhysBytes
	t.Cleanup(func() { smbiosRAMBytes, totalPhysBytes = origFitted, origUsable })
	t.Setenv(control.EnvHome, t.TempDir())
	control.CloseLog()
	t.Cleanup(control.CloseLog)
	smbiosRAMBytes = func() (uint64, error) { return 0, errors.New("The data is invalid.") }
	totalPhysBytes = func() (uint64, error) { return 16 << 30, nil }
	if got, err := installedRAMBytes(); err != nil || got != 16<<30 {
		t.Fatalf("installed RAM = %d (err=%v), want the usable 16 GiB", got, err)
	}
	path, _ := control.LogPath()
	logged, _ := os.ReadFile(path)
	if !strings.Contains(string(logged), "The data is invalid.") || !strings.Contains(string(logged), "16.0 GiB") {
		t.Errorf("the fallback is not in the TUI log:\n%s", logged)
	}
	totalPhysBytes = func() (uint64, error) { return 0, errors.New("no memory status") }
	if _, err := installedRAMBytes(); err == nil {
		t.Error("both readings failed and a figure came back")
	}
}

// On this PC the fitted RAM is real, and never below what Windows can use.
func TestTheFittedRAMOfThisPC(t *testing.T) {
	fitted, err := smbiosRAMBytes()
	if err != nil {
		t.Skipf("this PC's firmware reports no fitted RAM: %v", err)
	}
	usable, err := totalPhysBytes()
	if err != nil {
		t.Fatal(err)
	}
	if fitted < usable {
		t.Errorf("fitted RAM %d is below usable RAM %d", fitted, usable)
	}
	t.Logf("fitted %.1f GiB, usable %.1f GiB", float64(fitted)/(1<<30), float64(usable)/(1<<30))
}
