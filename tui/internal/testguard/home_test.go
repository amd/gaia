// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package testguard

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestChildrenRunOnTempHome(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses sh")
	}
	if os.Getenv(OptInEnv) == "1" {
		t.Skip("opted in to real services")
	}
	if realHome == "" {
		t.Fatal("isolateHome did not run")
	}
	out, err := exec.Command("sh", "-c", `printf %s "$HOME"`).Output()
	if err != nil {
		t.Fatal(err)
	}
	if got := string(out); got == realHome || !strings.Contains(got, "gaia-tui-test-homes") {
		t.Errorf("child HOME = %q, want a temp dir (real home %q)", got, realHome)
	}
	home, _ := os.UserHomeDir()
	if home == realHome || filepath.Dir(home) != HomesDir() {
		t.Errorf("os.UserHomeDir() = %q, want a temp dir", home)
	}
	if g := os.Getenv("GAIA_HOME"); g != "" && !strings.HasPrefix(g, home) {
		t.Errorf("GAIA_HOME = %q, want unset or under the temp home", g)
	}
}

func TestHomeLivesUnderSharedParent(t *testing.T) {
	if os.Getenv(OptInEnv) == "1" {
		t.Skip("opted in to real services")
	}
	home, _ := os.UserHomeDir()
	if filepath.Dir(home) != HomesDir() {
		t.Errorf("home %q is not directly under %q", home, HomesDir())
	}
}

func TestPruneOldRemovesOnlyStaleMatches(t *testing.T) {
	dir := t.TempDir()
	old := filepath.Join(dir, "home-old")
	fresh := filepath.Join(dir, "home-fresh")
	other := filepath.Join(dir, "keep-old")
	for _, p := range []string{old, fresh, other} {
		if err := os.Mkdir(p, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	past := time.Now().Add(-7 * time.Hour)
	for _, p := range []string{old, other} {
		if err := os.Chtimes(p, past, past); err != nil {
			t.Fatal(err)
		}
	}
	pruneOld(dir, func(n string) bool { return strings.HasPrefix(n, "home-") }, time.Now().Add(-staleHomeAge))
	if _, err := os.Stat(old); !os.IsNotExist(err) {
		t.Errorf("old home still there: %v", err)
	}
	for _, p := range []string{fresh, other} {
		if _, err := os.Stat(p); err != nil {
			t.Errorf("%s was removed: %v", p, err)
		}
	}
}
