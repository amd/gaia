// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestACommandLineIsReadFromWindows(t *testing.T) {
	line, err := commandLine(uint32(os.Getpid()))
	if err != nil {
		t.Fatalf("commandLine(self): %v", err)
	}
	if !strings.Contains(line, filepath.Base(os.Args[0])) {
		t.Fatalf("this test's command line is %q, without %q", line, filepath.Base(os.Args[0]))
	}
}

func TestAProcessThatIsGoneHasNoCommandLine(t *testing.T) {
	if _, err := commandLine(0xFFFFFFF0); err == nil {
		t.Fatal("read a command line for a process that does not exist")
	}
}

func TestTheJobIsReadFromWindows(t *testing.T) {
	starters, err := readJobStarters()
	if err != nil {
		t.Fatalf("readJobStarters: %v", err)
	}
	for _, p := range starters {
		if p.Name == "" {
			t.Fatalf("a job starter has no name: %+v", starters)
		}
	}
	t.Logf("job starters: %+v", starters)
}

func TestAProgramThatIsNotFromGitBashHasNoOtherParent(t *testing.T) {
	// This test binary is a Windows program, not a Cygwin or MSYS one.
	if pid, err := msysStarter(uint32(os.Getpid())); err != nil || pid != 0 {
		t.Fatalf("msysStarter(self) = %d, %v", pid, err)
	}
}
