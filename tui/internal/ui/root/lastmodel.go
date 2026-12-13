// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"strings"
	"sync"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// lastModel is the flagship's remembered choice, shared by every copy Bubble
// Tea makes of the model so a switch confirmed in chat is what an /agents
// switch back to the flagship restores.
type lastModel struct {
	mu       sync.Mutex
	provider string
	model    string
}

func (l *lastModel) get() (provider, model string) {
	if l == nil {
		return "", ""
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.provider, l.model
}

func (l *lastModel) set(provider, model string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.provider, l.model = provider, model
}

// WithSavedModel restores the model an earlier launch chose. It is kept apart
// from --model: only the flagship can switch models, so another agent must
// never be launched on it.
func (m FlagshipModel) WithSavedModel(saved preflight.LastModel) FlagshipModel {
	if m.last == nil {
		m.last = &lastModel{}
	}
	if saved.Set() {
		m.last.set(providerOf(saved.Provider, saved.Model), saved.Model)
	}
	return m
}

// WithModelMemory sets where a model switch the agent confirmed is saved.
func (m FlagshipModel) WithModelMemory(save func(provider, model string) error) FlagshipModel {
	if m.last == nil {
		m.last = &lastModel{}
	}
	last := m.last
	m.saveModel = func(provider, model string) error {
		last.set(provider, model)
		if save == nil {
			return nil
		}
		return save(provider, model)
	}
	return m
}

// WithLaunchNotice carries a status line into the first chat frame.
func (m FlagshipModel) WithLaunchNotice(text string) FlagshipModel {
	m.launchNotice = text
	return m
}

// WithLaunchTime carries process start into the first chat, whose ready
// line counts from it. WithStartupModel hands it over once and clears it,
// so an /agents switch does not recount the whole session.
func (m FlagshipModel) WithLaunchTime(t time.Time) FlagshipModel {
	m.launchTime = t
	return m
}

// restartLaunchClock drops time spent waiting on the user at a prompt that
// resolves before the first chat exists (a gate pick, the session picker):
// ready time measures launch work, not deliberation. Work after the answer,
// downloads included, still counts. A no-op once the first chat has taken
// the clock (or when none was set).
func (m *FlagshipModel) restartLaunchClock() {
	if !m.launchTime.IsZero() {
		m.launchTime = time.Now()
	}
}

// restoring reports the saved choice to restore for agent, if any. Explicit
// launch flags (--model, --use-claude) and a gate pick win over it.
func (m FlagshipModel) restoring(agent catalog.Agent) (provider, model string, ok bool) {
	if agent.ID != catalog.FlagshipID || m.model != "" || m.useClaude {
		return "", "", false
	}
	provider, model = m.last.get()
	return provider, model, model != ""
}

// providerOf trusts the model id over a stored provider it contradicts, so a
// hand-edited config cannot send a Claude id to Lemonade or the reverse.
func providerOf(provider, model string) string {
	switch {
	case client.IsClaudeModelID(model):
		return "claude"
	case lemonade.IsCloudID(model):
		return strings.SplitN(model, ".", 2)[0]
	case provider == "claude" || provider == "fireworks" || provider == "amd":
		return "local"
	}
	return provider
}

// launchModel is the model agent is started on. A saved cloud model is started
// directly: the gate then skips the local chat load, and the header names it at
// once. A saved local or Claude model is applied by the opening /model turn
// instead, so a deleted model or a missing key reaches the chat's one-line
// refusal rather than halting the launch at the gate.
func (m FlagshipModel) launchModel(agent catalog.Agent) string {
	if _, model, ok := m.restoring(agent); ok && lemonade.IsCloudID(model) {
		return model
	}
	return m.model
}

// pickedAtGate records a model chosen in the gate's provider panel, so the
// chat confirms it with the agent and remembers it.
func (m FlagshipModel) pickedAtGate(id string) FlagshipModel {
	m.startupKind = chat.StartupPicked
	m.startupProvider = "local"
	if lemonade.IsCloudID(id) {
		m.startupProvider = strings.SplitN(id, ".", 2)[0]
	}
	m.startupModel = id
	return m
}

// withStartupModel hands the chat its opening /model turn and memory. A gate
// pick is consumed by the launch that uses it.
func (m *FlagshipModel) withStartupModel(agent catalog.Agent, c chat.ChatModel, expected string) chat.ChatModel {
	c = c.WithModelMemory(m.saveModel).WithLaunchTime(m.launchTime)
	m.launchTime = time.Time{}
	launched := m.launchModel(agent)
	var (
		kind            chat.StartupModelKind
		provider, model string
	)
	switch {
	case m.startupKind == chat.StartupPicked && agent.ID == catalog.FlagshipID:
		kind, provider, model = chat.StartupPicked, m.startupProvider, m.startupModel
		// The pick did its job; from here the remembered choice (which the
		// pick becomes once confirmed) decides, and no other agent gets it.
		if m.model == m.startupModel {
			m.model = ""
		}
	default:
		if p, id, ok := m.restoring(agent); ok {
			kind, provider, model = chat.StartupRestore, p, id
		}
	}
	m.startupKind = 0
	m.startupProvider, m.startupModel = "", ""
	switch {
	case kind != 0 && agent.Transport == catalog.TransportDaemon &&
		model == launched && lemonade.IsCloudID(model):
		// The client already runs on this model, and the gate checked it.
		return c.WithRelayedModel(kind, provider, model)
	case kind != 0:
		c = c.WithStartupModel(kind, provider, model)
	}
	return c.WithExpectedModel(expected)
}
