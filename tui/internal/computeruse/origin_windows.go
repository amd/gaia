// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"fmt"
	"os"
	"unsafe"

	"golang.org/x/sys/windows"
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
		parent, ok := table[entry.parent]
		if !ok || entry.parent == 0 || seen[entry.parent] {
			return chain, nil
		}
		// A parent that exited leaves its number behind, and a newer process may now carry it.
		childStart, childKnown := started(child)
		parentStart, parentKnown := started(entry.parent)
		if childKnown && parentKnown && parentStart > childStart {
			return chain, nil
		}
		p := Process{Name: parent.name}
		if isInterpreter(parent.name) {
			p.Command, p.CommandErr = commandLine(entry.parent)
		}
		chain = append(chain, p)
		seen[entry.parent] = true
		child, entry = entry.parent, parent
	}
	return nil, fmt.Errorf("more than %d processes started this one", maxAncestors)
}
