// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/ui/developer"
	"github.com/charmbracelet/x/ansi"
)

func TestDeveloperCommandOpensTheDeveloperScreen(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", t.TempDir()+"/config.json")
	t.Setenv("GAIA_DEVELOPER_MODE", "")
	m, _ := newTestModel(t)
	m.agentID = setupAgentID
	updated, _ := m.submit(developerCommand)
	m = updated.(ChatModel)

	if m.developerPanel == nil {
		t.Fatal("/developer must open the Developer screen")
	}
	if got := ansi.Strip(m.View()); !strings.Contains(got, "Developer mode") {
		t.Fatalf("the open screen must be what is drawn:\n%s", got)
	}
	if m.ControlSnapshot().Overlay != "developer" {
		t.Errorf("the control API must name the overlay, got %q", m.ControlSnapshot().Overlay)
	}
	if m.Idle() {
		t.Error("a chat with the Developer screen open is not idle")
	}

	closed, _ := m.Update(developer.ClosedMsg{})
	if closed.(ChatModel).developerPanel != nil {
		t.Fatal("closing must return to the chat")
	}
}

func TestDeveloperCommandIsFlagshipOnly(t *testing.T) {
	m, _ := newTestModel(t)
	m.agentID = "notes"
	if m.availableCommandSet()[developerCommand] {
		t.Error("/developer must not be offered for another agent")
	}
	updated, _ := m.submit(developerCommand)
	m = updated.(ChatModel)
	if m.developerPanel != nil || m.messages[len(m.messages)-1].Role != RoleError {
		t.Fatal("another agent must get a refusal, not the screen")
	}
}

func TestDeveloperCommandIsInThePaletteForTheFlagship(t *testing.T) {
	m, _ := newTestModel(t)
	m.agentID = setupAgentID
	if !m.availableCommandSet()[developerCommand] {
		t.Fatal("/developer must be offered for the flagship")
	}
}
