// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"reflect"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/providers"
)

// The model a session runs on, remembered across launches.
//
// The host (root.FlagshipModel) can ask the chat to restore the choice saved by
// an earlier launch, or to confirm one just picked at the readiness gate. Either
// is one `/model` turn sent as the chat opens, so the agent — the only thing
// that can see what Lemonade actually serves — validates it.
//
// Only a switch the agent confirms counts. Every other ending — a refusal, an
// agent that died first, a turn the user stopped — is said in one line and the
// provider picker opens; the session is never quietly left on another model.

// StartupModelKind is what the opening `/model` turn is for.
type StartupModelKind int

const (
	_ StartupModelKind = iota // zero value: no startup turn
	// StartupRestore re-applies the choice saved by an earlier launch.
	StartupRestore
	// StartupPicked confirms a model picked at the readiness gate.
	StartupPicked
)

type startupModel struct {
	kind     StartupModelKind
	provider string
	model    string
	pending  bool // not sent yet
	inFlight bool // its turn has not ended
	pinged   bool // the agent reported its model during that turn
	began    time.Time
	// gateModel is the model the readiness gate loaded, which the header
	// falls back to when the restore does not take.
	gateModel string
	// confirmed is set when the agent switched to exactly this model;
	// warmNext then starts the warm-up (warmup.go) on it.
	confirmed bool
	warmNext  bool
	// unresolved is set when the turn ended any other way; Update reports it.
	unresolved bool
	// reason is the clause the failure line gives, when one is known.
	reason string
}

// savedChoice is a provider + model pair as the agent reported it.
type savedChoice struct {
	provider string
	model    string
}

type startupModelMsg struct{}

// WithStartupModel arms the opening `/model` turn for provider + model.
func (m ChatModel) WithStartupModel(kind StartupModelKind, provider, model string) ChatModel {
	model = strings.TrimSpace(model)
	if model == "" || (kind != StartupRestore && kind != StartupPicked) {
		m.startup = startupModel{}
		return m
	}
	m.startup = startupModel{kind: kind, provider: provider, model: model, pending: true}
	return m
}

// WithRelayedModel opens a daemon-relayed session on a cloud model. That
// transport sends the model with every turn and has no `/model` turn to confirm
// it with, so the header names it now and a gate pick is remembered here.
// Call after WithModelMemory.
func (m ChatModel) WithRelayedModel(kind StartupModelKind, provider, model string) ChatModel {
	m.startup = startupModel{}
	// The model id too, as a relayed switch sets it: /cost prices by it.
	m.modelID = model
	m.modelDisplay = model
	m.modelBackend = provider
	m.modelRemote = true
	if kind == StartupPicked {
		m.rememberModel(savedChoice{provider: provider, model: model})
	}
	return m
}

// WithModelMemory sets where a confirmed model switch is saved.
func (m ChatModel) WithModelMemory(save func(provider, model string) error) ChatModel {
	m.saveModel = save
	return m
}

// WithExpectedModel names, in the header, the model this session runs on
// until the agent's own model-state ping replaces it. With a startup turn
// pending that is the pending saved or picked model, for any provider: the
// gate's model is recorded for the refusal fallback, never shown. Without
// one it is the local model the readiness gate loaded. Ignored on a Claude
// launch, whose chip names the launch model instead.
func (m ChatModel) WithExpectedModel(id string) ChatModel {
	gate := strings.TrimSpace(id)
	if m.startup.pending && m.startup.model != "" {
		m.startup.gateModel = gate
		if m.claudeMode {
			return m
		}
		// Display only: modelID stays empty so the first ping is not mistaken
		// for an unrequested revert. This also overrides a name seeded from
		// the launch argv (applyLaunchClaude).
		m.modelDisplay = m.startup.model
		m.modelBackend = "lemonade"
		m.modelRemote = false
		if m.startup.provider != "" && m.startup.provider != "local" {
			m.modelBackend = m.startup.provider
			// Claude names its model through modelID once the ping lands;
			// marking it remote now would hide the pending name behind the
			// bare Claude chip (renderModelChip), so only the cloud
			// providers are remote here.
			m.modelRemote = m.startup.provider != "claude"
		}
		return m
	}
	if gate == "" || m.modelDisplay != "" || m.claudeMode {
		return m
	}
	m.modelDisplay = gate
	m.modelBackend = "lemonade"
	return m
}

func startupModelCmd() tea.Cmd { return func() tea.Msg { return startupModelMsg{} } }

// runStartupModel sends the opening `/model` turn.
func (m ChatModel) runStartupModel() (tea.Model, tea.Cmd) {
	if !m.startup.pending {
		return m, nil
	}
	m.startup.pending = false
	if !m.supportsModelCommand() {
		return m, nil
	}
	m.startup.inFlight = true
	m.startup.began = time.Now()
	if sw, ok := m.relayedSwitcher(); ok {
		// Answered by relayedSwitchMsg, not a turn.
		return m.switchRelayedModel(sw, m.startup.model)
	}
	updated, cmd := m.submit(modelCommandPrefix + " " + m.startup.model)
	next := updated.(ChatModel)
	if next.streaming {
		return next, cmd
	}
	// Refused before any turn started (an id this build does not accept):
	// that refusal is the reason, shown the same way an agent's would be.
	next.startup.inFlight = false
	detail := ""
	if n := len(next.messages); n > 0 && next.messages[n-1].Role == RoleError {
		detail = next.messages[n-1].Content
		next.messages = next.messages[:n-1]
	}
	next.startup.reason = startupFailureReason(next.startup.provider, next.startup.model, detail)
	return next.startupRefused()
}

