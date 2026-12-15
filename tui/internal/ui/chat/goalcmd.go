// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/event"
)

// `/goal <condition>` keeps the agent working, one round after another, until a
// check says the condition holds. The whole run is one turn: the agent owns the
// rounds and the check (cpp/agents/gaiacpp/goal_run.h), this screen shows them.

const goalCommand = "/goal"

// missingShown is how many of the things still missing one line names.
const missingShown = 3

func isGoalCommand(query string) bool {
	word, ok := commandWord(query)
	return ok && word == goalCommand
}

func goalCommandArg(query string) string {
	return strings.TrimSpace(strings.TrimPrefix(normalizeCommand(query), goalCommand))
}

// goalUnavailable is why this session's agent can't run a goal, or "". An agent
// that hasn't reported in yet is let through: hiding on doubt helps nobody.
func (m ChatModel) goalUnavailable() string {
	if m.agentID != setupAgentID {
		return m.agentName + " can't work toward a goal. Only the GAIA flagship agent does."
	}
	if !m.nativeAgent() {
		how := "Start gaia-cli with --agent-program gaiacpp to use it."
		if m.agentProgramHost {
			how = "Type /agent gaiacpp to switch."
		}
		return "/goal needs gaiacpp, which this session isn't running. " + how
	}
	if m.modelID != "" && !m.goalMode {
		return "This gaiacpp is older than /goal. Type /update to get the newest GAIA."
	}
	return ""
}

func (m ChatModel) runGoalCommand(query string) (tea.Model, tea.Cmd) {
	if why := m.goalUnavailable(); why != "" {
		return m.refuseCommand(why)
	}
	switch strings.ToLower(goalCommandArg(query)) {
	case "", "clear":
		// About the goal, not a request: the answer is the only line worth keeping.
		return m.startTurn(query)
	}
	return m.sendQuery(query)
}

// runGoalCommandMidTurn answers the goal commands that can't wait for a goal
// run to end: what it is doing, and dropping it. Anything else waits its turn.
func (m ChatModel) runGoalCommandMidTurn(query string) (tea.Model, tea.Cmd, bool) {
	if !m.goalRunning() || !isGoalCommand(query) {
		return m, nil, false
	}
	switch strings.ToLower(goalCommandArg(query)) {
	case "":
		return m.statusNote(describeGoal(*m.goalRun)), nil, true
	case "clear":
		if m.cancelPending {
			m.queued = append(m.queued, query)
			m.updateViewport()
			return m, nil, true
		}
		next, cmd := m.requestCancel()
		cm := next.(ChatModel)
		cm.queued = append(cm.queued, query)
		cm.updateViewport()
		return cm, cmd, true
	}
	return m, nil, false
}

// goalRunning is true while the turn on screen is a goal's.
func (m ChatModel) goalRunning() bool {
	if m.goalRun == nil || !m.streaming {
		return false
	}
	switch m.goalRun.State {
	case event.GoalWorking, event.GoalChecking, event.GoalNotMet:
		return true
	}
	return false
}

// takeGoalEvent follows a goal on the wire. The checks stay in the transcript;
// the round under way drives only the live line.
func (m *ChatModel) takeGoalEvent(e event.CanonicalStatusEvent) {
	goal := *e.Goal
	m.goalRun = &goal
	note := ""
	switch goal.State {
	case event.GoalWorking:
		m.phase = modelPhase{}
	case event.GoalNotMet:
		m.keepRoundAnswer()
		note = fmt.Sprintf("Round %d checked: not done yet.%s", goal.Round, missingText(goal.Missing))
	case event.GoalPaused:
		note = userFacingStatus(e.Message)
	case event.GoalMet, event.GoalCleared:
		m.goalRun = nil
	}
	if note != "" {
		m.commitWork()
		m.messages = append(m.messages, Message{Role: RoleStatus, Content: truncateRunes(note, narrationMax)})
		return
	}
	if msg := userFacingStatus(e.Message); msg != "" && m.goalRun != nil {
		m.setLiveStatus(truncateRunes(msg, narrationMax))
	}
}

// keepRoundAnswer moves the round's answer into the transcript: the turn's final
// carries only the last round's, and the next round streams into an empty buffer.
func (m *ChatModel) keepRoundAnswer() {
	answer := strings.TrimSpace(StripVerificationScope(withoutThinking(m.buffer)))
	m.buffer, m.stashed = "", ""
	m.commitWork()
	if answer != "" {
		m.messages = append(m.messages, Message{Role: RoleAssistant, Content: answer})
	}
}

// syncGoal takes the goal from the agent's opening report. A goal this screen
// still shows but the agent lost went with the process that held it.
func (m *ChatModel) syncGoal(e event.CanonicalStatusEvent) {
	m.goalMode = e.GoalMode
	if m.goalRun != nil && e.Goal == nil {
		m.messages = append(m.messages, Message{
			Role:    RoleStatus,
			Content: "The agent restarted, so the goal was dropped. Type /goal to set it again.",
		})
	}
	m.goalRun = e.Goal
}

func missingText(missing []string) string {
	if len(missing) == 0 {
		return ""
	}
	shown := make([]string, 0, missingShown)
	for _, item := range missing {
		if len(shown) == missingShown {
			break
		}
		shown = append(shown, strings.TrimRight(clean(item), "."))
	}
	text := " Still missing: " + strings.Join(shown, "; ")
	if rest := len(missing) - len(shown); rest > 0 {
		text += fmt.Sprintf("; and %d more", rest)
	}
	return text
}

func describeGoal(goal event.GoalState) string {
	doing := "working"
	if goal.State == event.GoalChecking {
		doing = "checking"
	}
	return fmt.Sprintf("Goal: %s\nRound %d of at most %d, %s.%s\nEsc pauses it, /goal clear drops it.",
		clean(goal.Condition), max(goal.Round, 1), goal.MaxRounds, doing, missingText(goal.Missing))
}

// goalHint is the status bar's word on the goal, "" when there is none.
func (m ChatModel) goalHint() string {
	switch {
	case m.goalRun == nil:
		return ""
	case m.goalRunning():
		return fmt.Sprintf("goal round %d/%d", max(m.goalRun.Round, 1), m.goalRun.MaxRounds)
	case m.streaming:
		return ""
	}
	return "goal paused"
}
