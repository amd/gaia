// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
)

func dictationModel(t *testing.T) (ChatModel, context.Context) {
	m := slackModel(t)
	m.resize()
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	m.dictation = &dictationRun{cancel: cancel, stop: make(chan struct{}), placeholder: m.input.Placeholder}
	return m, ctx
}

func TestDictationDraft(t *testing.T) {
	m, ctx := dictationModel(t)
	run := m.dictation
	next, _ := m.Update(dictationEvent{run: run, Listening: true})
	m = next.(ChatModel)
	if !strings.Contains(m.View(), "Listening") {
		t.Fatal("no recording indicator")
	}
	for i := 0; i < 2; i++ {
		next, _ = m.Update(tea.KeyMsg{Type: tea.KeyEnter})
		m = next.(ChatModel)
	}
	select {
	case <-run.stop:
	default:
		t.Fatal("did not stop recording")
	}
	text := strings.Repeat("Compare the prices. ", 10) + "Do not book anything."
	next, _ = m.Update(dictationEvent{run: run, Text: text})
	m = next.(ChatModel)
	if m.streaming || m.input.Value() != text || m.dictation != nil || ctx.Err() == nil || m.input.Height() < 3 || !strings.Contains(m.View(), "Do not book anything.") {
		t.Fatalf("draft missing: %s", m.View())
	}
}

func TestDictationCancelAndRetire(t *testing.T) {
	for _, retire := range []bool{false, true} {
		m, ctx := dictationModel(t)
		run := m.dictation
		if retire {
			m.Retire()
		} else {
			next, _ := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
			m = next.(ChatModel)
		}
		next, _ := m.Update(dictationEvent{run: run, Text: "old result"})
		m = next.(ChatModel)
		if ctx.Err() == nil || m.input.Value() != "" || m.dictation != nil {
			t.Fatal("stale transcript landed")
		}
	}
}

func TestDictationRejectsUnsafeDrafts(t *testing.T) {
	for _, text := range []string{" /quit", "\x1b[2J", "  "} {
		m, _ := dictationModel(t)
		next, _ := m.Update(dictationEvent{run: m.dictation, Text: text})
		m = next.(ChatModel)
		if m.input.Value() != "" || m.streaming {
			t.Fatal("unexpected draft or submission")
		}
	}
}

func TestDictationPreservesLongDraftOrRejectsTruncation(t *testing.T) {
	text := strings.Repeat("Compare these prices. ", 200) + "Do not book."
	for _, limited := range []bool{false, true} {
		m, _ := dictationModel(t)
		want := text
		if limited {
			m.input.CharLimit = 4096
			want = ""
		}
		next, _ := m.Update(dictationEvent{run: m.dictation, Text: text})
		m = next.(ChatModel)
		if m.input.Value() != want || m.streaming {
			t.Fatalf("limit %d left %d characters, want %d and no submission", m.input.CharLimit, len(m.input.Value()), len(want))
		}
	}
}

func TestDictationNeverQueuesMicrophone(t *testing.T) {
	m := slackModel(t)
	m.streaming = true
	next, _ := m.runPaletteRow("/dictate")
	m = next.(ChatModel)
	if len(m.queued) > 0 || m.dictation != nil {
		t.Fatal("microphone scheduled during a turn")
	}
}

func TestVoiceComposerTyping(t *testing.T) {
	m := slackModel(t)
	m.resize()
	for _, r := range "/voice auto on" {
		key := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}}
		if r == ' ' {
			key.Type = tea.KeySpace
		}
		next, _ := m.Update(key)
		m = next.(ChatModel)
		_ = m.View()
	}
	if m.input.Value() != "/voice auto on" {
		t.Fatal(m.input.Value())
	}
}
