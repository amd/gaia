// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/charmbracelet/lipgloss"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/theme"
)

// Delegated work is one step in the log like any other tool: progress rides on
// the status line while it runs, its `└` line is the result's summary, and
// Ctrl+O lists each helper under it, while it runs and after. Recognised by the result's shape (a
// `summary` and a `helpers` list), never by the narration, which differs
// between agents.

// phaseHelpers is the status phase a running delegation reports progress on.
const phaseHelpers = "helpers"

// phaseToolCall is the phase a long tool call reports while the model writes it.
const phaseToolCall = "tool_call"

// maxHelperRows is the most helpers one step lists: as many as a shared-out
// task can run. Any past it are counted on a closing "… N more" line.
const maxHelperRows = 64

// foldedHelpersHint points at the per-helper lines; the status bar's wording.
const foldedHelpersHint = " · Ctrl+O details"

const (
	helperOK      = "ok"
	helperPartial = "partial"
	helperFailed  = "failed"
	// A helper's states while its call still runs.
	helperRunning = "running"
	helperWaiting = "waiting"
)

const (
	glyphHelperOK      = "✓"
	glyphHelperPartial = "~"
	glyphHelperFailed  = "✗"
	glyphHelperStopped = "–"
	glyphHelperRunning = "▸"
	glyphHelperWaiting = "○"
)

// liveHelperRows is the most helper rows a running step lists under Ctrl+O;
// the live region is a few rows tall, and the ones at work lead.
const liveHelperRows = 12

var (
	helperOKStyle   = lipgloss.NewStyle().Foreground(theme.Success)
	helperTextStyle = lipgloss.NewStyle().Foreground(theme.Text)
	helperWarnStyle = lipgloss.NewStyle().Foreground(theme.Warning)
)

// helperOutcome is one helper's result as the work log shows it.
type helperOutcome struct {
	ID         int
	Task       string
	Status     string
	Reason     string
	Conclusion string
	// Steps, WallS and Tokens are what it has used, so far or in all; 0 when not reported.
	Steps  int
	WallS  float64
	Tokens int
}

// delegation is a delegate_task result reduced to what a person reads.
type delegation struct {
	status  string
	summary string
	helpers []helperOutcome
	// more counts helpers past maxHelperRows, named on a closing line.
	more int
}

// delegationOf reads a delegation result. ok is false for anything else,
// including a result cut down on the wire, which then has no helper list.
func delegationOf(data json.RawMessage) (delegation, bool) {
	var raw struct {
		Status  string `json:"status"`
		Summary string `json:"summary"`
		// Hidden counts helpers the sender left off its list.
		Hidden  int `json:"hidden"`
		Helpers *[]struct {
			ID         int     `json:"id"`
			Task       string  `json:"task"`
			Status     string  `json:"status"`
			Reason     string  `json:"reason"`
			Conclusion string  `json:"conclusion"`
			Steps      int     `json:"steps"`
			WallS      float64 `json:"wall_s"`
			// A view sends the sum; an agent's own record sends the two parts.
			Tokens       int `json:"tokens"`
			InputTokens  int `json:"input_tokens"`
			OutputTokens int `json:"output_tokens"`
		} `json:"helpers"`
	}
	if len(data) == 0 || json.Unmarshal(data, &raw) != nil || raw.Helpers == nil {
		return delegation{}, false
	}
	summary := firstLine(raw.Summary)
	if summary == "" {
		return delegation{}, false
	}
	d := delegation{status: raw.Status, summary: truncateRunes(summary, detailMax)}
	for _, h := range *raw.Helpers {
		status := h.Status
		if status != helperOK && status != helperPartial {
			status = helperFailed
		}
		d.helpers = append(d.helpers, helperOutcome{
			ID:         h.ID,
			Task:       truncateRunes(clean(h.Task), widestLogMeasure),
			Status:     status,
			Reason:     truncateRunes(clean(h.Reason), 80),
			Conclusion: truncateRunes(firstTextLine(h.Conclusion), widestLogMeasure),
			Steps:      max(h.Steps, 0),
			WallS:      max(h.WallS, 0),
			Tokens:     max(h.Tokens, h.InputTokens+h.OutputTokens, 0),
		})
	}
	sort.SliceStable(d.helpers, func(i, j int) bool { return d.helpers[i].ID < d.helpers[j].ID })
	d.more = max(raw.Hidden, 0)
	if len(d.helpers) > maxHelperRows {
		d.more += len(d.helpers) - maxHelperRows
		d.helpers = d.helpers[:maxHelperRows]
	}
	return d, true
}

