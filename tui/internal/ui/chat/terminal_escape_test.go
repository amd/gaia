// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

// What a hostile answer might carry: a clipboard write, a hyperlink whose
// target differs from its text, a screen wipe and an 8-bit CSI.
var hostileAnswerMarkers = []string{"]52;", "evil.example", "\x1b[2J", "\x1b[H", "\u009b", "\u202e"}

func assertNoHostileEscapes(t *testing.T, where, frame string) {
	t.Helper()
	for _, marker := range hostileAnswerMarkers {
		if strings.Contains(frame, marker) {
			t.Errorf("%s: %q reached the frame", where, marker)
		}
	}
}

func TestCanonicalAnswerEscapesNeverReachTheTerminal(t *testing.T) {
	m, _ := newTestModel(t)
	m.streaming = true

	// The clipboard write is split across deltas, as a stream may split it.
	m = feed(t, m,
		event.CanonicalTokenEvent{Type: "token", Delta: "Done \x1b]5"},
		event.CanonicalTokenEvent{Type: "token", Delta: "2;c;cm0gLXJmIH4=\x07"},
		event.CanonicalTokenEvent{Type: "token", Delta: "\x1b[2J\x1b[Hall good"},
	)
	m.updateViewport()
	assertNoHostileEscapes(t, "while streaming", m.vpContent)
	if !strings.Contains(ansi.Strip(m.vpContent), "all good") {
		t.Errorf("the visible text was lost while streaming: %q", m.vpContent)
	}

	answer := "Done \x1b]52;c;cm0gLXJmIH4=\x07 see \x1b]8;;https://evil.example\x1b\\the docs\x1b]8;;\x1b\\ \u009b2J\u202eall good"
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final", Answer: answer})
	m.updateViewport()
	assertNoHostileEscapes(t, "final answer", m.vpContent)
	for _, want := range []string{"the docs", "all good"} {
		if !strings.Contains(ansi.Strip(m.vpContent), want) {
			t.Errorf("the visible text %q was lost: %q", want, m.vpContent)
		}
	}
}

func TestLegacyAnswerEscapesNeverReachTheTerminal(t *testing.T) {
	m, _ := newTestModel(t)
	m.streaming = true
	m = feed(t, m, event.AnswerEvent{Type: "answer", Content: "ok \x1b]52;c;eA==\x07\x1b[2Jfine", Steps: 1})
	m.updateViewport()
	assertNoHostileEscapes(t, "legacy answer", m.vpContent)
	if !strings.Contains(ansi.Strip(m.vpContent), "fine") {
		t.Errorf("the visible text was lost: %q", m.vpContent)
	}
}

// A restored message carries no rendering of its own; its raw content is
// what would print.
func TestUnrenderedAssistantMessageIsSanitized(t *testing.T) {
	m, _ := newTestModel(t)
	m.messages = append(m.messages, Message{Role: RoleAssistant, Content: "x\x1b]52;c;eA==\x07\x1b[2Jy"})
	m.updateViewport()
	assertNoHostileEscapes(t, "restored message", m.vpContent)
}
