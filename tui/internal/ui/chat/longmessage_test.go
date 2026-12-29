// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	upstream "github.com/charmbracelet/bubbles/textarea"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/third_party/textarea"
)

func numberedWords(n int) string {
	var b strings.Builder
	for i := 1; i <= n; i++ {
		fmt.Fprintf(&b, "w%d ", i)
	}
	return strings.TrimSpace(b.String())
}

// A message was cut at 4,096 characters, and at 10,000 lines, without a word.
func TestLongMessageIsSentWhole(t *testing.T) {
	texts := map[string]string{
		"one long line": numberedWords(20000),
		"many lines":    strings.TrimSpace(strings.Repeat("a line of a log\n", 12000)),
	}
	ways := map[string]func(string) tea.Msg{
		"bracketed paste": func(s string) tea.Msg {
			return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s), Paste: true}
		},
		"ctrl+v":     func(s string) tea.Msg { return pasteClipboardMsg{text: s} },
		"typed runs": func(s string) tea.Msg { return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)} },
	}
	for what, text := range texts {
		for how, msg := range ways {
			t.Run(what+"/"+how, func(t *testing.T) {
				m := newTestChat(t)
				m.streaming = false
				updated, _ := m.Update(msg(text))
				m = updated.(ChatModel)
				updated, _ = m.Update(tea.KeyMsg{Type: tea.KeyEnter})
				m = updated.(ChatModel)
				if len(m.messages) == 0 || m.messages[0].Role != RoleUser {
					t.Fatalf("the message was not sent: %d messages", len(m.messages))
				}
				if got := m.messages[0].Content; got != text {
					t.Fatalf("sent %d of %d characters, ending %q", len(got), len(text), got[max(0, len(got)-20):])
				}
			})
		}
	}
}

// Every keystroke re-measures and redraws the composer, so its cost must not
// blow up after a long paste. The bound is loose: it was 64 ms on a fast PC.
func TestTypingStaysQuickAfterALongPaste(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false
	updated, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(numberedWords(20000)), Paste: true})
	m = updated.(ChatModel)
	best := time.Hour
	for i := 0; i < 20; i++ {
		start := time.Now()
		updated, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("x")})
		m = updated.(ChatModel)
		_ = m.View()
		best = min(best, time.Since(start))
	}
	if best > 30*time.Millisecond*raceSlowdown {
		t.Errorf("one keystroke took %s with a long message in the composer", best)
	}
}

func TestComposerWrapPreservesCursorPositions(t *testing.T) {
	got, want := textarea.New(), upstream.New()
	for _, width := range []int{12, 20, 40} {
		got.SetWidth(width)
		want.SetWidth(width)
		for _, line := range []string{
			"", " a  b c d   ", strings.Repeat("x", 85), "a b\t c\u2003d",
			"日本語 and English", "emoji 🧑‍💻 and e\u0301", "text before " + strings.Repeat("字", 25),
		} {
			got.SetValue(line)
			want.SetValue(line)
			for i := 0; i <= len([]rune(line)); i++ {
				got.SetCursor(i)
				want.SetCursor(i)
				if g, w := upstream.LineInfo(got.LineInfo()), want.LineInfo(); g != w {
					t.Fatalf("%q at width %d, cursor %d: got %+v, want %+v", line, width, i, g, w)
				}
			}
		}
	}
}

func TestPartialAnswerSurvivesADeadAgent(t *testing.T) {
	for name, end := range map[string]func(ChatModel) tea.Msg{
		"agent error": func(m ChatModel) tea.Msg {
			return eventMsg{ch: m.events, event: event.AgentErrorEvent{Content: "The agent process was stopped."}}
		},
		"error": func(m ChatModel) tea.Msg {
			return eventMsg{ch: m.events, event: event.ErrorEvent{Content: "The agent process was stopped."}}
		},
		"failed read": func(m ChatModel) tea.Msg {
			return errMsg{err: errors.New("the agent process was stopped"), turnSeq: m.turnSeq}
		},
	} {
		t.Run(name, func(t *testing.T) {
			m := newTestChat(t)
			m.turnSeq = 1
			m.buffer = "<think>a plan</think>The keeper lit the lamp"
			updated, _ := m.Update(end(m))
			m = updated.(ChatModel)

			n := len(m.messages)
			if n != 2 || m.messages[0].Role != RoleAssistant || m.messages[1].Role != RoleError {
				t.Fatalf("want the partial answer, then the error, got %+v", m.messages)
			}
			if got := m.messages[0].Content; got != "The keeper lit the lamp" {
				t.Errorf("partial answer = %q", got)
			}
			if screen := ansi.Strip(m.View()); !strings.Contains(screen, "The keeper lit the lamp") || !strings.Contains(screen, "was stopped") {
				t.Errorf("not both on screen:\n%s", screen)
			}
		})
	}
}
