// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import "testing"

// OwnTerminal makes a test's GAIA one a person started from their own terminal,
// whatever started the test run. Tests then change Ancestors or AgentShell.
func OwnTerminal(t testing.TB) {
	t.Helper()
	oldAncestors, oldShell := Ancestors, AgentShell
	t.Cleanup(func() { Ancestors, AgentShell = oldAncestors, oldShell })
	Ancestors = func() ([]Process, error) {
		return []Process{{Name: "pwsh.exe"}, {Name: "WindowsTerminal.exe"}, {Name: "explorer.exe"}}, nil
	}
	AgentShell = func() bool { return false }
}
