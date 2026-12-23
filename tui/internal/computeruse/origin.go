// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"fmt"
	"os"
	"strings"
)

// Who started this GAIA: a person's own terminal, or GAIA itself.
//
// A terminal GAIA's agent can type into looks like a real terminal to the
// program in it. So raising the level is refused when this process was
// started, at any depth, by a GAIA agent or inside a GAIA app's terminal: the
// marker AgentShellEnv is set, or a GAIA program is among the processes that
// started this one. A chain that cannot be read refuses too.
//
// `gaia computer-use enable` applies the same rule (src/gaia/computer/origin.py);
// tests/unit/computer/test_computer_use_apps_agree.py keeps the lists in step.

// AgentShellEnv is set to "1" on everything GAIA's agent starts.
const AgentShellEnv = "GAIA_AGENT_SHELL"

// agentProcessNames are programs that are GAIA: file name without .exe, lower case.
var agentProcessNames = []string{
	"gaiacpp",
	"gaia-agent",
	"gaia",
	"gaia-cli",
	"gaia-mcp",
	"gaia agent ui",
	"electron",
}

// Interpreters run someone else's code: what they run is read off their command line.
var interpreterNames = []string{"py", "uv", "uvx", "node"}

const interpreterPrefix = "python"

// agentCommandMarkers make an interpreter GAIA when its command line, lower case, holds one.
var agentCommandMarkers = []string{
	"gaia.daemon",
	"gaia.ui",
	"gaia.cli",
	"gaia.api",
	"gaia.mcp",
	"gaia_agent",
	"gaiapy",
	"gaia.exe",
	"gaia-cli",
	"gaia-mcp",
	"gaia-agent",
	"gaia-script.py",
	"@amd-gaia",
}

const whereInstead = "Turn it on in the desktop app under Settings > Permissions > Computer use, " +
	"or start GAIA from your own terminal, outside GAIA."

// Process is one process that started this one. CommandErr says why Command could not be read.
type Process struct {
	Name       string
	Command    string
	CommandErr error
}

// Seams, so tests decide who started this GAIA.
var (
	// Ancestors lists the processes that started this one, nearest first.
	Ancestors = readAncestors
	// AgentShell reports whether the agent-shell marker is set.
	AgentShell = func() bool {
		value := strings.TrimSpace(os.Getenv(AgentShellEnv))
		return value != "" && value != "0"
	}
)

func baseName(name string) string {
	return strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), ".exe")
}

func isInterpreter(name string) bool {
	base := baseName(name)
	if strings.HasPrefix(base, interpreterPrefix) {
		return true
	}
	for _, known := range interpreterNames {
		if base == known {
			return true
		}
	}
	return false
}

// gaiaProcess reports whether p is GAIA; an error means it cannot be told.
func gaiaProcess(p Process) (bool, error) {
	base := baseName(p.Name)
	for _, known := range agentProcessNames {
		if base == known {
			return true, nil
		}
	}
	if !isInterpreter(base) {
		return false, nil
	}
	if p.CommandErr != nil {
		return false, fmt.Errorf("the command line of %s cannot be read: %w", p.Name, p.CommandErr)
	}
	line := strings.ToLower(p.Command)
	for _, marker := range agentCommandMarkers {
		if strings.Contains(line, marker) {
			return true, nil
		}
	}
	return false, nil
}

// StartedInsideGAIA is why this GAIA cannot take a person's yes, or "" when a person started it.
func StartedInsideGAIA() string {
	if AgentShell() {
		return "Only you can turn computer use on, and this GAIA was started by GAIA (" + AgentShellEnv +
			" is set). " + whereInstead
	}
	unreadable := func(err error) string {
		return fmt.Sprintf("Only you can turn computer use on, and GAIA could not check which program started "+
			"it (%v), so it can't tell you from an agent. %s", err, whereInstead)
	}
	chain, err := Ancestors()
	if err != nil {
		return unreadable(err)
	}
	for _, p := range chain {
		found, err := gaiaProcess(p)
		if err != nil {
			return unreadable(err)
		}
		if found {
			return "Only you can turn computer use on, and this GAIA was started inside GAIA (by " + p.Name +
				"). " + whereInstead
		}
	}
	return ""
}
