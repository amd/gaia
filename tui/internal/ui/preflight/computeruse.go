// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"errors"
	"fmt"
	"os"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
)

// ComputerUseSwitch is the harness switch that has chat ask gaiacpp for the
// computer-use tools. It turns nothing on by itself: the level a person saved
// (internal/computeruse) decides what those tools may do.
const ComputerUseSwitch = "computer_use"

// ReadComputerUseSwitch reports whether the switch is on in config.json.
func ReadComputerUseSwitch() (bool, error) {
	path := configPath(realHostProbe())
	if path == "" {
		return false, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return false, fmt.Errorf("cannot read %s: %w", path, err)
	}
	switches, err := catalog.HarnessSwitchesFromConfig(raw)
	if err != nil {
		return false, fmt.Errorf("%s: %w", path, err)
	}
	return switches[ComputerUseSwitch], nil
}

// WriteComputerUseSwitch saves the switch, leaving every other key and switch as it was.
func WriteComputerUseSwitch(on bool) (string, error) {
	return editConfigDoc(func(doc map[string]any) error {
		switches, ok := doc[catalog.HarnessSwitchesKey].(map[string]any)
		if !ok {
			if saved, set := doc[catalog.HarnessSwitchesKey]; set && saved != nil {
				return fmt.Errorf("%s must map switch names to true or false, got %v",
					catalog.HarnessSwitchesKey, saved)
			}
			switches = map[string]any{}
		}
		switches[ComputerUseSwitch] = on
		doc[catalog.HarnessSwitchesKey] = switches
		return nil
	})
}

// computerUseStep is first-run setup's optional computer-use step, for the
// agent program that will answer.
func computerUseStep() *modelsetup.ComputerUseStep {
	agent, err := ReadFlagshipAgent()
	if err != nil {
		// The launch that follows reports an unreadable agent choice; setup offers nothing it cannot back.
		return nil
	}
	return &modelsetup.ComputerUseStep{
		Native: agent.Effective() == FlagshipAgentNative,
		Agent:  "GAIA",
		SetSwitch: func(on bool) error {
			_, err := WriteComputerUseSwitch(on)
			return err
		},
	}
}
