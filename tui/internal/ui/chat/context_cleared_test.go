// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/event"
)

// The final gaiacpp sends after a turn that moved tool results out of the prompt.
const clearedFinal = `{"type":"final","answer":"Here is the summary.",` +
	`"usage":{"steps":9,"tools_used":8,"cleared_tool_results":3,"cleared_tool_tokens":5120}}`

func TestMovedOutResultsAreSaidUnderTheAnswer(t *testing.T) {
	m, now := frameChat(t, 120, 30)
	startTurn(m, *now, "summarise every log in ./logs")
	at(t, m, now, time.Second, event.ParseCanonicalEvent([]byte(clearedFinal)))

	last := m.messages[len(m.messages)-1]
	want := "Moved 3 older tool results out of the prompt (about 5.1k tokens) to make room. GAIA can still read them back."
	if last.Role != RoleStatus || last.Content != want {
		t.Fatalf("want the notice as the last line, got %+v", last)
	}
	if prev := m.messages[len(m.messages)-2]; prev.Role != RoleAssistant {
		t.Errorf("the notice should follow the answer, it follows %s", prev.Role)
	}
	if !strings.Contains(screen(*m), "Moved 3 older tool results out of the prompt") {
		t.Errorf("notice not on screen:\n%s", screen(*m))
	}

	// The next turn moved nothing, so it says nothing.
	startTurn(m, *now, "thanks")
	at(t, m, now, time.Second, event.ParseCanonicalEvent([]byte(
		`{"type":"final","answer":"You're welcome.","usage":{"steps":1}}`)))
	n := 0
	for _, msg := range m.messages {
		if strings.HasPrefix(msg.Content, "Moved ") {
			n++
		}
	}
	if n != 1 {
		t.Errorf("want the notice once, after the turn that moved results; got %d", n)
	}
}

func TestMovedOutNoticeComesBeforeTheNearlyFullWarning(t *testing.T) {
	m, now := frameChat(t, 120, 30)
	startTurn(m, *now, "and the next folder")
	r := report(23000, 0)
	r.AtRisk = []string{"Read every log"}
	at(t, m, now, time.Second, r, event.ParseCanonicalEvent([]byte(clearedFinal)))

	tail := m.messages[len(m.messages)-2:]
	if !strings.HasPrefix(tail[0].Content, "Moved 3 older") ||
		!strings.HasPrefix(tail[1].Content, "[!] Context is nearly full") {
		t.Errorf("want the moved-out notice, then the warning; got %+v", tail)
	}
}

func TestClearedNoticeWording(t *testing.T) {
	cases := []struct {
		results, tokens int
		want            string
	}{
		{0, 900, ""},
		{1, 900, "Moved 1 older tool result out of the prompt (about 900 tokens) to make room. GAIA can still read it back."},
		{4, 0, "Moved 4 older tool results out of the prompt to make room. GAIA can still read them back."},
	}
	for _, tc := range cases {
		if got := clearedNotice(tc.results, tc.tokens); got != tc.want {
			t.Errorf("clearedNotice(%d, %d) = %q, want %q", tc.results, tc.tokens, got, tc.want)
		}
	}
}
