// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package root

import (
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/providers"
	"github.com/amd/gaia/tui/internal/ui/sessions"
)

const flashID = "fireworks.deepseek-v4p1-flash"

var savedFlash = preflight.LastModel{Provider: "fireworks", Model: flashID}

// launchedModel is the --model the agent child was built with.
func launchedModel(t *testing.T, m FlagshipModel) string {
	t.Helper()
	c, ok := m.chatClient.c.(interface{ ModelAtLaunch() string })
	if !ok {
		t.Fatalf("client %T cannot report its launch model", m.chatClient.c)
	}
	return c.ModelAtLaunch()
}

func headerOf(m FlagshipModel) string {
	sized, _ := m.chat.Update(tea.WindowSizeMsg{Width: 120, Height: 30})
	return strings.SplitN(ansi.Strip(sized.View()), "\n", 2)[0]
}

func TestSavedLemonadeModelIsWhatTheFlagshipStartsOn(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	m := NewFlagshipModel(agent, false).WithSavedModel(savedFlash)
	// The gate checks the restored model: a cloud one skips the local load.
	if opts := m.localOptions(agent); opts.Model != flashID || opts.ClaudeMode {
		t.Fatalf("readiness would check %+v, not the restored model", opts)
	}
	updated, _ := m.launchAgent(agent, true)
	m = updated.(FlagshipModel)
	if got := launchedModel(t, m); got != flashID {
		t.Fatalf("agent started on %q, not the restored model", got)
	}
	if h := headerOf(m); !strings.Contains(h, "Fireworks AI · deepseek-v4p1-flash") {
		t.Fatalf("header does not name the restored model: %q", h)
	}
}

func TestExplicitFlagsWinOverTheSavedModel(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	for name, m := range map[string]FlagshipModel{
		"--model":      NewFlagshipModel(agent, false).WithModel("Qwen3-4B-GGUF"),
		"--use-claude": NewFlagshipModel(agent, false).WithClaude(true, "claude-sonnet-5"),
	} {
		t.Run(name, func(t *testing.T) {
			m = m.WithSavedModel(savedFlash)
			if _, _, ok := m.restoring(agent); ok || m.launchModel(agent) == flashID {
				t.Fatal("a launch flag lost to the saved choice")
			}
		})
	}
}

// The restored model belongs to the flagship. Another agent started on it
// would run the wrong model (daemon) or refuse to start (subprocess).
func TestSavedModelNeverReachesAnotherAgent(t *testing.T) {
	other := fixtureAgent(t, "other")
	m := NewFlagshipModel(fixtureAgent(t, catalog.FlagshipID), false).WithSavedModel(savedFlash)
	if got := m.launchModel(other); got != "" {
		t.Fatalf("another agent would launch on %q", got)
	}
	if opts := m.localOptions(other); opts.Model != "" {
		t.Fatalf("another agent's gate would check %q", opts.Model)
	}
	updated, _ := m.launchAgent(other, true)
	m = updated.(FlagshipModel)
	if got := launchedModel(t, m); got != "" {
		t.Fatalf("another agent started on %q", got)
	}
}

// Switching back to the flagship restores the latest confirmed choice, not the
// one read at launch.
func TestSwitchingBackRestoresTheLatestConfirmedChoice(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	var saved []string
	m := NewFlagshipModel(agent, false).
		WithModelMemory(func(_, model string) error { saved = append(saved, model); return nil }).
		WithSavedModel(savedFlash)
	m.saveModel("amd", "amd.gpt-4.1") // what the chat calls after a confirmed /model
	if len(saved) != 1 {
		t.Fatal("a confirmed switch was not written through")
	}
	updated, _ := m.launchAgent(agent, true)
	m = updated.(FlagshipModel)
	if got := launchedModel(t, m); got != "amd.gpt-4.1" {
		t.Fatalf("relaunched on %q, want the latest confirmed choice", got)
	}
}

