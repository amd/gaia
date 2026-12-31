// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"slices"
	"strings"
	"time"
	"unicode"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/ui/components"
)

// tokenCheckTimeout covers the daemon starting and its keychain write.
const tokenCheckTimeout = 60 * time.Second

// checkedLine is a typed line on its way out, in the order it was typed.
type checkedLine struct {
	id    int
	typed string
	// answers is the agent's question the line answers; nil for a chat message.
	answers *components.QuestionModel
	done    bool
	text    string
	err     error
}

// tokenCheckedMsg is a line's result, its token gone to a skill's setup if it held one.
type tokenCheckedMsg struct {
	id   int
	text string
	err  error
}

// mayHoldToken is a wide net: the daemon decides what a token is.
func mayHoldToken(text string) bool {
	for _, word := range strings.Fields(text) {
		link := strings.HasPrefix(word, "http") && !strings.ContainsAny(word, "?=@")
		if len(word) < 12 || link || strings.ContainsAny(word[:1], `/\~.`) {
			continue
		}
		if !strings.ContainsFunc(word, unicode.IsLetter) {
			continue
		}
		jumble := len(word) >= 20 && strings.ContainsFunc(word, unicode.IsUpper) && strings.ContainsFunc(word, unicode.IsLower)
		if jumble || strings.ContainsFunc(word, unicode.IsDigit) {
			return true
		}
	}
	return false
}

// needsTokenCheck reports whether the daemon must see query before it goes anywhere.
func (m *ChatModel) needsTokenCheck(query string) bool {
	if _, ok := m.client.(client.TokenTaker); !ok || isSlashCommand(query) || !mayHoldToken(query) {
		return false
	}
	again := m.unchecked == query
	m.unchecked = ""
	return !again
}

// send has a line's token taken out before it is shown, queued or sent. A line
// typed while an earlier one is still being checked waits behind it.
func (m ChatModel) send(query string, answers *components.QuestionModel) (tea.Model, tea.Cmd) {
	line := checkedLine{id: m.nextCheck, typed: query, text: query, answers: answers}
	m.nextCheck++
	var check tea.Cmd
	if m.needsTokenCheck(query) {
		taker := m.client.(client.TokenTaker)
		check = func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), tokenCheckTimeout)
			defer cancel()
			text, _, err := taker.TakePastedToken(ctx, query)
			var old *client.SkillsError
			if errors.As(err, &old) && old.Code == "older_daemon" {
				// It sets up no skill that could wait for a token.
				text, err = query, nil
			}
			return tokenCheckedMsg{id: line.id, text: text, err: err}
		}
	} else {
		line.done = true
	}
	if answers != nil {
		// The run waits for this answer, so it waits for no other line.
		m.checking = append([]checkedLine{line}, m.checking...)
	} else {
		m.checking = append(slices.Clone(m.checking), line)
	}
	next, cmd := m.sendChecked()
	return next, tea.Batch(check, cmd)
}

func (m ChatModel) handleTokenChecked(msg tokenCheckedMsg) (tea.Model, tea.Cmd) {
	m.checking = slices.Clone(m.checking)
	for i := range m.checking {
		if m.checking[i].id == msg.id {
			m.checking[i].done, m.checking[i].text, m.checking[i].err = true, msg.text, msg.err
		}
	}
	return m.sendChecked()
}

// sendChecked sends the checked lines nothing typed earlier holds up.
func (m ChatModel) sendChecked() (tea.Model, tea.Cmd) {
	var cmds []tea.Cmd
	for len(m.checking) > 0 && m.checking[0].done {
		line := m.checking[0]
		m.checking = m.checking[1:]
		if line.err != nil {
			m.refuseLine(line)
			continue
		}
		if line.answers != nil {
			m.messages = append(m.messages, Message{Role: RoleUser, Content: line.answers.AnswerLabel(line.text)})
			m.updateViewport()
			cmds = append(cmds, m.answerQuestion(line.answers.RequestID(), line.text))
			continue
		}
		if m.panelOpen() {
			m.queued = append(m.queued, line.text)
			continue
		}
		next, cmd := m.dispatch(line.text)
		cmds = append(cmds, cmd)
		sent, ok := next.(ChatModel)
		if !ok {
			return next, tea.Batch(cmds...)
		}
		m = sent
	}
	return m, tea.Batch(cmds...)
}

// refuseLine gives a line back to where it was typed and says why it wasn't sent.
func (m *ChatModel) refuseLine(line checkedLine) {
	why := line.err.Error()
	var refused *client.SkillsError
	if !errors.As(line.err, &refused) {
		m.unchecked = line.typed
		why = "This message was not sent: it may hold a token, and GAIA couldn't check whether a skill's setup " +
			"is waiting for one (" + why + "). Press Enter again to send it as it is."
	}
	switch {
	case line.answers == nil:
		m.putBack(line.typed)
	case m.streaming && m.question == nil:
		m.question = line.answers
	}
	m.messages = append(m.messages, Message{Role: RoleError, Content: why})
	m.updateViewport()
}

// putBack returns an unsent line to the composer: after lines put back before it,
// ahead of what was typed since.
func (m *ChatModel) putBack(line string) {
	newer, back := m.input.Value(), line
	if rest, ok := strings.CutPrefix(newer, m.givenBack); ok && m.givenBack != "" {
		newer, back = strings.TrimPrefix(rest, "\n"), m.givenBack+"\n"+line
	}
	m.givenBack = back
	if strings.TrimSpace(newer) != "" {
		back += "\n" + newer
	}
	m.input.SetValue(back)
	m.input.CursorEnd()
	m.syncComposerHeight()
}

// stopChecking gives back the lines still being checked: Stop stops them too.
func (m *ChatModel) stopChecking() {
	for _, line := range m.checking {
		if line.answers == nil {
			m.putBack(line.typed)
		}
	}
	m.checking = nil
}
