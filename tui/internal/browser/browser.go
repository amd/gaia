// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package browser hands a web address to the platform's own opener.
package browser

import (
	"os/exec"
	"runtime"
)

// Open starts the platform's opener on u and returns once it has started.
// Callers pass only http(s) addresses: any other scheme would launch whatever
// handler the system has for it.
func Open(u string) error {
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "darwin":
		cmd = exec.Command("open", u)
	case "windows":
		// Not `cmd /c start`, which treats the URL's & as a command
		// separator and needs quoting rules that differ by shell.
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", u)
	default:
		cmd = exec.Command("xdg-open", u)
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	// Reaped in the background: xdg-open can outlive the call by as long as
	// the browser takes to start, and an unwaited child is a zombie.
	go func() { _ = cmd.Wait() }()
	return nil
}