// A saved local or Claude model is switched to by the opening /model turn, so
// a deleted model or a missing key reaches the chat's one-line refusal instead
// of halting the launch at the gate.
func TestSavedLocalAndClaudeModelsAreAppliedByTheAgentNotTheGate(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	for _, saved := range []preflight.LastModel{
		{Provider: "claude", Model: "claude-sonnet-5"},
		{Provider: "local", Model: "Qwen3-4B-GGUF"},
	} {
		t.Run(saved.Model, func(t *testing.T) {
			m := NewFlagshipModel(agent, false).WithSavedModel(saved)
			if m.launchModel(agent) != "" || m.useClaude {
				t.Fatal("the agent must start on its default and switch after")
			}
			if opts := m.localOptions(agent); opts.Model != "" || opts.ClaudeMode {
				t.Fatalf("the gate must check what the agent starts on, got %+v", opts)
			}
			if _, model, ok := m.restoring(agent); !ok || model != saved.Model {
				t.Fatal("the choice must still be restored by the opening /model turn")
			}
		})
	}
}

func TestTheModelIDWinsOverAContradictingProvider(t *testing.T) {
	for _, tc := range []struct{ provider, model, want string }{
		{"fireworks", "claude-sonnet-5", "claude"},
		{"claude", "Gemma-4-E4B-it-GGUF", "local"},
		{"local", "amd.gpt-4.1", "amd"},
		{"acme", "acme-model", "acme"},
	} {
		if got := providerOf(tc.provider, tc.model); got != tc.want {
			t.Errorf("providerOf(%q, %q) = %q, want %q", tc.provider, tc.model, got, tc.want)
		}
	}
}

// A gate pick is for the launch it was made on. After that the remembered
// choice decides — including one changed in chat — and no other agent gets it.
func TestAGatePickDoesNotOutliveItsLaunch(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	m := NewFlagshipModel(agent, false).WithModelMemory(nil)
	m.model = "amd.gpt-4.1"
	m = m.pickedAtGate("amd.gpt-4.1")
	updated, _ := m.launchAgent(agent, true)
	m = updated.(FlagshipModel)
	if got := launchedModel(t, m); got != "amd.gpt-4.1" {
		t.Fatalf("the pick was not launched: %q", got)
	}
	m.saveModel("fireworks", flashID) // a later /model switch in chat
	if got := m.launchModel(fixtureAgent(t, "other")); got != "" {
		t.Fatalf("another agent would launch on %q", got)
	}
	if got := m.launchModel(agent); got != flashID {
		t.Fatalf("switching back relaunches on %q, want the latest confirmed choice", got)
	}
}

func TestAPickAtTheGateIsHandedToTheChat(t *testing.T) {
	m := providerBlockedRoot(t)
	panel := providers.New("", 80, 24)
	m.providerPanel = &panel
	updated, _ := m.Update(providers.SelectedMsg{ID: "amd.gpt-4.1"})
	m = updated.(FlagshipModel)
	defer m.preflight.Cancel()
	if m.startupProvider != "amd" || m.startupModel != "amd.gpt-4.1" {
		t.Fatalf("gate pick not handed on: provider=%q model=%q", m.startupProvider, m.startupModel)
	}
}

// The process launch time is handed to the first chat once, at the same seam
// as the startup turn and gate model. Clearing the root copy here is what
// stops an /agents switch back to the flagship from counting the whole
// session as its warm-up; the chat-side consumption itself is covered in
// chat's warmup tests.
func TestLaunchTimeIsHandedToTheFirstChatOnce(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	launch := time.Now().Add(-9 * time.Second)
	m := NewFlagshipModel(agent, false).WithLaunchTime(launch)
	if !m.launchTime.Equal(launch) {
		t.Fatalf("launchTime = %v, want %v", m.launchTime, launch)
	}
	updated, _ := m.launchAgent(agent, true)
	m = updated.(FlagshipModel)
	if !m.launchTime.IsZero() {
		t.Fatalf("launchTime must be consumed by the first chat, still %v", m.launchTime)
	}
	m2 := NewFlagshipModel(agent, false)
	if !m2.launchTime.IsZero() {
		t.Fatalf("a model with no launch time set must stay zero, got %v", m2.launchTime)
	}
}

