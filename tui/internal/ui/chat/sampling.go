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
	model, value string
	revision     uint64
	options      lemonade.ThinkingOptions
	err          error
}

func (m ChatModel) samplingError(text string) (tea.Model, tea.Cmd) {
	m.messages = append(m.messages, Message{Role: RoleError, Content: text})
	m.updateViewport()
	return m, nil
}

func (m ChatModel) showSamplingLevels(msg samplingLevelsMsg) (tea.Model, tea.Cmd) {
	note := ""
	if msg.err != nil {
		note = " Lemonade could not report levels. Using GAIA’s built-in choices."
	}
	if msg.value != "" {
		// Resolve on the UI loop so a slow /health response cannot overwrite
		// a reset or change settings for a model the user has switched away from.
		if msg.revision != m.samplingRevision {
			return m, nil
		}
		if !m.supportsSampling() || m.samplingModel() != msg.model {
			return m.samplingError("The model changed. Run /sampling again for the current model.")
		}
		return m.saveSampling(msg.model, "thinking", msg.value, msg.options, note)
	}
	if msg.options.Binary && len(msg.options.Levels) == 1 {
		return m.statusNote(msg.model + " can spend the entire reply thinking. Use /sampling thinking off or auto."), nil
	}
	if msg.options.Binary && len(msg.options.Levels) == 2 {
		return m.statusNote(msg.model + " reports no graded levels. Use /sampling thinking auto, on or off. Some models ignore the switch." + note), nil
	}
	return m.statusNote(msg.model + " · /sampling thinking " + strings.Join(msg.options.Levels, ", ") + " or auto" + note), nil
}

func (m ChatModel) samplingModel() string {
	if m.relayedSwitching || m.awaitingModelSwitch || m.startup.pending || m.startup.inFlight {
		return ""
	}
	// The relay can already have a target while the display still shows the
	// readiness check's model. Read and write the same model Send will use.
	if sw, ok := m.relayedSwitcher(); ok {
		if id := sw.TurnModel(); id != "" {
			return id
		}
	}
	// Until the first model-state event, WithExpectedModel puts the
	// readiness gate's local ID in modelDisplay only.
	if m.modelID == "" && m.modelBackend == "lemonade" {
		return m.modelDisplay
	}
	return m.modelID
}

// An open Agent UI can save overrides after the readiness gate. Before
// sending, bind an unbound relay to the model actually displayed, never a
// guess from last_model. Send will surface a config read failure.
func (m ChatModel) bindSavedSampling() {
	sw, ok := m.relayedSwitcher()
	if !ok || sw.TurnModel() != "" || !m.supportsSampling() {
		return
	}
	id := m.samplingModel()
	if id == "" || lemonade.IsCloudID(id) {
		return
	}
	if values, err := lemonade.DisplaySampling(id); err != nil || len(values) > 0 {
		sw.SetTurnModel(id)
	}
}

func (m ChatModel) saveSampling(id, key, value string, options lemonade.ThinkingOptions, note string) (tea.Model, tea.Cmd) {
	if err := preflight.WriteSampling(id, key, value, options); err != nil {
		return m.samplingError(err.Error() + note)
	}
	m.bindSavedSampling()
	return m.statusNote(fmt.Sprintf("Saved %s = %s for %s. Applies from the next message.", key, value, id) + note), nil
}

func (m ChatModel) supportsSampling() bool {
	_, relay := m.relayedSwitcher()
	return m.agentID == setupAgentID && (m.nativeAgent() || relay) && !m.modelRemote && !m.claudeMode && !lemonade.IsCloudID(m.modelID)
}

func (m ChatModel) runSamplingCommand(arg string) (tea.Model, tea.Cmd) {
	if !m.supportsSampling() {
		return m.samplingError("/sampling needs a local model on GAIA’s gaiacpp agent.")
	}
	id := m.samplingModel()
	if id == "" {
		return m.samplingError("Wait for GAIA to finish selecting a model, then use /sampling.")
	}
	if remote, err := lemonade.IsAddedCloudID(id); err != nil {
		return m.samplingError(err.Error())
	} else if remote || lemonade.IsCloudID(id) {
		return m.samplingError("/sampling needs a local model.")
	}
	fields := strings.Fields(strings.ToLower(arg))
	if (len(fields) == 2 && fields[0] == "thinking") || strings.EqualFold(arg, "reset") {
		m.samplingRevision++
	}
	switch {
	case strings.EqualFold(arg, "levels"), len(fields) == 2 && fields[0] == "thinking" && fields[1] != "auto":
		value := ""
		if len(fields) == 2 {
			value = fields[1]
		}
		base := m.lemonadeBaseURL
		return m, func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			levels, err := lemonade.New(base).ThinkingLevels(ctx, id)
			return samplingLevelsMsg{model: id, value: value, revision: m.samplingRevision, options: levels, err: err}
		}
	case arg == "" || strings.EqualFold(arg, "show"):
		settings, err := lemonade.DisplaySampling(id)
		if err != nil {
			return m.samplingError(err.Error())
		}
		return m.statusNote(describeSampling(id, settings)), nil
	case len(fields) == 1 && fields[0] == "reset":
		if err := preflight.WriteSampling(id, "reset", "", lemonade.ThinkingOptions{}); err != nil {
			return m.samplingError(err.Error())
		}
		return m.statusNote("Restored the default thinking and sampling settings for " + id + "."), nil
	case len(fields) == 2:
		key := strings.ReplaceAll(fields[0], "-", "_")
		return m.saveSampling(id, key, fields[1], lemonade.ThinkingOptions{}, "")
	default:
		return m.samplingError(samplingUsage)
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
