// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// warmClient is the flagship's stdio transport as the chat sees it: it takes
// the warm-up sentinel and mid-turn follow-ups.
type warmClient struct {
	followUpClient
	queries []string
}

func (c *warmClient) SupportsWarmUp() bool { return true }

func (c *warmClient) Send(_ context.Context, q string) (<-chan interface{}, error) {
	c.queries = append(c.queries, q)
	return make(chan interface{}), nil
}

func warmModel(t *testing.T) (ChatModel, *warmClient) {
	t.Helper()
	c := &warmClient{followUpClient: followUpClient{supported: true}}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	m.resize()
	updated, cmd := m.Update(startWarmUpMsg{})
	sendsIn(cmd)
	return updated.(ChatModel), c
}

// sendsIn runs the turn's send, skipping the spinner tick batched beside it.
func sendsIn(cmd tea.Cmd) {
	if cmd == nil {
		return
	}
	if batch, ok := cmd().(tea.BatchMsg); ok {
		for _, c := range batch[1:] {
			if c != nil {
				c()
			}
		}
	}
}

func frameText(m ChatModel) string { return ansi.Strip(visibleFrame(m)) }

// The warm-up is its own stage: it names what it is doing and replaces the
// transcript, instead of the first question sitting on a bare spinner.
func TestTheWarmUpIsAStageBeforeChat(t *testing.T) {
	m, c := warmModel(t)
	if !m.warming || len(c.queries) != 1 || c.queries[0] != client.WarmUpQuery {
		t.Fatalf("warming=%t queries=%q — want the warm-up sentinel sent", m.warming, c.queries)
	}
	frame := frameText(m)
	t.Logf("\n%s", frame)
	for _, want := range []string{"Getting GAIA ready", "Starting the agent", "Esc to show the chat",
		"getting ready", "Esc show chat", "Ctrl+C quit"} {
		if !strings.Contains(frame, want) {
			t.Errorf("stage missing %q", want)
		}
	}
	if strings.Contains(frame, "Welcome to GAIA") {
		t.Error("the transcript is showing behind the stage")
	}

	m = feed(t, m, event.CanonicalStatusEvent{Type: "status", Message: "Indexing tools"},
		event.CanonicalStatusEvent{Type: "status", Message: "Loading Qwen3 and reading its instructions"})
	frame = frameText(m)
	for _, want := range []string{"✓ Starting the agent", "✓ Indexing tools", "Loading Qwen3 and reading its instructions"} {
		if !strings.Contains(frame, want) {
			t.Errorf("stage missing %q:\n%s", want, frame)
		}
	}
}

// The sentinel's answer ends the stage without appearing as an answer.
func TestAFinishedWarmUpOpensTheChat(t *testing.T) {
	m, _ := warmModel(t)
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final", Answer: client.WarmedUp})
	if m.warming || m.streaming {
		t.Fatalf("warming=%t streaming=%t after the warm-up finished", m.warming, m.streaming)
	}
	for _, msg := range m.messages {
		if msg.Role == RoleAssistant {
			t.Errorf("the sentinel's answer was shown as a reply: %q", msg.Content)
		}
	}
	last := m.messages[len(m.messages)-1]
	if !strings.Contains(last.Content, "Ready") {
		t.Errorf("last message = %q, want the ready line", last.Content)
	}
	if strings.Contains(frameText(m), "Getting GAIA ready") {
		t.Error("the stage is still on screen")
	}
}

// A remote model has nothing to load: the stage ends without a word.
func TestASkippedWarmUpLeavesNoTrace(t *testing.T) {
	m, _ := warmModel(t)
	before := len(m.messages)
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final", Answer: client.WarmUpSkipped})
	if m.warming || len(m.messages) != before {
		t.Errorf("warming=%t, messages %d -> %d", m.warming, before, len(m.messages))
	}
}

// A failed warm-up says so and still opens the chat.
func TestAFailedWarmUpIsReportedAndOpensTheChat(t *testing.T) {
	m, _ := warmModel(t)
	m = feed(t, m, event.CanonicalErrorEvent{Type: "error",
		Detail: "Could not get the model ready ahead of time — chat still works"})
	if m.warming || m.streaming {
		t.Fatalf("warming=%t streaming=%t after a failed warm-up", m.warming, m.streaming)
	}
	if last := m.messages[len(m.messages)-1]; last.Role != RoleError {
		t.Errorf("the failure was not shown: %+v", last)
	}
}

// Esc shows the chat but does not cancel: on this transport a cancel kills the
// agent, throwing away the work being done.
func TestEscShowsTheChatWithoutCancelling(t *testing.T) {
	m, _ := warmModel(t)
	cancelled := false
	m.cancelFn = func() { cancelled = true }

	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(ChatModel)
	if cancelled || !m.warming || !m.warmHidden {
		t.Fatalf("cancelled=%t warming=%t hidden=%t — want the stage hidden, warm-up still running",
			cancelled, m.warming, m.warmHidden)
	}
	if strings.Contains(frameText(m), "Esc to show the chat") {
		t.Error("the stage is still on screen after Esc")
	}
}

