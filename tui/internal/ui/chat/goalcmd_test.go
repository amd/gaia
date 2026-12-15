// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/event"
)

// goalChat is the flagship on gaiacpp, with every line it was sent recorded.
func goalChat(t *testing.T) (ChatModel, *nativeCapturingClient) {
	t.Helper()
	c := &nativeCapturingClient{}
	m := NewChatModelForCatalogAgent(c, setupAgentID, "GAIA")
	m.width, m.height = 120, 30
	m.setupChecking = false
	m.modelID, m.goalMode = "m", true
	m.skillCommands = []event.SkillCommand{}
	return m, c
}

func send(t *testing.T, m ChatModel, line string) ChatModel {
	t.Helper()
	next, cmd := m.submit(line)
	findBatchedMsg(cmd, func(msg tea.Msg) bool { _, ok := msg.(channelReadyMsg); return ok })
	return next.(ChatModel)
}

func goalEvent(m ChatModel, state, message string, round int, missing ...string) ChatModel {
	next, _, _ := m.handleCanonicalEvent(event.CanonicalStatusEvent{Message: message, Goal: &event.GoalState{
		State: state, Condition: "tests pass", Round: round, MaxRounds: 20, Missing: missing,
	}})
	return next
}

func lastLine(m ChatModel) string {
	if len(m.messages) == 0 {
		return ""
	}
	return m.messages[len(m.messages)-1].Content
}

func TestGoalLinesReachTheAgentWordForWord(t *testing.T) {
	for line, bubble := range map[string]bool{
		`/goal Tests pass --check "npm test"`: true, "/goal resume": true, "/goal": false, "/goal clear": false,
	} {
		m, c := goalChat(t)
		m = send(t, m, line)
		if len(c.sent) != 1 || c.sent[0] != line {
			t.Errorf("%q reached the agent as %v", line, c.sent)
		}
		if got := len(m.messages) > 0 && m.messages[0].Role == RoleUser; got != bubble {
			t.Errorf("%q shown as a user message: %v, want %v", line, got, bubble)
		}
	}
}

func TestGoalIsRefusedWhereTheAgentCannotRunOne(t *testing.T) {
	old, _ := goalChat(t)
	old.goalMode = false
	if got := gateError(send(t, old, "/goal tests pass")); !strings.Contains(got, "/update") {
		t.Errorf("an older gaiacpp would read /goal as a question: %q", got)
	}
	if old.availableCommandSet()[goalCommand] {
		t.Error("an agent without goals still offers /goal")
	}
	starting, c := goalChat(t)
	starting.modelID, starting.goalMode = "", false
	if send(t, starting, "/goal tests pass"); len(c.sent) != 1 {
		t.Error("an agent that has not reported in yet was refused")
	}
}

func TestAGoalRunShowsEachRoundsAnswerAndCheckInOrder(t *testing.T) {
	m, _ := goalChat(t)
	m = send(t, m, "/goal tests pass")
	m = goalEvent(m, event.GoalWorking, "Goal: round 1 of at most 20", 1)
	if got := m.goalHint(); got != "goal round 1/20" {
		t.Errorf("hint is %q", got)
	}
	m.buffer = "first round's answer"
	m = goalEvent(m, event.GoalChecking, "Checking the goal", 1)
	m = goalEvent(m, event.GoalNotMet, "Goal not met yet", 1, "a.", "b", "c", "d")
	if got, want := lastLine(m), "Round 1 checked: not done yet. Still missing: a; b; c; and 1 more"; got != want {
		t.Errorf("got %q, want %q", got, want)
	}
	if answer := m.messages[len(m.messages)-2]; answer.Role != RoleAssistant || answer.Content != "first round's answer" {
		t.Errorf("round 1's answer belongs above its check, got %+v", answer)
	}
	m = goalEvent(m, event.GoalWorking, "Goal: round 2 of at most 20", 2, "a")
	if m.buffer != "" || m.stashed != "" {
		t.Errorf("round 2 would stream onto round 1's text: %q", m.buffer)
	}
	before := len(m.messages)
	m = goalEvent(m, event.GoalMet, "Goal met", 2)
	if m.goalRun != nil || len(m.messages) != before || m.goalHint() != "" {
		t.Error("a met goal is over; its answer says so")
	}
}

func TestGoalTextFromTheAgentCannotDriveTheTerminal(t *testing.T) {
	m, _ := goalChat(t)
	m = send(t, m, "/goal tests pass")
	m = goalEvent(m, event.GoalNotMet, "", 1, "evil\x1b]0;title\x07\x1b[2J")
	if strings.ContainsAny(lastLine(m), "\x1b\x07") {
		t.Errorf("escape codes reached the transcript: %q", lastLine(m))
	}
}

func TestGoalCommandsThatCannotWaitAreAnsweredMidRun(t *testing.T) {
	typed := func(m ChatModel, line string) ChatModel {
		m.input.SetValue(line)
		m.palette.open = false
		next, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEnter})
		return next.(ChatModel)
	}
	m, c := goalChat(t)
	m = send(t, m, "/goal tests pass")
	m = goalEvent(m, event.GoalWorking, "", 3, "the report")

	shown := typed(m, "/goal")
	if got := lastLine(shown); !strings.Contains(got, "Round 3 of at most 20, working. Still missing: the report") {
		t.Errorf("/goal mid-run says %q", got)
	}
	if len(shown.queued) != 0 || shown.cancelPending {
		t.Error("/goal mid-run must not queue or stop anything")
	}

	cleared := typed(m, "/goal clear")
	if !cleared.cancelPending || len(cleared.queued) != 1 || cleared.queued[0] != "/goal clear" {
		t.Errorf("/goal clear mid-run: cancel %v, queued %v", cleared.cancelPending, cleared.queued)
	}

	later := typed(m, "/goal something else")
	if later.cancelPending || len(later.queued) != 1 {
		t.Error("a new goal waits for the running one")
	}
	if len(c.sent) != 1 {
		t.Errorf("sent mid-run: %v", c.sent)
	}
}

func TestAPausedGoalSaysSoUntilTheAgentLosesIt(t *testing.T) {
	m, _ := goalChat(t)
	m = send(t, m, "/goal tests pass")
	m = goalEvent(m, event.GoalPaused, "Goal paused after 1 round. /goal resume continues it.", 1)
	if !strings.Contains(lastLine(m), "/goal resume") {
		t.Errorf("no way back named: %q", lastLine(m))
	}
	m.streaming = false
	if m.goalHint() != "goal paused" {
		t.Errorf("hint is %q", m.goalHint())
	}
	ping := event.CanonicalStatusEvent{ModelID: "m", ModelDisplay: "m", GoalMode: true, Goal: m.goalRun}
	next, _, _ := m.handleCanonicalEvent(ping)
	if m = next; m.goalRun == nil {
		t.Fatal("a ping that carries the goal dropped it")
	}
	ping.Goal = nil
	next, _, _ = m.handleCanonicalEvent(ping)
	if m = next; m.goalRun != nil || !strings.Contains(lastLine(m), "goal was dropped") {
		t.Errorf("a restarted agent holds no goal: %q", lastLine(m))
	}
}
