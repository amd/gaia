// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/third_party/textarea"
)

func keyPress(t tea.KeyType) tea.KeyMsg { return tea.KeyMsg{Type: t} }

func altKey(r rune) tea.KeyMsg {
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}, Alt: true}
}

func pressAll(ta textarea.Model, msgs ...tea.Msg) textarea.Model {
	for _, msg := range msgs {
		ta, _ = ta.Update(msg)
	}
	return ta
}

func cursorCol(ta textarea.Model) int {
	li := ta.LineInfo()
	return li.StartColumn + li.ColumnOffset
}

func numberedLines(from, to int) string {
	lines := make([]string, 0, to-from+1)
	for i := from; i <= to; i++ {
		lines = append(lines, fmt.Sprintf("line %d", i))
	}
	return strings.Join(lines, "\n")
}

// The composer kept only 10,000 lines; the rest of a long message was dropped,
// and editing near its end must still work on every line.
func TestComposerEditsALongMessagePastLine10000(t *testing.T) {
	ta := newTestChat(t).input
	ta.SetWidth(80)
	ta.SetHeight(3)
	text := numberedLines(1, 12000)
	ta.SetValue(text)
	if ta.LineCount() != 12000 || ta.Value() != text {
		t.Fatalf("composer holds %d lines, want 12000", ta.LineCount())
	}
	if screen := ansi.Strip(ta.View()); !strings.Contains(screen, "line 12000") {
		t.Errorf("the cursor's line is not drawn:\n%s", screen)
	}

	ta = pressAll(ta, altKey('<'))
	if ta.Line() != 0 {
		t.Fatalf("alt+< left the cursor on line %d", ta.Line())
	}
	if screen := ansi.Strip(ta.View()); !strings.Contains(screen, "line 1") || strings.Contains(screen, "line 12000") {
		t.Errorf("the view did not scroll to the top:\n%s", screen)
	}
	ta = pressAll(ta, altKey('>'))
	if ta.Line() != 11999 {
		t.Fatalf("alt+> left the cursor on line %d", ta.Line())
	}

	// Backspace at a line's start joins it to the line above.
	ta = pressAll(ta, keyPress(tea.KeyHome), keyPress(tea.KeyBackspace))
	if ta.LineCount() != 11999 || !strings.HasSuffix(ta.Value(), "\nline 11999line 12000") {
		t.Fatalf("backspace did not join the last two lines: %q", tail(ta.Value()))
	}
	// Ctrl+K cuts to the line's end; at the last line's end it does nothing.
	ta = pressAll(ta, keyPress(tea.KeyCtrlK), keyPress(tea.KeyCtrlK))
	if !strings.HasSuffix(ta.Value(), "\nline 11998\nline 11999") {
		t.Fatalf("ctrl+k: %q", tail(ta.Value()))
	}
	// Ctrl+U cuts to the line's start; on an empty line it joins it upward.
	ta = pressAll(ta, keyPress(tea.KeyUp), keyPress(tea.KeyEnd), keyPress(tea.KeyCtrlU))
	if !strings.HasSuffix(ta.Value(), "\nline 11997\n\nline 11999") {
		t.Fatalf("ctrl+u: %q", tail(ta.Value()))
	}
	ta = pressAll(ta, keyPress(tea.KeyCtrlU))
	if ta.Line() != 11996 || cursorCol(ta) != len("line 11997") {
		t.Fatalf("ctrl+u on an empty line left the cursor at %d:%d", ta.Line(), cursorCol(ta))
	}
	// Delete at a line's end joins the line below.
	ta = pressAll(ta, keyPress(tea.KeyDelete))
	if ta.LineCount() != 11997 || !strings.HasSuffix(ta.Value(), "\nline 11996\nline 11997line 11999") {
		t.Fatalf("delete did not join the line below: %q", tail(ta.Value()))
	}
}

func tail(s string) string { return s[max(0, len(s)-40):] }

func TestComposerWordKeys(t *testing.T) {
	ta := newTestChat(t).input
	ta.SetWidth(80)
	ta.SetValue("alpha beta GAMMA delta")

	ta = pressAll(ta, keyPress(tea.KeyHome), altKey('u'), altKey('c'), altKey('l'))
	if got := ta.Value(); got != "ALPHA Beta gamma delta" {
		t.Fatalf("alt+u, alt+c, alt+l: %q", got)
	}
	if cursorCol(ta) != len("ALPHA Beta gamma") {
		t.Fatalf("cursor at %d after changing case", cursorCol(ta))
	}

	ta = pressAll(ta, altKey('f'), keyPress(tea.KeyCtrlW))
	if got := ta.Value(); got != "ALPHA Beta gamma " {
		t.Fatalf("ctrl+w at the end: %q", got)
	}
	ta = pressAll(ta, altKey('b'), altKey('d'))
	if got := ta.Value(); got != "ALPHA Beta  " {
		t.Fatalf("alt+b then alt+d: %q", got)
	}

	ta = pressAll(ta, keyPress(tea.KeyHome), keyPress(tea.KeyRight), keyPress(tea.KeyRight), keyPress(tea.KeyCtrlT))
	if got := ta.Value(); got != "APLHA Beta  " {
		t.Fatalf("ctrl+t: %q", got)
	}
	ta = pressAll(ta, keyPress(tea.KeyLeft), keyPress(tea.KeyCtrlD))
	if got := ta.Value(); got != "APHA Beta  " {
		t.Fatalf("ctrl+d: %q", got)
	}
	ta = pressAll(ta, keyPress(tea.KeyHome), keyPress(tea.KeyCtrlT))
	if got := ta.Value(); got != "APHA Beta  " {
		t.Fatalf("ctrl+t at a line's start changed it: %q", got)
	}
}