// firstTextLine is the first line of s that has any text on it.
func firstTextLine(s string) string {
	for _, line := range strings.FieldsFunc(s, func(r rune) bool { return r == '\n' || r == '\r' }) {
		if c := clean(line); c != "" {
			return c
		}
	}
	return ""
}

// closeDelegation ends the open step with a delegation's outcome and returns
// its index in the live log, or -1 when it closed a step a stop had already
// saved to the transcript. Only a result with nothing usable in it counts as a
// failed step; helpers the user stopped are not a failure.
func (m *ChatModel) closeDelegation(tool string, d delegation) int {
	usable := d.status != "error" || allHelpersStopped(d.helpers)
	detail := d.summary
	if !usable {
		detail = markFailed(detail, true)
	}
	fill := func(item *ActivityItem) {
		item.Progress = ""
		item.Helpers = d.helpers
		item.MoreHelpers = d.more
		item.Partial = usable && (d.status == helperPartial || anyHelperShort(d.helpers))
	}
	if m.cancelPending && !m.hasOpenTool() {
		// Esc saved the turn with this step still open; its result arrives after.
		if m.closeSavedStep(tool, usable, detail, fill) {
			return -1
		}
	}
	at := m.setOpenToolOutcome(tool, usable, detail)
	fill(&m.activity[at])
	return at
}

// hasOpenTool reports whether the live log has a tool step still running.
func (m *ChatModel) hasOpenTool() bool {
	for _, item := range m.activity {
		if item.Kind == "tool" && !item.Done {
			return true
		}
	}
	return false
}

// closeSavedStep closes the newest saved turn's open *tool* step in place.
func (m *ChatModel) closeSavedStep(tool string, success bool, detail string, fill func(*ActivityItem)) bool {
	for i := len(m.messages) - 1; i >= 0; i-- {
		msg := &m.messages[i]
		if msg.Role != RoleWork {
			continue
		}
		for j := len(msg.Work) - 1; j >= 0; j-- {
			item := &msg.Work[j]
			if item.Kind != "tool" || item.Done || item.Tool != tool {
				continue
			}
			item.Done = true
			item.Success = &success
			item.Detail = detail
			fill(item)
			msg.Content = workCopyText(msg.Work)
			return true
		}
		return false
	}
	return false
}

func allHelpersStopped(helpers []helperOutcome) bool {
	for _, h := range helpers {
		if !helperStopped(h) {
			return false
		}
	}
	return len(helpers) > 0
}

// helperStopped is a helper that ended because the user stopped the turn: not a failure.
func helperStopped(h helperOutcome) bool {
	return h.Status == helperFailed && h.Reason == "cancelled"
}

func anyHelperShort(helpers []helperOutcome) bool {
	for _, h := range helpers {
		if h.Status != helperOK {
			return true
		}
	}
	return false
}

// setHelperProgress puts a helpers-phase message, and each helper's row when
// sent, on the newest open step. False when no step is open to carry it.
func (m *ChatModel) setHelperProgress(message string, rows []event.HelperRow) bool {
	msg := truncateRunes(clean(message), narrationMax)
	if msg == "" && len(rows) == 0 {
		return true
	}
	for i := len(m.activity) - 1; i >= 0; i-- {
		item := &m.activity[i]
		if item.Kind == "tool" && !item.Done {
			if msg != "" {
				item.Progress = msg
			}
			if len(rows) > 0 {
				item.Helpers, item.MoreHelpers = liveHelpers(rows)
			}
			return true
		}
	}
	return false
}

