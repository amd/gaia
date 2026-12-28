// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package control

import (
	"strings"
	"testing"
	"unicode/utf16"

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

func TestConsoleVTKeepsPasteAndImmediateEnterSeparate(t *testing.T) {
	var vt tea.ConsoleVT
	input := "x\x1b[200~one\r\ntwo\x1b[201~\r"
	msgs := tea.JoinTypedRuns(vt.Decode(utf16.Encode([]rune(input)), false))
	if len(msgs) != 3 || msgs[0].(tea.KeyMsg).String() != "x" ||
		!msgs[1].(tea.KeyMsg).Paste || string(msgs[1].(tea.KeyMsg).Runes) != "one\r\ntwo" ||
		msgs[2].(tea.KeyMsg).Type != tea.KeyEnter {
		t.Fatalf("typing, paste and Enter produced %v", msgs)
	}
}

func TestConsoleVTEscapeBeforePaste(t *testing.T) {
	const text = "before\ufffd\rafter"
	units := utf16.Encode([]rune("\x1b\x1b[200~" + text + "\x1b[201~"))
	for split := 0; split <= len(units); split++ {
		var vt tea.ConsoleVT
		msgs := vt.Decode(units[:split], split < len(units))
		msgs = append(msgs, vt.Decode(units[split:], false)...)
		if len(msgs) != 2 || msgs[0].(tea.KeyMsg).Type != tea.KeyEscape ||
			!msgs[1].(tea.KeyMsg).Paste || string(msgs[1].(tea.KeyMsg).Runes) != text {
			t.Errorf("at split %d, expected Esc and a single paste, got %v", split, msgs)
		}
	}
}

func TestConsoleVTKeepsKeysAndMouse(t *testing.T) {
	var vt tea.ConsoleVT
	decode := func(text string) []tea.Msg {
		return tea.JoinTypedRuns(vt.Decode(utf16.Encode([]rune(text)), false))
	}
	for input, want := range map[string]string{
		"\r": "enter", "\x1b": "esc", "\x1b\r": "alt+enter", "\x16": "ctrl+v",
		"\x1b[A": "up", "\x1b[Z": "shift+tab", "\x08": "ctrl+h", "\x7f": "backspace",
		"\x1b[3;5~": "ctrl+delete", "\x03": "ctrl+c",
	} {
		if got := decode(input); len(got) != 1 || got[0].(tea.KeyMsg).String() != want {
			t.Errorf("decoded %q as %v, want %q", input, got, want)
		}
	}
	if got := decode("ab\r"); len(got) != 3 || typed(got[:2]) != "ab" || got[2].(tea.KeyMsg).Type != tea.KeyEnter {
		t.Fatalf("immediate Enter did not follow the typed keys: %v", got)
	}
	if got := decode("\x1b[<0;8;"); len(got) != 0 {
		t.Fatalf("partial mouse sequence produced %v", got)
	}
	got := decode("13M")
	if len(got) != 1 {
		t.Fatalf("mouse press produced %v", got)
	}
	mouse, ok := got[0].(tea.MouseMsg)
	if !ok || mouse.Button != tea.MouseButtonLeft || mouse.X != 7 || mouse.Y != 12 {
		t.Fatalf("mouse press moved: %v", got)
	}
}
