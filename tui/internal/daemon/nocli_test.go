// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package daemon

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func noGaiaAnywhere(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("PATH", t.TempDir())
	t.Setenv("VIRTUAL_ENV", "")
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	return home
}

// #7694: with no `gaia` executable anywhere, the start failure is marked NoCLI
// and neither its message nor its brief sends the user to `gaia daemon start`.
func TestStartWithNoCLIIsMarkedAndOffersNoGaiaCommand(t *testing.T) {
	noGaiaAnywhere(t)
	_, err := gaiaDaemonStart(context.Background())
	var start *StartError
	if !errors.As(err, &start) || !start.NoCLI {
		t.Fatalf("want a NoCLI StartError, got %#v", err)
	}
	if strings.Contains(start.Error(), "gaia daemon start") || strings.Contains(start.Brief(), "gaia daemon start") {
		t.Errorf("a missing CLI was answered with a `gaia` command:\n%s\n%s", start.Error(), start.Brief())
	}
	if !strings.Contains(start.Error(), "https://amd-gaia.ai/#install") {
		t.Errorf("the full message must still say how to get the CLI:\n%s", start.Error())
	}
}

// Leftover config proves GAIA ran once, not that a `gaia` can run now.
func TestLeftoverConfigIsStillNoCLI(t *testing.T) {
	home := noGaiaAnywhere(t)
	if err := os.MkdirAll(filepath.Join(home, ".gaia"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(home, ".gaia", "config.json"), []byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	_, err := gaiaDaemonStart(context.Background())
	var start *StartError
	if !errors.As(err, &start) || !start.NoCLI {
		t.Fatalf("leftover config must not count as a CLI, got %#v", err)
	}
}

// A real `gaia` off PATH is not NoCLI: the PATH remedy applies.
func TestAVenvGaiaOffPathIsNotNoCLI(t *testing.T) {
	noGaiaAnywhere(t)
	venv := t.TempDir()
	dir, name := "bin", "gaia"
	if runtime.GOOS == "windows" {
		dir, name = "Scripts", "gaia.exe"
	}
	if err := os.MkdirAll(filepath.Join(venv, dir), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(venv, dir, name), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("VIRTUAL_ENV", venv)
	_, err := gaiaDaemonStart(context.Background())
	var start *StartError
	if !errors.As(err, &start) || start.NoCLI {
		t.Fatalf("an installed-but-off-PATH gaia must keep the start remedy, got %#v", err)
	}
	if !strings.Contains(start.Brief(), "gaia daemon start") {
		t.Errorf("brief lost its remedy: %q", start.Brief())
	}
}
