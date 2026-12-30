// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"fmt"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

const samplingCommand = "/sampling"
const samplingUsage = "Use /sampling temperature 0.7 or /sampling thinking on, off, auto or a model level. /sampling levels lists available levels. Set any field to auto to clear it. /sampling reset restores this model’s defaults."

type samplingLevelsMsg struct {
	model  string
	levels []string
	err    error
}

func (m ChatModel) showSamplingLevels(msg samplingLevelsMsg) (tea.Model, tea.Cmd) {
	if msg.err != nil {
		m.messages = append(m.messages, Message{Role: RoleError, Content: "Could not read thinking levels for " + msg.model + ". " + msg.err.Error()})
		m.updateViewport()
		return m, nil
	}
	if len(msg.levels) == 0 {
		return m.statusNote(msg.model + " reports no thinking levels. Use /sampling thinking auto, on or off. Some models ignore the switch."), nil
	}
	return m.statusNote(msg.model + " · /sampling thinking " + strings.Join(msg.levels, ", ") + " or auto"), nil
}

func (m ChatModel) supportsSampling() bool {
	_, relay := m.relayedSwitcher()
	return m.agentID == setupAgentID && (m.nativeAgent() || relay) && !m.modelRemote && !m.claudeMode && !lemonade.IsCloudID(m.modelID)
}

func (m ChatModel) runSamplingCommand(arg string) (tea.Model, tea.Cmd) {
	fail := func(message string) (tea.Model, tea.Cmd) {
		m.messages = append(m.messages, Message{Role: RoleError, Content: message})
		m.updateViewport()
		return m, nil
	}
	if !m.supportsSampling() {
		return fail("/sampling needs a local model on GAIA’s gaiacpp agent.")
	}
	id := m.modelID
	// Before the first model-state event, WithExpectedModel puts the
	// readiness gate's local id in modelDisplay only.
	if id == "" && m.modelBackend == "lemonade" {
		id = m.modelDisplay
	}
	if id == "" || m.relayedSwitching || m.awaitingModelSwitch || m.startup.pending || m.startup.inFlight {
		return fail("Wait for GAIA to finish selecting a model, then use /sampling.")
	}
	if remote, err := lemonade.IsAddedCloudID(id); err != nil {
		return fail(err.Error())
	} else if remote || lemonade.IsCloudID(id) {
		return fail("/sampling needs a local model.")
	}
	fields := strings.Fields(strings.ToLower(arg))
	switch {
	case strings.EqualFold(arg, "levels"):
		base := m.lemonadeBaseURL
		return m, func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			levels, err := lemonade.New(base).ThinkingLevels(ctx, id)
			return samplingLevelsMsg{model: id, levels: levels, err: err}
		}
	case arg == "" || strings.EqualFold(arg, "show"):
		settings, err := lemonade.DisplaySampling(id)
		if err != nil {
			return fail(err.Error())
		}
		return m.statusNote(describeSampling(id, settings)), nil
	case len(fields) == 1 && fields[0] == "reset":
		if err := preflight.WriteSampling(id, "reset", ""); err != nil {
			return fail(err.Error())
		}
		return m.statusNote("Restored the default thinking and sampling settings for " + id + "."), nil
	case len(fields) == 2:
		key := strings.ReplaceAll(fields[0], "-", "_")
		if err := preflight.WriteSampling(id, key, fields[1]); err != nil {
			return fail(err.Error())
		}
		// When the relay used its own default, bind this explicit choice
		// to the model named in the save confirmation.
		if sw, ok := m.relayedSwitcher(); ok && sw.TurnModel() == "" {
			sw.SetTurnModel(id)
		}
		return m.statusNote(fmt.Sprintf("Saved %s = %s for %s. Applies from the next message.", key, fields[1], id)), nil
	default:
		return fail(samplingUsage)
	}
}

func describeSampling(model string, values lemonade.Sampling) string {
	thinking := "auto"
	if enabled, ok := values["enable_thinking"].(bool); ok {
		thinking = "off"
		if enabled {
			thinking = "on"
		}
	} else if level, ok := values["reasoning_effort"].(string); ok {
		thinking = level
	}
	parts := []string{"thinking = " + thinking}
	for _, key := range []string{"temperature", "top_p", "top_k", "min_p", "repeat_penalty"} {
		value, ok := values[key]
		if !ok {
			value = "auto"
		}
		parts = append(parts, fmt.Sprintf("%s = %v", key, value))
	}
	return model + " · " + strings.Join(parts, " · ") + "\n" + samplingUsage
}
