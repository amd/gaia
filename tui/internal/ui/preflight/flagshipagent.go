// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strings"

	"github.com/amd/gaia/tui/internal/catalog"
)

// FlagshipAgentKey is the config.json key holding which agent program answers
// as GAIA. The Agent UI reads and writes the same key.
const FlagshipAgentKey = "flagship_agent"

const (
	// FlagshipAgentPython is the Python agent, gaia-agent.
	FlagshipAgentPython = "gaiapy"
	// FlagshipAgentNative is the native C++ agent, gaiacpp.
	FlagshipAgentNative = "gaiacpp"
)

// FlagshipAgent is the saved agent program. Choice is empty when the user
// never chose one.
type FlagshipAgent struct {
	Choice string
	Path   string
}

// Effective is the choice that runs: the saved one, else the default
// (catalog.DefaultFlagshipChoice: gaiacpp on a PC a release builds it for).
func (f FlagshipAgent) Effective() string {
	if f.Choice == "" {
		return catalog.DefaultFlagshipChoice()
	}
	return f.Choice
}

// Program is the program name the effective choice runs, or "" when nothing
// was chosen and the default is gaiapy: the catalog's own entry then runs, so a
// missing gaia-agent reaches the readiness screen instead of failing the launch.
func (f FlagshipAgent) Program() string {
	return f.programWith(catalog.DefaultFlagshipChoice())
}

func (f FlagshipAgent) programWith(defaultChoice string) string {
	if f.Choice == "" && defaultChoice != FlagshipAgentNative {
		return ""
	}
	if f.Choice == "" {
		return FlagshipAgentProgram(defaultChoice)
	}
	return FlagshipAgentProgram(f.Choice)
}

// FlagshipAgentProgram maps a saved choice to the program catalog selects by.
func FlagshipAgentProgram(choice string) string {
	switch choice {
	case FlagshipAgentPython:
		return catalog.PythonAgentBinary
	case FlagshipAgentNative:
		return catalog.NativeAgentBinary
	}
	return ""
}

// CheckFlagshipAgent refuses anything but the two saved values.
func CheckFlagshipAgent(choice string) error {
	if FlagshipAgentProgram(choice) == "" {
		return fmt.Errorf("%s must be %q or %q, got %q",
			FlagshipAgentKey, FlagshipAgentPython, FlagshipAgentNative, choice)
	}
	return nil
}

// ReadFlagshipAgent returns the saved agent program. A missing file or key is
// no choice; a malformed value is an error naming the file. A well-formed name
// this build can't run is returned as is, for FlagshipAgentUnavailable to report.
func ReadFlagshipAgent() (FlagshipAgent, error) {
	return readFlagshipAgent(realHostProbe())
}

func readFlagshipAgent(p hostProbe) (FlagshipAgent, error) {
	out := FlagshipAgent{Path: configPath(p)}
	if out.Path == "" {
		return out, nil
	}
	raw, ok, err := readSharedConfig(p, out.Path)
	if err != nil || !ok {
		return out, err
	}
	var cfg struct {
		Agent *json.RawMessage `json:"flagship_agent"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return out, fmt.Errorf("the saved agent program in %s cannot be read (%v). "+
			"Fix the file by hand or delete it", out.Path, err)
	}
	if cfg.Agent == nil || string(*cfg.Agent) == "null" {
		return out, nil
	}
	var choice string
	if err := json.Unmarshal(*cfg.Agent, &choice); err != nil {
		return out, fmt.Errorf("%s: %s must be %q or %q, got %s. Fix the value or remove the key",
			out.Path, FlagshipAgentKey, FlagshipAgentPython, FlagshipAgentNative, string(*cfg.Agent))
	}
	// Python's GaiaConfig trims and lowercases this value before checking it.
	choice = strings.ToLower(strings.TrimSpace(choice))
	// Any well-formed name loads, even one this build can't run: a newer GAIA may have
	// saved it. Launching it is the error (FlagshipAgentUnavailable), never reading it.
	if !harnessName.MatchString(choice) {
		return out, fmt.Errorf("%s: %s must be %q or %q, got %q. Fix the value or remove the key",
			out.Path, FlagshipAgentKey, FlagshipAgentPython, FlagshipAgentNative, choice)
	}
	out.Choice = choice
	return out, nil
}

// harnessName is the shape of a harness name, matching Python's GaiaConfig check.
var harnessName = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`)

// FlagshipAgentUnavailable says why a saved choice this build can't run won't start,
// or "" when it can run (or nothing was chosen).
func FlagshipAgentUnavailable(choice string) string {
	if choice == "" || FlagshipAgentProgram(choice) != "" {
		return ""
	}
	if _, known := catalog.HarnessNamed(choice); known {
		return fmt.Sprintf("the GAIA agent is set to run %s, which isn't available in this version "+
			"of the GAIA TUI yet", choice)
	}
	return fmt.Sprintf("the GAIA agent is set to run %q, which this version of the GAIA TUI doesn't "+
		"know; a newer GAIA may have saved it", choice)
}

// WriteFlagshipAgent saves the agent program, leaving every other key alone.
func WriteFlagshipAgent(choice string) (string, error) {
	if err := CheckFlagshipAgent(choice); err != nil {
		return "", err
	}
	return writeConfigKeys(map[string]any{FlagshipAgentKey: choice})
}
