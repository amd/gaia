// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/providers"
)

// The flagship stdio server handles /model before running a model turn.
// Other agents can treat the literal command as a prompt.
const modelSwitchAgentID = "gaia"

// supportsModelCommand reports whether this session's agent understands
// `/model`. Checked before dispatch (see submit) so an unsupported agent gets
// an explicit refusal — the same shape as setFullAccess's capability check in
// fullaccess.go — instead of `/model` silently turning into a literal question.
func (m ChatModel) supportsModelCommand() bool {
	return m.agentID == modelSwitchAgentID
}

// isModelCommand reports whether a composed line is `/model` or `/model
// <id>`, so the composer routes it to a command dispatch instead of asking
// the agent a free-text question — mirrors isFullAccessCommand. Recognition is
// independent of supportsModelCommand: a line still LOOKS like a command on
// an agent that doesn't support it, and submit() answers that case with a
// refusal rather than falling through to a literal question either way.
func isModelCommand(query string) bool {
	trimmed := strings.TrimSpace(query)
	return trimmed == modelCommandPrefix ||
		strings.HasPrefix(trimmed, modelCommandPrefix+" ")
}

// modelCommandPrefix must match gaiapy.stdio.MODEL_COMMAND_PREFIX — the
// agent dispatches on the same literal.
const modelCommandPrefix = "/model"

// modelCommandArg is the id in `/model <id>`, or "" for a bare `/model`
// (which asks the agent to LIST models rather than switch to one).
func modelCommandArg(query string) string {
	return strings.TrimSpace(
		strings.TrimPrefix(strings.TrimSpace(query), modelCommandPrefix))
}

// refuseModelSwitch returns the reason `/model <id>` must not be sent to the
// agent at all, or "" when it should be.
//
// This is a PRE-flight check, not a replacement for the agent's own: the
// agent validates again (_switch_model in stdio.py) and is authoritative,
// because only it can enumerate the local models Lemonade actually has
// downloaded. What this catches is the two cases where a round-trip could
// only ever end in the same refusal, and where the round-trip itself is the
// problem — a switch turn against a wedged or Claude-only session can sit
// there for its full timeout before saying "no".
//
// It never rewrites the request into one that would work. Choosing a backend
// is the user's call; the refusal names both ways forward and stops.
func (m ChatModel) refuseModelSwitch(arg string) string {
	if arg == "" {
		return "" // a bare `/model` lists; there is nothing to validate
	}

	if m.nativeAgent() && client.IsClaudeModelID(arg) != m.claudeMode {
		return client.NativeClaudeUnavailable + " Nothing was switched: this session is still on " +
			m.currentModelName() + "."
	}
	if client.IsClaudeModelID(arg) {
		if _, ok := client.KnownClaudeModel(arg); ok {
			return ""
		}
		return "Unknown Claude model `" + arg + "`. Accepted ids: `" +
			strings.Join(client.ClaudeModelIDs(), "`, `") + "`. " +
			"There is no date suffix — it is `" + client.ExampleClaudeModelID + "`."
	}

	// A local id, and the last thing the agent said was that the local server
	// is not answering. Worth saying immediately — but ONCE.
	//
	// lemonadeUp is a cached snapshot: it is only ever written by a model-state
	// ping (canonical.go), which arrives at startup and after a successful
	// switch, so nothing refreshes it when the user starts Lemonade — via
	// /setup or in another terminal — and retries. A refusal that kept firing
	// off that stale snapshot would be a dead end no retry could ever clear,
	// which is the failure this whole change exists to remove. So the second
	// attempt goes through to the agent, which probes live (_lemonade_models)
	// and is the only authority on the answer.
	if m.lemonadeKnown && !m.lemonadeUp && !m.lemonadeDownRefused {
		where := lemonade.DisplayURL(m.lemonadeBaseURL)
		if where == "" {
			where = "its configured address"
		}
		// No launch command here. `lemonade-server serve` was dropped in
		// Lemonade 10.7 and the surviving forms differ per machine, so any
		// literal is wrong for someone (CLAUDE.md, "Never hardcode how
		// Lemonade is started"). The daemon owns the server now, so the real
		// next step is the background service — and `gaia daemon status`
		// exists on every machine, which is exactly the property the dead
		// command lacked.
		return "Cannot switch to local model `" + arg +
			"`: the Lemonade server was not reachable at " + where + ". " +
			"GAIA normally starts it for you — check the background service with " +
			"`gaia daemon status`, or use /setup, then send this again — the " +
			"retry re-checks. " + m.remoteAlternative() +
			" Nothing was switched — this session is still on " +
			m.currentModelName() + "."
	}
	return ""
}

// openModelPicker opens the provider panel, which lists only tested models and
// labels them, in place of an agent's raw model list.
func (m ChatModel) openModelPicker() (tea.Model, tea.Cmd) {
	panel := providers.New(m.lemonadeBaseURL, m.width, m.height).
		WithCurrent(providerOfBackend(m.modelBackend)).
		WithCurrentModel(m.modelID).
		WithMissingModels(m.missingModels)
	m.providerPanel = &panel
	m.palette.open = false
	return m, panel.Init()
}

// remoteAlternative names the other way forward, phrased for where the
// session actually is. "Stay remote" is only true if it already is remote —
// suggesting it to a local session both misreads the state and pushes
// off-machine inference at someone who may have no ANTHROPIC_API_KEY.
func (m ChatModel) remoteAlternative() string {
	if m.nativeAgent() {
		return "Or pick a cloud model with /provider."
	}
	if m.claudeMode {
		return "Or stay on Claude — this session already is."
	}
	return "Or move to Claude with `/model " + client.ExampleClaudeModelID +
		"`, which sends the conversation to Anthropic and needs ANTHROPIC_API_KEY."
}

// nativeAgent reports whether this session's agent is the C++ one (gaiacpp).
func (m ChatModel) nativeAgent() bool {
	c, ok := m.client.(interface{ Native() bool })
	return ok && c.Native()
}

// currentModelName names the model this session is on right now, for a
// message that has to say what did NOT change. Falls back to the launch
// flag's model before the agent's first ping (see renderModelChip for why
// that gap exists), and to a plain description when neither is known.
func (m ChatModel) currentModelName() string {
	if m.modelDisplay != "" {
		return m.modelDisplay
	}
	if m.launchClaudeModel != "" {
		return claudeLaunchName(m.launchClaudeModel)
	}
	if m.claudeMode {
		return "Claude"
	}
	return "its current model"
}
