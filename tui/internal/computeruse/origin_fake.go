// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import "testing"

// OwnTerminal makes a test's GAIA one a person started from their own terminal,
// whatever started the test run. Tests then change Ancestors or AgentShell.
func OwnTerminal(t testing.TB) {
	t.Helper()
	oldAncestors, oldJob, oldShell := Ancestors, JobStarters, AgentShell
	t.Cleanup(func() { Ancestors, JobStarters, AgentShell = oldAncestors, oldJob, oldShell })
	JobStarters = func() ([]Process, error) { return nil, nil }
	Ancestors = func() ([]Process, error) {
		return []Process{{Name: "pwsh.exe"}, {Name: "WindowsTerminal.exe"}, {Name: "explorer.exe"}}, nil
	}
	AgentShell = func() bool { return false }
}
