// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// autoClient is an agent that may have Auto; modes logs every switch it was sent.
type autoClient struct {
	permissionClient
	modes   []string
	refused bool
}

func (c *autoClient) SetAuto(enabled bool) error {
	if c.refused {
		return errors.New("pipe closed")
	}
	c.modes = append(c.modes, map[bool]string{true: "auto on", false: "auto off"}[enabled])
	return nil
}

var _ client.AutoSetter = (*autoClient)(nil)

func offers(modes ...string) event.CanonicalStatusEvent {
	return event.CanonicalStatusEvent{Type: "status", ModelID: "m", ModelDisplay: "m", ModelBackend: "lemonade",
		PermissionModes: modes}
}

func autoChat(t *testing.T) (ChatModel, *autoClient) {
	t.Helper()
	t.Chdir(t.TempDir())
	c := &autoClient{}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 110, 32
	return m, c
}

func wantPermission(t *testing.T, m ChatModel, want permissionMode) {
	t.Helper()
	if got := m.permissionMode(); got != want {
		t.Fatalf("in %s mode, want %s", got.label(), want.label())
	}
}

func TestANewSessionTakesAutoOnceTheAgentOffersIt(t *testing.T) {
	m, c := autoChat(t)
	m = m.StartUnasked()
	wantPermission(t, m, modeAcceptEdits)
	if len(c.modes) != 0 {
		t.Fatal("auto was sent to an agent that has not said it has it")
	}
	m = feed(t, m, offers("ask", "accept_edits", "auto", "full_access"))
	wantPermission(t, m, modeAuto)
	if m.acceptEdits || !strings.Contains(plainFrame(m), "⏵⏵ auto (shift+tab)") {
		t.Errorf("auto must replace accept edits and be on screen:\n%s", plainFrame(m))
	}
}

func TestAutoIsNotTakenWhereItMayNotBe(t *testing.T) {
	t.Run("the agent has none", func(t *testing.T) {
		m, c := autoChat(t)
		m = feed(t, m.StartUnasked(), offers("ask", "accept_edits", "full_access"))
		wantPermission(t, m, modeAcceptEdits)
		if len(c.modes) != 0 {
			t.Error("sent a mode the agent does not know")
		}
	})
	t.Run("the session started in ask", func(t *testing.T) {
		m, _ := autoChat(t)
		wantPermission(t, feed(t, m, offers("auto")), modeAsk)
	})
	t.Run("the person chose first", func(t *testing.T) {
		m, _ := autoChat(t)
		m = shiftTab(t, m.StartUnasked())
		m = shiftTab(t, m) // ask again, then accept edits
		for m.permissionMode() != modeAcceptEdits {
			m = shiftTab(t, m)
		}
		wantPermission(t, feed(t, m, offers("auto")), modeAcceptEdits)
	})
	t.Run("the switch fails", func(t *testing.T) {
		m, c := autoChat(t)
		c.refused = true
		wantPermission(t, feed(t, m.StartUnasked(), offers("auto")), modeAcceptEdits)
	})
}

func TestShiftTabReachesAndLeavesAuto(t *testing.T) {
	m, c := autoChat(t)
	m = feed(t, m, offers("auto"))
	m = shiftTab(t, m)
	wantPermission(t, m, modeAcceptEdits)
	m = shiftTab(t, m)
	wantPermission(t, m, modeAuto)
	m = shiftTab(t, m) // full access explains itself first
	wantPermission(t, m, modeAsk)
	if got := strings.Join(c.modes, ","); got != "auto on,auto off" {
		t.Errorf("the agent was sent %q", got)
	}
}

// A replaced agent keeps the mode: auto comes back once the new one offers it,
// and a person's accept edits is not turned into auto.
func TestARestartKeepsAuto(t *testing.T) {
	old, _ := autoChat(t)
	old = feed(t, old.StartUnasked(), offers("auto"))
	m, _ := autoChat(t)
	m = m.WithModeOf(old, true)
	wantPermission(t, m, modeAcceptEdits)
	wantPermission(t, feed(t, m, offers("auto")), modeAuto)

	picked, _ := autoChat(t)
	picked = shiftTab(t, picked)
	m, _ = autoChat(t)
	wantPermission(t, feed(t, m.WithModeOf(picked, true), offers("auto")), modeAcceptEdits)
}

func enterFullAccess(t *testing.T, m ChatModel) ChatModel {
	t.Helper()
	for _, command := range []string{"/full-access", "/full-access confirm"} {
		next, _ := m.submit(command)
		m = next.(ChatModel)
	}
	wantPermission(t, m, modeFullAccess)
	return m
}