// Typing during the warm-up queues the message for when the agent is ready —
// never a mid-turn follow-up into the sentinel's "turn".
func TestAMessageTypedDuringWarmUpWaitsForIt(t *testing.T) {
	m, c := warmModel(t)
	m.input.SetValue("what's on my calendar?")
	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEnter})
	m = updated.(ChatModel)
	if len(c.sent) != 0 {
		t.Fatalf("sent %q into the warm-up turn", c.sent)
	}
	if len(m.queued) != 1 {
		t.Fatalf("queued = %q, want the message held", m.queued)
	}
	frame := frameText(m)
	if !strings.Contains(frame, "sent when GAIA is ready") || strings.Contains(frame, "Esc stops the turn") {
		t.Errorf("the queued row must not offer an Esc that does something else here:\n%s", frame)
	}
}

// Only the flagship over its own transport gets a warm-up; any other agent
// would receive the sentinel as a question.
func TestOnlyTheFlagshipWarmsUp(t *testing.T) {
	c := &warmClient{}
	for _, id := range []string{"notes", "gaia"} {
		m := NewChatModel(c, id, "")
		if got := m.warmUpApplies(); got != (id == "gaia") {
			t.Errorf("warmUpApplies for %q = %t", id, got)
		}
	}
	if NewChatModel(&nullClient{}, "gaia", "").warmUpApplies() {
		t.Error("a transport without the sentinel must not warm up")
	}
	if NewChatModel(c, "gaia", "hello").warmUpApplies() {
		t.Error("a launch with a question already pays for the same work")
	}
}

// A fresh session opens on a few things to try, not a blank screen.
func TestAFreshSessionOpensOnWhatToTry(t *testing.T) {
	m, _ := warmModel(t)
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final", Answer: client.WarmedUp})
	if !strings.Contains(frameText(m), "Try: ") {
		t.Errorf("no starting hint on a fresh session:\n%s", frameText(m))
	}
}

// Someone who already typed a question does not need the hint.
func TestNoHintWhenAQuestionIsAlreadyWaiting(t *testing.T) {
	m, _ := warmModel(t)
	m.input.SetValue("what's on my calendar?")
	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEnter})
	m = feed(t, updated.(ChatModel), event.CanonicalFinalEvent{Type: "final", Answer: client.WarmedUp})
	for _, msg := range m.messages {
		if strings.Contains(msg.Content, firstPromptHint) {
			t.Fatalf("hint shown although a question was queued: %q", msg.Content)
		}
	}
}

// The ready time counts from process launch, through the readiness gate and
// agent spawn, not from the warm-up turn. The launch time is consumed by the
// first warm-up, so a later warm-up on the same chat (an /agents switch back)
// falls back to the startup turn or to now. Issue #5030 defect 2.
func TestWarmUpClockStartsAtLaunchAndConsumesIt(t *testing.T) {
	launch := time.Now().Add(-12 * time.Second)
	began := launch.Add(time.Second)
	c := &warmClient{followUpClient: followUpClient{supported: true}}
	m := NewChatModelForFlagship(c, "gaia", "GAIA", true).
		WithLaunchTime(launch)
	m.width, m.height = 100, 30
	m.startup.confirmed = true
	m.startup.began = began

	updated, _ := m.startWarmUp()
	m = updated.(ChatModel)
	if !m.warmStart.Equal(launch) {
		t.Fatalf("warmStart = %v, want launch time %v (began was %v)", m.warmStart, launch, began)
	}
	if !m.launchTime.IsZero() {
		t.Fatalf("launch time must be consumed by the first warm-up, still %v", m.launchTime)
	}

	before := time.Now()
	updated, _ = m.startWarmUp()
	m = updated.(ChatModel)
	if m.warmStart.Equal(launch) {
		t.Fatalf("second warm-up reused the process launch time %v", launch)
	}
	if !m.warmStart.Equal(began) {
		t.Fatalf("second warm-up without a launch time must fall back to startup.began=%v, got %v", began, m.warmStart)
	}

	// With no confirmed startup turn either, the clock starts now.
	m.startup.confirmed = false
	updated, _ = m.startWarmUp()
	m = updated.(ChatModel)
	if m.warmStart.Before(before) || m.warmStart.After(time.Now()) {
		t.Fatalf("warm-up without launch or startup time must start now, got %v", m.warmStart)
	}
}

func TestWarmUpWithoutLaunchTimeStartsNow(t *testing.T) {
	before := time.Now()
	m, _ := warmModel(t)
	if m.warmStart.Before(before) || m.warmStart.After(time.Now()) {
		t.Fatalf("warmStart = %v, want approximately now", m.warmStart)
	}
}

// Every row of a long status line keeps the transcript's indent.
func TestAWrappedStatusStaysIndented(t *testing.T) {
	m, _ := warmModel(t)
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final", Answer: client.WarmedUp})
	rendered := ansi.Strip(m.renderMessage(&m.messages[len(m.messages)-1]))
	for _, row := range strings.Split(rendered, "\n") {
		if strings.TrimSpace(row) != "" && !strings.HasPrefix(row, "  ") {
			t.Errorf("row lost its indent: %q", row)
		}
	}
}

// The warm-up stage must not cover a question whose keys still answer it.
func TestTheTrustQuestionShowsDuringTheWarmUp(t *testing.T) {
	c := &warmClient{followUpClient: followUpClient{supported: true}}
	m := NewChatModel(c, "gaia", "").AskingTrust(preflight.UntrustedProject{Folder: "/work/notes", Instructions: true})
	m.width, m.height = 100, 30
	m.resize()
	updated, cmd := m.Update(startWarmUpMsg{})
	sendsIn(cmd)
	if text := frameText(updated.(ChatModel)); !strings.Contains(text, "Trust this project?") {
		t.Errorf("the warm-up hides the question:\n%s", text)
	}
}
