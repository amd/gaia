// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

func TestProcessListKillsAHungChild(t *testing.T) {
	if os.Getenv("GAIA_TEST_STALLED_PS") == "1" {
		time.Sleep(30 * time.Second)
		return
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_TEST_STALLED_PS", "1")
	start := time.Now()
	out, err := listProcesses(500*time.Millisecond, exe, "-test.run=^TestProcessListKillsAHungChild$")
	if !errors.Is(err, context.DeadlineExceeded) || len(out) != 0 || time.Since(start) > 5*time.Second {
		t.Fatalf("stalled process returned %q, %v in %s", out, err, time.Since(start))
	}
}

func TestProcessListBelongsToAKillOnCloseJob(t *testing.T) {
	if os.Getenv("GAIA_TEST_PS_JOB") == "1" {
		var info windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
		err := windows.QueryInformationJobObject(0, windows.JobObjectExtendedLimitInformation,
			uintptr(unsafe.Pointer(&info)), uint32(unsafe.Sizeof(info)), nil)
		if err != nil || info.BasicLimitInformation.LimitFlags&windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0 {
			t.Fatalf("parent exit would leave a helper behind, flags %x, err %v", info.BasicLimitInformation.LimitFlags, err)
		}
		return
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_TEST_PS_JOB", "1")
	if _, err := listProcesses(10*time.Second, exe, "-test.run=^TestProcessListBelongsToAKillOnCloseJob$"); err != nil {
		t.Fatal(err)
	}
}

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