// endStartupTurn records that the opening turn is over. Called from every
// path that ends a turn, so none can leave it looking in flight.
func (m *ChatModel) endStartupTurn(reason string) {
	if !m.startup.inFlight {
		return
	}
	m.startup.inFlight = false
	if m.startup.confirmed {
		return
	}
	m.startup.unresolved = true
	if m.startup.reason == "" {
		m.startup.reason = reason
	}
}

// startupRefused reports a restore or pick that did not take, and hands the
// choice back to the user.
func (m ChatModel) startupRefused() (ChatModel, tea.Cmd) {
	m.startup.unresolved = false
	// No ping during the turn replaced the restore target, so name what is
	// actually loaded. pinged, not modelID: a launch argv can seed modelID
	// before any ping arrives (applyLaunchClaude).
	if !m.startup.pinged && m.startup.gateModel != "" && m.modelDisplay == m.startup.model {
		m.modelDisplay = m.startup.gateModel
		m.modelBackend = "lemonade"
		m.modelRemote = false
	}
	m.messages = append(m.messages, Message{Role: RoleError, Content: startupFailureLine(m.startup)})
	panel := providers.New(m.lemonadeBaseURL, m.width, m.height)
	m.providerPanel = &panel
	m.palette.open = false
	m.updateViewport()
	return m, panel.Init()
}

// rememberModel saves a switch the agent confirmed. A failed save is said, not
// swallowed: next launch would otherwise come back on a different model.
func (m *ChatModel) rememberModel(choice savedChoice) {
	if m.saveModel == nil || choice.model == "" {
		return
	}
	before, _, readErr := preflight.ReadHarnessSetup()
	if err := m.saveModel(choice.provider, choice.model); err != nil {
		m.messages = append(m.messages, Message{
			Role:    RoleError,
			Content: "This model will not be remembered for the next launch: " + err.Error(),
		})
		return
	}
	after, _, err := preflight.ReadHarnessSetup()
	if readErr != nil || err != nil {
		return // /features and the launch gate report settings that can't be read
	}
	if line := featuresMoved(before, after, m.featureHarness()); line != "" {
		m.messages = append(m.messages, Message{Role: RoleStatus, Content: line})
	}
	if !reflect.DeepEqual(before.LaunchParts(), after.LaunchParts()) {
		m.featuresRestart = m.agentProgramHost
	}
}

// providerOfBackend maps a ping's model_backend onto the provider names the
// picker and config use.
func providerOfBackend(backend string) string {
	if backend == "" || backend == "lemonade" {
		return "local"
	}
	return backend
}

// choiceLabel names a saved choice the way the header does.
func choiceLabel(provider, model string) string {
	switch provider {
	case "claude":
		return claudeLaunchName(model)
	case "", "local":
		return model
	}
	if lemonade.IsHybridID(model) {
		return hybridLabel()
	}
	return lemonade.Label(provider) + " · " + strings.TrimPrefix(model, provider+".")
}

// hybridLabel names hybrid with where its turns run: cloud when any of its
// models is, local when all are on this PC.
func hybridLabel() string {
	name := lemonade.Label(lemonade.HybridProvider)
	cloud, err := lemonade.HybridCloudModels()
	switch {
	case err != nil:
		// The switch itself reports the broken config; the label can't say.
		return name
	case len(cloud) == 0:
		return name + " (local)"
	}
	return name + " (cloud)"
}

// startupFailureLine is the one line shown when the opening switch did not take.
func startupFailureLine(s startupModel) string {
	lead := "Couldn't restore your last model, "
	if s.kind == StartupPicked {
		lead = "Couldn't switch to "
	}
	reason := s.reason
	if reason == "" {
		reason = "the agent did not confirm the switch"
	}
	return lead + choiceLabel(s.provider, s.model) + ": " + reason +
		". Pick a model to continue, now or later with /provider."
}

// startupFailureReason turns the agent's refusal into a clause a user can act on.
func startupFailureReason(provider, model, detail string) string {
	switch {
	case strings.Contains(detail, "not reachable"):
		return "the Lemonade server is not answering"
	case strings.Contains(detail, "Unknown Lemonade model"):
		if provider == "" || provider == "local" {
			if lemonade.CouldBeCloudID(model) {
				return lemonade.NotFoundReason
			}
			return "it is not downloaded"
		}
		return lemonade.Label(provider) + " does not list it — the key may be missing or the provider is not connected"
	case strings.Contains(detail, "ANTHROPIC_API_KEY"):
		return "ANTHROPIC_API_KEY is not set"
	}
	reason := strings.TrimSpace(detail)
	if i := strings.Index(reason, ". "); i > 0 {
		reason = reason[:i]
	}
	reason = strings.TrimSuffix(reason, ".")
	if reason == "" {
		return "the agent refused it"
	}
	return truncateRunes(reason, 160)
}
