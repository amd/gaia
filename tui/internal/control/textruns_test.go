// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package control

import (
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
)

func keyMsgs(text string) []tea.Msg {
	var msgs []tea.Msg
	for _, k := range TextKeyMsgs(text) {
		msgs = append(msgs, k)
	}
	return msgs
}

func typed(msgs []tea.Msg) string {
	var b strings.Builder
	for _, m := range msgs {
		b.WriteString(string(m.(tea.KeyMsg).Runes))
	}
	return b.String()
}

func TestJoinTypedRunsMergesOnlyLongRuns(t *testing.T) {
	long := strings.Repeat("a pasted line ", 50)
	if got := tea.JoinTypedRuns(keyMsgs(long)); len(got) != 1 || typed(got) != long {
		t.Errorf("a long run became %d messages", len(got))
	}
	// Shortcuts and quick typing still arrive a key at a time.
	if got := tea.JoinTypedRuns(keyMsgs("jj y")); len(got) != 4 || typed(got) != "jj y" {
		t.Errorf("a short run became %d messages", len(got))
	}
	// Any other key ends a run, and stays where it was.
	msgs := append(keyMsgs(long), tea.KeyMsg{Type: tea.KeyEnter})
	msgs = append(msgs, keyMsgs(long)...)
	got := tea.JoinTypedRuns(msgs)
	if len(got) != 3 || got[1].(tea.KeyMsg).Type != tea.KeyEnter {
		t.Errorf("Enter between two runs was not kept in place: %d messages", len(got))
	}
	alt := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("d"), Alt: true}
	if got := tea.JoinTypedRuns([]tea.Msg{alt}); len(got) != 1 || !got[0].(tea.KeyMsg).Alt {
		t.Errorf("Alt+d changed: %v", got)
	}
}

// A Windows console sends an emoji as two UTF-16 halves.
func TestJoinTypedRunsJoinsSurrogatePairs(t *testing.T) {
	half := func(r rune) tea.Msg { return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}} }
	msgs := []tea.Msg{half('a'), half(0xD83D), half(0xDE42), half('b')}
	if got := typed(tea.JoinTypedRuns(msgs)); got != "a🙂b" {
		t.Errorf("got %q", got)
	}
}