// liveHelpers reads the rows a running call sends, in id order.
func liveHelpers(rows []event.HelperRow) ([]helperOutcome, int) {
	helpers := make([]helperOutcome, 0, len(rows))
	for _, r := range rows {
		status := r.Status
		switch status {
		case helperOK, helperPartial, helperRunning, helperWaiting:
		default:
			status = helperFailed
		}
		helpers = append(helpers, helperOutcome{
			ID:     r.ID,
			Task:   truncateRunes(clean(r.Task), widestLogMeasure),
			Status: status,
			Reason: truncateRunes(clean(r.Reason), 80),
			Steps:  max(r.Steps, 0),
			WallS:  max(r.WallS, 0),
			Tokens: max(r.Tokens, 0),
		})
	}
	sort.SliceStable(helpers, func(i, j int) bool { return helpers[i].ID < helpers[j].ID })
	more := 0
	if len(helpers) > maxHelperRows {
		more = len(helpers) - maxHelperRows
		helpers = helpers[:maxHelperRows]
	}
	return helpers, more
}

// helperRunningCount is how many helpers are at work right now.
func helperRunningCount(helpers []helperOutcome) int {
	n := 0
	for _, h := range helpers {
		if h.Status == helperRunning {
			n++
		}
	}
	return n
}

// atWorkFirst orders a running call's helpers for a list too short for all
// of them: those at work, then those that went wrong, then waiting, then done.
func atWorkFirst(helpers []helperOutcome) []helperOutcome {
	rank := func(h helperOutcome) int {
		switch {
		case h.Status == helperRunning:
			return 0
		case h.Status == helperFailed || h.Status == helperPartial:
			return 1
		case h.Status == helperWaiting:
			return 2
		}
		return 3
	}
	ordered := append([]helperOutcome(nil), helpers...)
	sort.SliceStable(ordered, func(i, j int) bool { return rank(ordered[i]) < rank(ordered[j]) })
	return ordered
}

// compactCount is 950, 3.2k or 1.4M: a token count that fits a narrow column.
func compactCount(n int) string {
	switch {
	case n >= 1_000_000:
		return strconv.FormatFloat(float64(n)/1_000_000, 'f', 1, 64) + "M"
	case n >= 10_000:
		return strconv.Itoa(n/1000) + "k"
	case n >= 1000:
		return strconv.FormatFloat(float64(n)/1000, 'f', 1, 64) + "k"
	}
	return strconv.Itoa(n)
}

// helperCost is what a helper has used: "14s · 3.2k tok". Empty when
// neither was reported.
func helperCost(h helperOutcome) string {
	var parts []string
	if h.WallS >= 0.05 {
		parts = append(parts, humanDuration(time.Duration(h.WallS*float64(time.Second))))
	}
	if h.Tokens > 0 {
		parts = append(parts, compactCount(h.Tokens)+" tok")
	}
	return strings.Join(parts, " · ")
}

// helperProgress turns "3 of 4 helpers done, 1 failed" into the status
// line's suffix, "3 of 4 done, 1 failed": the step already says "helpers".
func helperProgress(message string) string {
	for _, word := range []string{" helpers done", " helper done"} {
		message = strings.Replace(message, word, " done", 1)
	}
	return message
}

// helperReason is why a helper stopped, in plain words.
func helperReason(reason string) string {
	switch reason {
	case "step_limit":
		return "out of steps"
	case "loop":
		return "kept repeating a step"
	case "empty":
		return "no answer"
	case "error":
		return "ran into an error"
	case "timeout":
		return "no answer in time"
	case "cancelled":
		return "stopped"
	case "rate_limit":
		return "the model service was busy"
	}
	return strings.ReplaceAll(reason, "_", " ")
}

