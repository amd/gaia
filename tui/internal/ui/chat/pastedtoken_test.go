// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"slices"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/providers"
)

const pasted = "tok-SECRET-93517-abcdef"

type tokenClient struct {
	*skillsClient
	asked    []string
	sent     []string
	answered []string
	fail     error
}

func (c *tokenClient) TakePastedToken(_ context.Context, text string) (string, string, error) {
	c.asked = append(c.asked, text)
	if c.fail != nil {
		return "", "", c.fail
	}
	return strings.ReplaceAll(text, pasted, "[token removed]"), acmeSkill, nil
}

func (c *tokenClient) Send(_ context.Context, text string) (<-chan interface{}, error) {
	c.sent = append(c.sent, text)
	ch := make(chan interface{})
	close(ch)
	return ch, nil
}

func tokenChat(t *testing.T) (ChatModel, *tokenClient) {
	t.Helper()
	m, base := skillsChat(t)
	c := &tokenClient{skillsClient: base}
	m.client = c
	return m, c
}

func enter(t *testing.T, m ChatModel, line string) ChatModel {
	t.Helper()
	m.input.SetValue(line)
	next, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	return settle(t, next.(ChatModel), cmd)
}

func TestAPastedTokenNeverReachesTheAgentOrTheTranscript(t *testing.T) {
	m, c := tokenChat(t)
	m = enter(t, m, "here it is "+pasted)
	nowhere(t, m, pasted)
	if !slices.Equal(c.sent, []string{"here it is [token removed]"}) {
		t.Errorf("sent %q", c.sent)
	}
}

func TestATokenPastedMidTurnIsTakenBeforeItIsQueued(t *testing.T) {
	m, c := tokenChat(t)
	m.streaming = true
	m = enter(t, m, pasted)
	if len(c.asked) != 1 || slices.Contains(m.queued, pasted) || slices.Contains(m.sending, pasted) {
		t.Errorf("asked %q queued %q sending %q", c.asked, m.queued, m.sending)
	}
}

func TestARefusedTokenIsNotSent(t *testing.T) {
	m, c := tokenChat(t)
	c.fail = &client.SkillsError{Message: "This message was not sent."}
	m = enter(t, m, pasted)
	m = enter(t, m, pasted)
	if len(c.sent) != 0 || len(c.asked) != 2 || m.input.Value() != pasted {
		t.Errorf("sent %q asked %q box %q", c.sent, c.asked, m.input.Value())
	}
}

func TestAnUnreachableDaemonBlocksOnceAndSaysSo(t *testing.T) {
	m, c := tokenChat(t)
	c.fail = errors.New("no daemon")
	m = enter(t, m, pasted)
	if len(c.sent) != 0 || !strings.Contains(m.messages[len(m.messages)-1].Content, "Press Enter again") {
		t.Fatalf("sent %q, said %v", c.sent, m.messages)
	}
	enter(t, m, pasted)
	if !slices.Equal(c.sent, []string{pasted}) {
		t.Errorf("sent %q", c.sent)
	}
}

func TestOrdinaryLinesAskNothing(t *testing.T) {
	m, c := tokenChat(t)
	for _, line := range []string{"what is new in 2026?", "https://example.com/a1b2c3d4e5f6", "/tmp/build-2026/out1.log"} {
		m = enter(t, m, line)
	}
	if m.needsTokenCheck("/model Qwen4-35B-A3B-GGUF") || len(c.asked) != 0 {
		t.Errorf("asked %q", c.asked)
	}
}

// typed enters a line without letting its check finish.
func typed(t *testing.T, m ChatModel, line string) ChatModel {
	t.Helper()
	m.input.SetValue(line)
	next, _ := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	return next.(ChatModel)
}

func TestALaterLineWaitsBehindOneBeingChecked(t *testing.T) {
	m, c := tokenChat(t)
	m.streaming = true
	m = typed(t, m, pasted)
	m = typed(t, m, "and then this")
	if len(m.queued)+len(m.sending)+len(c.sent) != 0 || len(m.checking) != 2 {
		t.Fatalf("queued %q sending %q sent %q", m.queued, m.sending, c.sent)
	}
	next, _ := m.Update(tokenCheckedMsg{id: m.checking[0].id, text: "[token removed]"})
	m = next.(ChatModel)
	if got := append(m.sending, m.queued...); !slices.Equal(got, []string{"[token removed]", "and then this"}) {
		t.Errorf("went out as %q", got)
	}
}

