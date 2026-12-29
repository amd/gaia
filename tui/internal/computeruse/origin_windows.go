// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"

	"github.com/amd/gaia/tui/internal/client"
)

const (
	maxAncestors = 64
	// ProcessCommandLineInformation: a process's command line, without reading its memory.
	processCommandLine = 60
)

type processEntry struct {
	parent uint32
	name   string
}

func processTable() (map[uint32]processEntry, error) {
	snapshot, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return nil, fmt.Errorf("listing processes: %w", err)
	}
	defer func() { _ = windows.CloseHandle(snapshot) }()
	var entry windows.ProcessEntry32
	entry.Size = uint32(unsafe.Sizeof(entry))
	table := map[uint32]processEntry{}
	for err = windows.Process32First(snapshot, &entry); err == nil; err = windows.Process32Next(snapshot, &entry) {
		table[entry.ProcessID] = processEntry{parent: entry.ParentProcessID, name: windows.UTF16ToString(entry.ExeFile[:])}
	}
	if !errors.Is(err, windows.ERROR_NO_MORE_FILES) {
		return nil, fmt.Errorf("listing processes: %w", err)
	}
	return table, nil
}

// started is when pid was created, or false when that cannot be read.
func started(pid uint32) (int64, bool) {
	handle, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return 0, false
	}
	defer func() { _ = windows.CloseHandle(handle) }()
	var created, exited, kernel, user windows.Filetime
	if err := windows.GetProcessTimes(handle, &created, &exited, &kernel, &user); err != nil {
		return 0, false
	}
	return created.Nanoseconds(), true
}

func commandLine(pid uint32) (string, error) {
	handle, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return "", err
	}
	defer func() { _ = windows.CloseHandle(handle) }()
	var size uint32
	// The first call only reports the size; its error is expected.
	_ = windows.NtQueryInformationProcess(handle, processCommandLine, nil, 0, &size)
	if size == 0 {
		return "", errors.New("its size was not reported")
	}
	buffer := make([]byte, size)
	if err := windows.NtQueryInformationProcess(handle, processCommandLine, unsafe.Pointer(&buffer[0]), size, &size); err != nil {
		return "", err
	}
	return (*windows.NTUnicodeString)(unsafe.Pointer(&buffer[0])).String(), nil
}

// msysLibraries mark a folder of Cygwin or MSYS programs.
var msysLibraries = []string{"msys-2.0.dll", "cygwin1.dll"}

// msysStarter is the Windows process that started pid according to the Cygwin
// or MSYS it belongs to; 0 when pid is neither, or is a root there.
func msysStarter(pid uint32) (uint32, error) {
	handle, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return 0, nil
	}
	defer func() { _ = windows.CloseHandle(handle) }()
	path := make([]uint16, windows.MAX_LONG_PATH)
	size := uint32(len(path))
	if err := windows.QueryFullProcessImageName(handle, 0, &path[0], &size); err != nil {
		return 0, nil
	}
	folder := filepath.Dir(windows.UTF16ToString(path[:size]))
	found := false
	for _, library := range msysLibraries {
		if _, err := os.Stat(filepath.Join(folder, library)); err == nil {
			found = true
		}
	}
	if !found {
		return 0, nil
	}
	pathPS := filepath.Join(folder, "ps.exe")
	table, err := listProcesses(5*time.Second, pathPS, "-el")
	if err != nil {
		return 0, fmt.Errorf("a shell has no parent, and %s did not say why: %w", pathPS, err)
	}
	return msysParent(string(table), pid)
}

// CommandContext stops a stuck ps itself. WaitDelay bounds any pipes still
// open after exit, for example when a child inherited the output handle.
func listProcesses(timeout time.Duration, program string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	ps := exec.CommandContext(ctx, program, args...)
	ps.WaitDelay = time.Second
	table, err := client.OutputInJob(ps)
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return table, err
}

// describe is one process of the table, with its command line when that decides what it is.
func describe(pid uint32, entry processEntry) Process {
	p := Process{Name: entry.name}
	if isInterpreter(entry.name) {
		p.Command, p.CommandErr = commandLine(pid)
	}
	return p
}

// alive reports whether parent is still the process that started child, not a newer one with its number.
func alive(table map[uint32]processEntry, child, parent uint32) bool {
	if _, ok := table[parent]; !ok || parent == 0 {
		return false
	}
	childStart, childKnown := started(child)
	parentStart, parentKnown := started(parent)
	return !(childKnown && parentKnown && parentStart > childStart)
}

const (
	jobProcessIDList = 3
	maxJobProcesses  = 16384
)

var isProcessInJob = windows.NewLazySystemDLL("kernel32.dll").NewProc("IsProcessInJob")

// jobProcessIDs lists the processes in this process's job, or nil when it is in none.
func jobProcessIDs() ([]uint32, error) {
	var inJob int32
	if ok, _, err := isProcessInJob.Call(uintptr(windows.CurrentProcess()), 0, uintptr(unsafe.Pointer(&inJob))); ok == 0 {
		return nil, fmt.Errorf("IsProcessInJob: %w", err)
	}
	if inJob == 0 {
		return nil, nil
	}
	var list struct {
		assigned, listed uint32
		ids              [maxJobProcesses]uintptr
	}
	if err := windows.QueryInformationJobObject(0, jobProcessIDList, uintptr(unsafe.Pointer(&list)), uint32(unsafe.Sizeof(list)), nil); err != nil {
		return nil, fmt.Errorf("QueryInformationJobObject: %w", err)
	}
	if list.assigned > list.listed {
		return nil, fmt.Errorf("this job holds %d processes, too many to check", list.assigned)
	}
	ids := make([]uint32, 0, list.listed)
	for _, id := range list.ids[:list.listed] {
		ids = append(ids, uint32(id))
	}
	return ids, nil
}

func readJobStarters() ([]Process, error) {
	ids, err := jobProcessIDs()
	if err != nil || len(ids) == 0 {
		return nil, err
	}
	table, err := processTable()
	if err != nil {
		return nil, err
	}
	inside := map[uint32]bool{}
	for _, id := range ids {
		inside[id] = true
	}
	var starters []Process
	for _, id := range ids {
		entry, ok := table[id]
		if !ok || inside[entry.parent] || !alive(table, id, entry.parent) {
			continue
		}
		starters = append(starters, describe(entry.parent, table[entry.parent]))
	}
	return starters, nil
}

func readAncestors() ([]Process, error) {
	table, err := processTable()
	if err != nil {
		return nil, err
	}
	pid := uint32(os.Getpid())
	self, ok := table[pid]
	if !ok {
		return nil, errors.New("this process is not in the process list")
	}
	var chain []Process
	seen := map[uint32]bool{pid: true}
	child, entry := pid, self
	for len(chain) < maxAncestors {
		parent := entry.parent
		if !alive(table, child, parent) {
			// Windows has lost track; Git Bash and its kin keep their own record.
			if parent, err = msysStarter(child); err != nil {
				return nil, err
			}
			if _, ok := table[parent]; !ok || parent == 0 {
				return chain, nil
			}
		}
		if seen[parent] {
			return chain, nil
		}
		chain = append(chain, describe(parent, table[parent]))
		seen[parent] = true
		child, entry = parent, table[parent]
	}
	return nil, fmt.Errorf("more than %d processes started this one", maxAncestors)
}