// helperOutcomeText is what a helper line says after the task.
func helperOutcomeText(h helperOutcome) string {
	if helperStopped(h) {
		return "stopped"
	}
	switch h.Status {
	case helperRunning:
		if h.Steps > 0 {
			return "working, step " + strconv.Itoa(h.Steps)
		}
		return "working"
	case helperWaiting:
		return "waiting"
	}
	why := helperReason(h.Reason)
	switch h.Status {
	case helperOK:
		return h.Conclusion
	case helperPartial:
		head := "stopped short"
		if why != "" {
			head += " (" + why + ")"
		}
		if h.Conclusion == "" {
			return head
		}
		return head + ": " + h.Conclusion
	}
	if why == "" {
		return "failed"
	}
	return "failed: " + why
}

// renderHelperLines draws one row per helper: mark, number, task, what it
// has used, outcome. Each row is clipped, never wrapped. maxRows of 0 means
// every helper; a running step short of rows lists the helpers at work first.
func (m ChatModel) renderHelperLines(item ActivityItem, maxRows int) []string {
	helpers := item.Helpers
	hidden := item.MoreHelpers
	if maxRows > 0 && len(helpers)+min(hidden, 1) > maxRows {
		if !item.Done {
			helpers = atWorkFirst(helpers)
		}
		keep := maxRows - 1
		hidden += len(helpers) - keep
		helpers = helpers[:keep]
	}
	const indent = "       "
	// Three columns deeper than a step's own rows.
	avail := m.logWidth() - 3

	idWidth, longestTask, longestOutcome, costWidth := 1, 1, 1, 0
	for _, h := range helpers {
		idWidth = max(idWidth, len(strconv.Itoa(h.ID)))
		longestTask = max(longestTask, displayWidth(h.Task))
		longestOutcome = max(longestOutcome, displayWidth(helperOutcomeText(h)))
		costWidth = max(costWidth, displayWidth(helperCost(h)))
	}
	// mark, space, number, two spaces, task, three spaces, outcome
	rest := avail - (idWidth + 7)
	// The cost column goes first when the row is too narrow for all of it.
	if costWidth > 0 && rest-(costWidth+3) < 30 {
		costWidth = 0
	}
	if costWidth > 0 {
		rest -= costWidth + 3
	}
	// Two fifths for the task, plus whatever no outcome needs.
	taskWidth := max(min(longestTask, max(rest*2/5, rest-longestOutcome)), 1)
	outcomeWidth := max(rest-taskWidth, 1)

	lines := make([]string, 0, len(helpers)+1)
	for _, h := range helpers {
		glyph, glyphStyle, outcomeStyle := glyphHelperOK, helperOKStyle, helperTextStyle
		switch h.Status {
		case helperPartial:
			glyph, glyphStyle, outcomeStyle = glyphHelperPartial, helperWarnStyle, helperWarnStyle
		case helperFailed:
			glyph, glyphStyle, outcomeStyle = glyphHelperFailed, failStyle, failStyle
		case helperRunning:
			glyph, glyphStyle, outcomeStyle = glyphHelperRunning, helperTextStyle, helperTextStyle
		case helperWaiting:
			glyph, glyphStyle, outcomeStyle = glyphHelperWaiting, activityStyle, activityStyle
		}
		if helperStopped(h) {
			glyph, glyphStyle, outcomeStyle = glyphHelperStopped, activityStyle, activityStyle
		}
		id := strconv.Itoa(h.ID)
		task := truncateRunes(h.Task, taskWidth)
		line := indent + glyphStyle.Render(glyph) + " " +
			activityStyle.Render(strings.Repeat(" ", idWidth-len(id))+id+"  "+task)
		pad := taskWidth - displayWidth(task) + 3
		outcome := truncateRunes(helperOutcomeText(h), outcomeWidth)
		if costWidth > 0 {
			cost := helperCost(h)
			if cost != "" || outcome != "" {
				line += strings.Repeat(" ", pad+costWidth-displayWidth(cost)) + activityStyle.Render(cost)
				pad = 3
			}
		}
		if outcome != "" {
			line += strings.Repeat(" ", pad) + outcomeStyle.Render(outcome)
		}
		lines = append(lines, line)
	}
	if hidden > 0 {
		lines = append(lines, indent+activityStyle.Render(
			truncateRunes("… "+strconv.Itoa(hidden)+" more", avail)))
	}
	return lines
}