func TestARefusedLineComesBackAheadOfWhatWasTypedSince(t *testing.T) {
	m, _ := tokenChat(t)
	m = typed(t, m, pasted)
	m.input.SetValue("half a thought")
	next, _ := m.Update(tokenCheckedMsg{id: m.checking[0].id, err: &client.SkillsError{Message: "Not sent."}})
	if got := next.(ChatModel).input.Value(); got != pasted+"\nhalf a thought" {
		t.Errorf("the box holds %q", got)
	}
}

func TestALineCheckedWhileAPanelIsOpenIsKept(t *testing.T) {
	m, c := tokenChat(t)
	m = typed(t, m, pasted)
	id := m.checking[0].id
	m.providerPanel = &providers.Model{}
	next, _ := m.Update(tokenCheckedMsg{id: id, text: "[token removed]"})
	m = next.(ChatModel)
	if !slices.Equal(m.queued, []string{"[token removed]"}) || len(c.sent) != 0 {
		t.Errorf("queued %q sent %q", m.queued, c.sent)
	}
}

func (c *tokenClient) Respond(_ context.Context, _, value string) error {
	c.answered = append(c.answered, value)
	return nil
}

func TestAnAnswerToTheAgentHasItsTokenTakenOut(t *testing.T) {
	m, c := tokenChat(t)
	q := components.NewQuestionModel("q1", "Which token?", nil, true, false)
	m.streaming, m.question = true, &q
	next, cmd := m.Update(components.QuestionAnsweredMsg{RequestID: "q1", Value: pasted})
	m = settle(t, next.(ChatModel), cmd)
	nowhere(t, m, pasted)
	if !slices.Equal(c.answered, []string{"[token removed]"}) {
		t.Errorf("answered %q", c.answered)
	}
}

func TestARefusedAnswerLeavesTheQuestionUp(t *testing.T) {
	m, c := tokenChat(t)
	c.fail = &client.SkillsError{Message: "Not sent."}
	q := components.NewQuestionModel("q1", "Which token?", nil, true, false)
	m.streaming, m.question = true, &q
	next, cmd := m.Update(components.QuestionAnsweredMsg{RequestID: "q1", Value: pasted})
	m = settle(t, next.(ChatModel), cmd)
	if m.question == nil || len(c.answered) != 0 {
		t.Errorf("question %v answered %q", m.question, c.answered)
	}
}

func TestTheWideNetCatchesTokensWithoutDigitsAndInLinks(t *testing.T) {
	for _, text := range []string{
		"QwErTyUiOpAsDfGhJkLzXcVbNm",
		"ghp_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
		"https://acme.example/cb?access_token=a1b2c3d4e5f6g7h8",
	} {
		if !mayHoldToken(text) {
			t.Errorf("%q is sent unchecked", text)
		}
	}
}

func TestLinesRefusedOneAfterTheOtherKeepTheirOrder(t *testing.T) {
	m, _ := tokenChat(t)
	m = typed(t, m, "first "+pasted)
	m = typed(t, m, "second "+pasted)
	m.input.SetValue("newer")
	for _, id := range []int{m.checking[0].id, m.checking[1].id} {
		next, _ := m.Update(tokenCheckedMsg{id: id, err: &client.SkillsError{Message: "Not sent."}})
		m = next.(ChatModel)
	}
	if got, want := m.input.Value(), "first "+pasted+"\nsecond "+pasted+"\nnewer"; got != want {
		t.Errorf("the box holds %q", got)
	}
}

func TestStopGivesBackALineStillBeingChecked(t *testing.T) {
	m, c := tokenChat(t)
	m.streaming, m.cancelFn = true, func() {}
	m = typed(t, m, pasted)
	id := m.checking[0].id
	next, _ := m.requestCancel()
	next, _ = next.(ChatModel).Update(tokenCheckedMsg{id: id, text: "[token removed]"})
	m = next.(ChatModel)
	if m.input.Value() != pasted || len(m.queued)+len(c.sent) != 0 {
		t.Errorf("box %q queued %q sent %q", m.input.Value(), m.queued, c.sent)
	}
}

func TestAnOlderDaemonHasNoSetupToAsk(t *testing.T) {
	m, c := tokenChat(t)
	c.fail = &client.SkillsError{Code: "older_daemon", Message: "old"}
	enter(t, m, "what is Qwen4-35B-A3B-GGUF?")
	if !slices.Equal(c.sent, []string{"what is Qwen4-35B-A3B-GGUF?"}) {
		t.Errorf("sent %q", c.sent)
	}
}