// A prompt the user answers before the first chat exists must not count as
// launch work: resolving it restarts the launch clock at answer time, so
// gate work and downloads after the answer still count. The session picker
// cases drive the root SelectedMsg/ClosedMsg handlers with a chat already
// present (the handler level), because a pre-chat pick is consumed by
// launchAgent before the chat's clock can be observed from this package.
func TestInteractivePromptsRestartTheLaunchClock(t *testing.T) {
	past := time.Now().Add(-2 * time.Minute)
	assertRestarted := func(t *testing.T, m FlagshipModel, before, after time.Time) {
		t.Helper()
		if m.launchTime.Before(before) || m.launchTime.After(after) {
			t.Fatalf("launchTime = %v, want reset to answer time in [%v, %v] (was %v)",
				m.launchTime, before, after, past)
		}
	}

	t.Run("gate provider pick", func(t *testing.T) {
		m := providerBlockedRoot(t).WithLaunchTime(past)
		next, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("p")})
		m = next.(FlagshipModel)
		before := time.Now()
		next, _ = m.Update(providers.SelectedMsg{ID: "amd.gpt-4.1"})
		m = next.(FlagshipModel)
		defer m.preflight.Cancel()
		after := time.Now()
		assertRestarted(t, m, before, after)
		if m.startupModel == "" {
			t.Fatal("the pick was not handed on")
		}
	})

	t.Run("gate provider panel closed", func(t *testing.T) {
		m := providerBlockedRoot(t).WithLaunchTime(past)
		next, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("p")})
		m = next.(FlagshipModel)
		before := time.Now()
		next, _ = m.Update(providers.ClosedMsg{})
		m = next.(FlagshipModel)
		defer m.preflight.Cancel()
		assertRestarted(t, m, before, time.Now())
	})

	t.Run("gate chat choice", func(t *testing.T) {
		agent := catalog.Agent{ID: catalog.FlagshipID, Name: "GAIA"}
		m := NewFlagshipModel(agent, false).WithLaunchTime(past)
		m.preflight = &preflight.Model{}
		m.pending = &agent
		m.activeView = viewPreflight
		before := time.Now()
		next, _ := m.Update(preflight.ChatChosenMsg{AgentID: catalog.FlagshipID, Provider: "fireworks"})
		m = next.(FlagshipModel)
		assertRestarted(t, m, before, time.Now())
		if m.chatChoice != "fireworks" {
			t.Fatalf("chatChoice = %q, want the choice kept", m.chatChoice)
		}
	})

	t.Run("session picker choice", func(t *testing.T) {
		m, _ := sessionChat(t)
		m = m.WithLaunchTime(past)
		s := sessionstore.Session{ID: m.SessionID()}
		before := time.Now()
		next, _ := m.Update(sessions.SelectedMsg{Session: s})
		m = next.(FlagshipModel)
		assertRestarted(t, m, before, time.Now())
	})

	t.Run("session picker stop and switch", func(t *testing.T) {
		// The reopen hands the clock to the new chat at once, so the
		// restart is asserted on what the chat received: deliberation
		// before the answer must not reach it.
		m, dir := sessionChat(t)
		s := seedSession(t, dir, "abcdef99", "Other session", false, sessionstore.Turn{User: "q", Answer: "a"})
		m = m.WithLaunchTime(past)
		before := time.Now()
		next, _ := m.Update(sessions.StopAndSwitchMsg{Session: s})
		m = next.(FlagshipModel)
		if m.chat == nil {
			t.Fatal("stop-and-switch did not reopen a chat")
		}
		if got := m.chat.LaunchTime(); got.Before(before) || got.After(time.Now()) {
			t.Fatalf("chat launchTime = %v, want reset to answer time in [%v, %v] (was %v)",
				got, before, time.Now(), past)
		}
	})

	t.Run("session picker closed", func(t *testing.T) {
		m, _ := sessionChat(t)
		m = m.WithLaunchTime(past)
		before := time.Now()
		next, _ := m.Update(sessions.ClosedMsg{})
		m = next.(FlagshipModel)
		assertRestarted(t, m, before, time.Now())
	})
}

func TestHeaderNamesTheModelTheGateLoaded(t *testing.T) {
	agent := fixtureAgent(t, catalog.FlagshipID)
	m := NewFlagshipModel(agent, false)
	m.gateChatModel = "Gemma-4-E4B-it-GGUF"
	updated, _ := m.launchAgent(agent, true)
	m = updated.(FlagshipModel)
	if h := headerOf(m); !strings.Contains(h, "│ Local · Gemma-4-E4B-it-GGUF") {
		t.Fatalf("a local session's header must name its model before the first message: %q", h)
	}
}