func TestLeavingFullAccessClearsThePreviousMode(t *testing.T) {
	for _, tc := range []struct {
		name, exit string
		automatic  bool
	}{
		{"off", "/full-access off", true},
		{"toggle", "/full-access", true},
		{"shortcut", "Shift+Tab", true},
		{"legacy", "/full-access off", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m, c := autoChat(t)
			ping := offers("ask", "accept_edits", "full_access")
			var wantAuto []string
			if tc.automatic {
				ping = offers("auto")
				wantAuto = []string{"auto on", "auto off"}
			}
			m = enterFullAccess(t, feed(t, m.StartUnasked(), ping))
			if tc.exit == "Shift+Tab" {
				m = shiftTab(t, m)
			} else {
				next, _ := m.submit(tc.exit)
				m = next.(ChatModel)
			}
			wantPermission(t, m, modeAsk)
			if !slices.Equal(c.modes, wantAuto) || !slices.Equal(c.fullAccessCalls, []bool{true, false}) ||
				!slices.Equal(c.acceptEditsCalls, []bool{true, false}) {
				t.Errorf("auto %v, full access %v, accept edits %v", c.modes, c.fullAccessCalls, c.acceptEditsCalls)
			}
			if !strings.Contains(lastNote(m), "Full access off") || !strings.Contains(plainFrame(m), "ask mode (shift+tab)") {
				t.Errorf("the notice and status bar must agree: %s", plainFrame(m))
			}
			restarted, _ := autoChat(t)
			wantPermission(t, feed(t, restarted.WithModeOf(m, true), offers("auto")), modeAsk)
		})
	}
}

func TestFullAccessOffCancelsAPendingAutoDefault(t *testing.T) {
	m, c := autoChat(t)
	m = enterFullAccess(t, m.StartUnasked())
	next, _ := m.submit("/full-access off")
	m = feed(t, next.(ChatModel), offers("auto"))
	wantPermission(t, m, modeAsk)
	if m.wantsAuto || len(c.modes) != 0 {
		t.Errorf("a late status must not restore Auto: %v", c.modes)
	}
}

func TestLeavingFullAccessReportsAFailedAutoSwitch(t *testing.T) {
	m, c := autoChat(t)
	m = enterFullAccess(t, feed(t, m.StartUnasked(), offers("auto")))
	c.refused = true
	next, _ := m.submit("/full-access off")
	m = next.(ChatModel)
	wantPermission(t, m, modeAuto)
	if !strings.Contains(lastNote(m), "pipe closed") || strings.Contains(plainFrame(m), "you will be asked again") {
		t.Errorf("failed to turn off Auto: %s", plainFrame(m))
	}
}

func trustChat(t *testing.T) (ChatModel, *autoClient) {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(home, "config.json"))
	t.Setenv("GAIA_PROJECT_ROOT", "")
	t.Setenv("GAIA_AGENT_CHILD", "")
	m, c := autoChat(t)
	for _, name := range []string{"package.json", "AGENTS.md"} {
		if err := os.WriteFile(name, []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return m, c
}

func TestTrustNoticeBeforeAndAfterTheFirstStatus(t *testing.T) {
	for _, tc := range []struct {
		name   string
		before bool
		ping   event.CanonicalStatusEvent
		want   permissionMode
		note   string
	}{
		{"early", true, offers("auto"), modeAuto, "checks for Auto"},
		{"ready", false, offers("auto"), modeAuto, "routine work"},
		{"early legacy", true, offers(), modeAcceptEdits, "checks for Auto"},
		{"ready legacy", false, offers(), modeAcceptEdits, "Commands still ask"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m, c := trustChat(t)
			folder, err := os.Getwd()
			if err != nil {
				t.Fatal(err)
			}
			project := preflight.ReadStartMode(folder).AskTrust
			if project == nil {
				t.Fatal("expected a project trust question")
			}
			m = m.AskingTrust(*project)
			m.modelID = tc.ping.ModelID // A launch flag can name it before the agent answers.
			if !tc.before {
				m = feed(t, m, tc.ping)
			}
			next, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'y'}})
			m = next.(ChatModel)
			if tc.before {
				wantPermission(t, m, modeAcceptEdits)
				m = feed(t, m, tc.ping)
			}
			wantPermission(t, m, tc.want)
			if note := lastNote(m); !strings.Contains(note, tc.note) ||
				(tc.want == modeAuto && strings.Contains(note, "Commands still ask")) {
				t.Errorf("trust notice %q does not describe %s", note, tc.want.label())
			}
			if tc.want == modeAcceptEdits && len(c.modes) != 0 {
				t.Errorf("sent Auto to an older engine: %v", c.modes)
			}
		})
	}
}

func TestTrustKeepsAnExplicitAcceptEditsChoice(t *testing.T) {
	m, c := trustChat(t)
	m = shiftTab(t, feed(t, m, offers("auto")))
	next, _ := m.submit("/trust")
	m = feed(t, next.(ChatModel), offers("auto"))
	wantPermission(t, m, modeAcceptEdits)
	if len(c.modes) != 0 || !strings.Contains(lastNote(m), "Commands still ask") {
		t.Errorf("unexpected controls %v or notice %q", c.modes, lastNote(m))
	}
}

func TestTheCardSaysWhyAutoAsks(t *testing.T) {
	m, _ := autoChat(t)
	m.streaming = true
	for name, full := range map[string]string{"short": "", "long": strings.Repeat("echo one more line\n", 80)} {
		call := issueTestRunCall()
		call.AutoReason = "It would push over\x1b[2J other people's work."
		call.FullSummary = full
		if frame := plainFrame(feed(t, m, call)); !strings.Contains(frame, "Auto stopped to ask: It would push over other people's work.") {
			t.Errorf("%s card gives no reason:\n%s", name, frame)
		}
	}
}
