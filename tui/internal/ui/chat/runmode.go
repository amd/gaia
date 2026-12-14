// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// `/mode` is the Agent UI's Local/Hybrid/Cloud switch. A mode is its chat model,
// so switching runs that model through `/model`: the same checks, the same
// confirmation, and the same save, which records the mode (preflight.WriteLastModel).
// Hybrid's model is `hybrid`, which routes between Hybrid's own weak and strong models.

const modeCommandPrefix = "/mode"

func isModeCommand(query string) bool {
	trimmed := strings.TrimSpace(query)
	return trimmed == modeCommandPrefix || strings.HasPrefix(trimmed, modeCommandPrefix+" ")
}

func modeCommandArg(query string) string {
	return strings.ToLower(strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(query), modeCommandPrefix)))
}

// WithRunModes sets where the run modes are read from; tests pass a fake.
func (m ChatModel) WithRunModes(read func() (preflight.RunModeState, error)) ChatModel {
	m.readRunModes = read
	return m
}

// currentMode is the mode the chat model in use puts GAIA in, or "" while
// that isn't known yet: before the agent names a model, or while the model
// from the last launch is still being restored.
func (m ChatModel) currentMode(state preflight.RunModeState) string {
	if m.currentModel() == "" || m.startup.pending || m.startup.inFlight {
		return ""
	}
	if m.inHybrid() {
		return preflight.HybridMode
	}
	if m.modelRemote {
		return preflight.CloudMode
	}
	return preflight.LocalMode
}

// inHybrid reports whether the session runs `hybrid`. Its turns report the
// model each one ran on, so the turn model is what still says `hybrid`.
func (m ChatModel) inHybrid() bool {
	if sw, ok := m.relayedSwitcher(); ok && lemonade.IsHybridID(sw.TurnModel()) {
		return true
	}
	return lemonade.IsHybridID(m.modelID)
}

// currentModel is the model chat runs on as far as the header knows it.
func (m ChatModel) currentModel() string {
	if m.modelID != "" {
		return m.modelID
	}
	return m.modelDisplay
}

func modeName(mode string) string {
	switch mode {
	case preflight.CloudMode:
		return "Cloud"
	case preflight.HybridMode:
		return "Hybrid"
	}
	return "Local"
}

func (m ChatModel) runModeCommand(query string) (tea.Model, tea.Cmd) {
	if !m.supportsModelCommand() {
		m.messages = append(m.messages, Message{
			Role:    RoleError,
			Content: m.agentName + " does not support run modes (/mode) — only the gaia flagship agent does.",
		})
		m.updateViewport()
		return m, nil
	}
	read := m.readRunModes
	if read == nil {
		read = preflight.ReadRunModeState
	}
	state, err := read()
	if err != nil {
		m.messages = append(m.messages, Message{Role: RoleError, Content: "The run modes can't be read: " + err.Error()})
		m.updateViewport()
		return m, nil
	}
	current := m.currentMode(state)
	arg := modeCommandArg(query)
	if arg == "" {
		return m.statusNote(m.describeModes(state, current)), nil
	}
	refuse := func(why string) (tea.Model, tea.Cmd) {
		m.messages = append(m.messages, Message{Role: RoleError, Content: why})
		m.updateViewport()
		return m, nil
	}
	if arg != preflight.LocalMode && arg != preflight.HybridMode && arg != preflight.CloudMode {
		return refuse("'" + arg + "' is not a run mode. Use /mode local, /mode hybrid or /mode cloud.")
	}
	if arg == current {
		on := m.modelLabelFor(m.currentModel())
		if arg == preflight.HybridMode {
			on = hybridPair(state)
		}
		return m.statusNote("Already in " + modeName(arg) + " on " + on + "."), nil
	}
	if arg != preflight.LocalMode && lemonade.LocalOnly() {
		return refuse("Local only is on, so " + modeName(arg) + " can't be used. " + lemonade.LocalOnlyHint)
	}
	if arg == preflight.HybridMode && m.nativeAgent() {
		return refuse("Hybrid needs the Full-featured agent: Fast and light runs one model per chat, " +
			"so it can't hand a turn to the cloud. Restart with --agent-program gaiapy to use Hybrid.")
	}
	return m.submit(modelCommandPrefix + " " + state.ChatFor(arg))
}

// hybridPair names what Hybrid routes between: its own weak and strong models.
func hybridPair(state preflight.RunModeState) string {
	weak, strong := state.HybridModels()
	return modelLabel(weak) + ", with harder turns on " + modelLabel(strong)
}

// describeModes is `/mode` alone: every mode, which is in use, and what each runs.
func (m ChatModel) describeModes(state preflight.RunModeState, current string) string {
	lines := []string{"Run modes:"}
	for _, mode := range preflight.RunModes {
		label := ""
		if mode == preflight.HybridMode {
			label = hybridPair(state)
		} else {
			model := state.ChatFor(mode)
			if mode == current {
				model = m.currentModel()
			}
			label = m.modelLabelFor(model)
		}
		line := "  " + modeName(mode) + " · " + label
		if mode == current {
			line += "  (in use)"
		}
		lines = append(lines, line)
	}
	lines = append(lines,
		"Hybrid answers with its weak model and hands harder turns to its strong one; set both in the Agent UI under Settings › Run mode.",
		"Cloud and Hybrid move chat only; reading images, speech, image creation and documents stay on this PC.")
	if lemonade.LocalOnly() {
		lines = append(lines, "Local only is on, so Hybrid and Cloud can't be used. "+lemonade.LocalOnlyHint)
	} else {
		lines = append(lines, "Switch with /mode local, /mode hybrid or /mode cloud. Pick another model for a mode with /provider.")
	}
	return strings.Join(lines, "\n")
}

// modelLabelFor names a model the way the header does: a cloud model with its provider.
func (m ChatModel) modelLabelFor(model string) string { return modelLabel(model) }

func modelLabel(model string) string {
	if provider, name, ok := strings.Cut(model, "."); ok && lemonade.IsCloudID(model) {
		return lemonade.Label(provider) + " · " + name[strings.LastIndex(name, "/")+1:]
	}
	return model
}
