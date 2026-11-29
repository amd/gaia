// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

// A stand-in gaiacpp whose --help prints text.
func fakeNative(t *testing.T, help string) string {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("a shell script stands in for gaiacpp here")
	}
	path := filepath.Join(t.TempDir(), "gaiacpp")
	script := "#!/bin/sh\ncat <<'EOF'\n" + help + "\nEOF\n"
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestOnlyAGaiacppThatListsTheSessionFlagsIsGivenThem(t *testing.T) {
	newer := fakeNative(t, "  --history-file PATH   Keep the conversation\n  --session-kind KIND   List the session")
	older := fakeNative(t, "  --accept-edits        File edits run without asking")
	if !NativeKeepsSessions(newer) {
		t.Error("a gaiacpp whose help lists both flags was treated as one that keeps no sessions")
	}
	if NativeKeepsSessions(older) {
		t.Error("an older gaiacpp would be started with flags it exits on")
	}
	if NativeKeepsSessions(filepath.Join(t.TempDir(), "missing")) {
		t.Error("a binary that can't be run was treated as keeping sessions")
	}
}
