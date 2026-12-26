// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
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