// Moving across lines and across the rows a long line wraps onto.
func TestComposerCursorCrossesLinesAndWrappedRows(t *testing.T) {
	ta := newTestChat(t).input
	ta.SetWidth(20)
	ta.SetValue(strings.Repeat("abcdefghij ", 6))
	ta = pressAll(ta, altKey('<'))
	for want := 1; want <= 2; want++ {
		ta = pressAll(ta, keyPress(tea.KeyDown))
		if got := ta.LineInfo().RowOffset; got != want || ta.Line() != 0 {
			t.Fatalf("down #%d: line %d, row %d", want, ta.Line(), got)
		}
	}
	ta = pressAll(ta, keyPress(tea.KeyUp))
	if got := ta.LineInfo().RowOffset; got != 1 {
		t.Fatalf("up: row %d, want 1", got)
	}

	ta.SetValue("one\ntwo three")
	ta = pressAll(ta, altKey('<'), keyPress(tea.KeyDown))
	if ta.Line() != 1 {
		t.Fatalf("down: line %d", ta.Line())
	}
	ta = pressAll(ta, keyPress(tea.KeyUp), keyPress(tea.KeyEnd), keyPress(tea.KeyRight))
	if ta.Line() != 1 || cursorCol(ta) != 0 {
		t.Fatalf("right at a line's end: %d:%d", ta.Line(), cursorCol(ta))
	}
	ta = pressAll(ta, keyPress(tea.KeyLeft))
	if ta.Line() != 0 || cursorCol(ta) != len("one") {
		t.Fatalf("left at a line's start: %d:%d", ta.Line(), cursorCol(ta))
	}
	ta = pressAll(ta, altKey('f'))
	if ta.Line() != 1 || cursorCol(ta) != len("two") {
		t.Fatalf("alt+f across a line break: %d:%d", ta.Line(), cursorCol(ta))
	}
	ta = pressAll(ta, keyPress(tea.KeyHome), altKey('b'))
	if ta.Line() != 0 || cursorCol(ta) != 0 {
		t.Fatalf("alt+b across a line break: %d:%d", ta.Line(), cursorCol(ta))
	}
	ta = pressAll(ta, keyPress(tea.KeyCtrlW))
	if ta.Line() != 0 || ta.Value() != "one\ntwo three" {
		t.Fatalf("ctrl+w at the start changed the text: %q", ta.Value())
	}
	ta = pressAll(ta, altKey('>'), keyPress(tea.KeyHome), keyPress(tea.KeyCtrlW))
	if ta.Value() != "onetwo three" {
		t.Fatalf("ctrl+w at a line's start did not join it upward: %q", ta.Value())
	}
	ta = pressAll(ta, keyPress(tea.KeyEnd), altKey('d'))
	if ta.Value() != "onetwo three" {
		t.Fatalf("alt+d at the end changed the text: %q", ta.Value())
	}
}

func TestTextareaDrawsPromptsLineNumbersAndPlaceholder(t *testing.T) {
	ta := textarea.New()
	ta.Placeholder = "Ask anything"
	ta.SetPromptFunc(3, func(line int) string { return fmt.Sprintf("%d>", line) })
	ta.SetWidth(30)
	ta.SetHeight(3)

	screen := ansi.Strip(ta.View())
	if !strings.Contains(screen, "Ask anything") || !strings.Contains(screen, " 0>") {
		t.Fatalf("placeholder view:\n%s", screen)
	}

	ta.Focus()
	ta = pressAll(ta, tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("first")}, keyPress(tea.KeyEnter),
		tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("second")})
	screen = ansi.Strip(ta.View())
	for _, want := range []string{" 0>", " 1>", " 1 first", " 2 second"} {
		if !strings.Contains(screen, want) {
			t.Errorf("view lacks %q:\n%s", want, screen)
		}
	}

	ta.MaxHeight = 2
	ta = pressAll(ta, keyPress(tea.KeyEnter))
	if ta.LineCount() != 2 {
		t.Errorf("enter past MaxHeight added a line: %d lines", ta.LineCount())
	}

	ta.Blur()
	if ta.Focused() {
		t.Fatal("still focused after Blur")
	}
	ta = pressAll(ta, tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("x")})
	if ta.Value() != "first\nsecond" {
		t.Errorf("a blurred textarea took input: %q", ta.Value())
	}
}

func TestTextareaCharLimitCutsInput(t *testing.T) {
	ta := textarea.New()
	ta.CharLimit = 5
	ta.InsertString("abcdefgh")
	ta.InsertRune('z')
	if ta.Value() != "abcde" || ta.Length() != 5 {
		t.Fatalf("value %q, length %d", ta.Value(), ta.Length())
	}
}
