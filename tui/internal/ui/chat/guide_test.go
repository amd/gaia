// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"
)

func runGuide(t *testing.T, query string) (ChatModel, bool) {
	t.Helper()
	m := newTestChat(t)
	m.streaming = false
	updated, cmd := m.submit(query)
	return updated.(ChatModel), cmd != nil
}

func guideNote(t *testing.T, m ChatModel) string {
	t.Helper()
	if len(m.messages) == 0 {
		t.Fatal("/guide added nothing to the chat")
	}
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleStatus {
		t.Fatalf("/guide added a %v line, want a status note: %q", last.Role, last.Content)
	}
	return last.Content
}

func TestGuideShowsTheAddressAndOpensTheBrowser(t *testing.T) {
	t.Setenv("SSH_CONNECTION", "")
	t.Setenv("SSH_TTY", "")
	m, opens := runGuide(t, "/guide")

	if m.streaming {
		t.Fatal("/guide was sent to the agent as a question")
	}
	note := guideNote(t, m)
	if !strings.Contains(note, "https://amd-gaia.ai/docs/guides/tui") {
		t.Errorf("the note does not give the guide's address: %q", note)
	}
	if !opens {
		t.Error("/guide returned no command, so no browser opens")
	}
}

// Over SSH a browser would open on the other machine, where nobody is looking.
func TestGuideOverSSHOnlyShowsTheAddress(t *testing.T) {
	t.Setenv("SSH_CONNECTION", "10.0.0.1 22 10.0.0.2 22")
	m, opens := runGuide(t, "/guide")

	note := guideNote(t, m)
	if !strings.Contains(note, guideURL) || !strings.Contains(note, "your own PC") {
		t.Errorf("over SSH the note should give the address to open elsewhere: %q", note)
	}
	if opens {
		t.Error("/guide tried to open a browser over SSH")
	}
}

func TestGuideIgnoresCase(t *testing.T) {
	t.Setenv("SSH_CONNECTION", "10.0.0.1 22 10.0.0.2 22")
	m, _ := runGuide(t, "/Guide")
	if !strings.Contains(guideNote(t, m), guideURL) {
		t.Error("/Guide did not run /guide")
	}
}

// The help panel points at the guide for every agent, gaiacpp included.
func TestHelpPanelPointsAtTheGuide(t *testing.T) {
	for name, m := range map[string]ChatModel{"gaiapy": pythonChat(t), "gaiacpp": gaiacppChat(t)} {
		if !m.availableCommandSet()[guideCommand] {
			t.Errorf("%s: /guide is missing from the palette and /help", name)
		}
	}
	view := ansi.Strip(openHelp(t).View())
	for _, want := range []string{"user guide: /guide"} {
		if !strings.Contains(view, want) {
			t.Errorf("the help panel never mentions %q:\n%s", want, view)
		}
	}
}
