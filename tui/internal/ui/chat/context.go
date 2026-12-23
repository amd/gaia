// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"strings"

	"github.com/amd/gaia/tui/internal/event"
)

// The context meter says how full the model's view is before older turns drop
// out of it: "ctx 64%" in the status bar, the breakdown on /context, and one
// line under the answer before a message would push turns out. Nothing is
// summarised or compacted — GAIA keeps long conversations in memory and
// documents, so this only makes the limit visible. When the
// latest request was counted, by Lemonade or by an online model's provider, the
// meter is instead that count against its window, updated after every model
// call. That is the only report gaiacpp sends.

// contextNearFull is the fill at which the meter outranks the scroll hints.
const contextNearFull = 80

// contextMeter is the agent's latest context_usage report.
type contextMeter struct {
	report event.CanonicalContextUsageEvent
	known  bool
	// atRisk is how many turns the last report named at risk, so the warning
	// is said once per step closer to the limit, not after every answer.
	atRisk int
	// warning waits for the turn to settle, so it lands under the answer.
	warning string
	// failure is why the agent's last answer came without a measurement.
	failure string
}

// capacity is what the model sees before history drops: the fixed prompt plus
// the history budget. The rest of the window is room for the answer. When the
// model server counted the latest request, it is the window that request had.
func (c contextMeter) capacity() int {
	r := c.report
	if r.Measured != nil {
		return r.Window
	}
	return r.System + r.ToolDefinitions + r.HistoryBudget
}

// used is the server's count of the latest request when it gave one, thinking
// sent back to the model included; otherwise the estimate of the history view.
func (c contextMeter) used() int {
	r := c.report
	if r.Measured != nil {
		return r.Used
	}
	return r.System + r.ToolDefinitions + r.HistoryUsed
}

// percent is how full the view is, 0-100.
func (c contextMeter) percent() int {
	capacity := c.capacity()
	if !c.known || capacity <= 0 {
		return -1
	}
	return min(max(c.used()*100/capacity, 0), 100)
}

// takeContextUsage records a report, and warns when more turns are at risk.
func (m *ChatModel) takeContextUsage(r event.CanonicalContextUsageEvent) {
	m.ctxMeter.report = r
	m.ctxMeter.known = true
	m.ctxMeter.failure = ""
	m.ctxMeter.warning = ""
	if n := len(r.AtRisk); n > m.ctxMeter.atRisk {
		m.ctxMeter.warning = atRiskWarning(r.AtRisk)
	}
	m.ctxMeter.atRisk = len(r.AtRisk)
}

// takeFinalContext reads the measurement an HTTP agent sends on its final.
func (m *ChatModel) takeFinalContext(e event.CanonicalFinalEvent) {
	if usage, ok := e.ContextUsage(); ok {
		m.takeContextUsage(usage)
		return
	}
	if e.ContextError != "" {
		m.ctxMeter.failure = clean(e.ContextError)
	}
}

func atRiskWarning(atRisk []string) string {
	what := "the oldest turn"
	if len(atRisk) > 1 {
		what = fmt.Sprintf("the oldest %d turns", len(atRisk))
	}
	if first := truncateRunes(clean(atRisk[0]), 48); first != "" {
		what += fmt.Sprintf(", from %q", first)
	}
	return "[!] Context is nearly full: the next messages push " + what +
		" out of the model's view. It stays saved, and GAIA can recall it if you ask."
}

// flushContextWarning puts a pending warning under the answer it followed.
func (m *ChatModel) flushContextWarning() {
	if m.ctxMeter.warning == "" {
		return
	}
	m.messages = append(m.messages, Message{Role: RoleStatus, Content: m.ctxMeter.warning})
	m.ctxMeter.warning = ""
}

// contextHint is the status-bar meter, ranked so a narrow bar drops it before
// the way out — unless the view is nearly full, when it is worth a column.
func (m ChatModel) contextHint() (hint, bool) {
	pct := m.ctxMeter.percent()
	if pct < 0 {
		return hint{}, false
	}
	if pct >= contextNearFull {
		return hint{text: fmt.Sprintf("ctx %d%% nearly full", pct), rank: rankContextFull}, true
	}
	return hint{text: fmt.Sprintf("ctx %d%%", pct), rank: rankContext}, true
}

// contextBreakdown is what /context prints.
func (m ChatModel) contextBreakdown() string {
	c := m.ctxMeter
	if c.percent() < 0 {
		if c.failure != "" {
			return "No context report: " + c.failure
		}
		if m.nativeAgent() {
			// gaiacpp reports only what Lemonade or the provider counted.
			return "No context report yet. gaiacpp sends one after each model call that comes back with a count: " +
				"from the provider for an online model, from Lemonade for a local one. " +
				"Another local model server doesn't send a count GAIA can use."
		}
		return "No context report yet. It arrives with the agent's first answer."
	}
	r := c.report
	rows := [][2]string{
		{"instructions", thousands(r.System)},
		{"tool definitions", thousands(r.ToolDefinitions)},
		{"conversation", thousands(r.History)},
		{"files and pages", thousands(r.Documents)},
		{"other tool calls and results", thousands(max(r.Tools-r.ToolDefinitions, 0))},
	}
	if r.Thinking > 0 {
		rows = append(rows, [2]string{"thinking sent back", thousands(r.Thinking)})
	}
	if r.Other > 0 {
		rows = append(rows, [2]string{"chat formatting and other", thousands(r.Other)})
	}
	var b strings.Builder
	if r.Measured != nil {
		fmt.Fprintf(&b, "%s: %s of %s tokens (%d%%), counted by %s on the latest request. Parts are estimates.\n",
			loadTitle(r.Measured.Source), thousands(c.used()), thousands(c.capacity()), c.percent(), measuredBy(r.Measured.Source))
	} else {
		fmt.Fprintf(&b, "Context for your next message: %s of %s tokens (%d%%)\n",
			thousands(c.used()), thousands(c.capacity()), c.percent())
	}
	for _, row := range rows {
		fmt.Fprintf(&b, "  %-30s %6s\n", row[0], row[1])
	}
	if r.HistoryBudget <= 0 {
		// gaiacpp sends no history budget, so there is no point to name.
		return strings.TrimRight(b.String(), "\n")
	}
	fmt.Fprintf(&b, "Past %s tokens of history, the oldest turns leave the model's view. "+
		"They stay saved, and GAIA can recall them. The %s-token window keeps the rest for the answer.",
		thousands(r.HistoryBudget), thousands(r.Window))
	return b.String()
}

// measuredBy names who counted a measured request.
func measuredBy(source string) string {
	switch source {
	case "lemonade":
		return "Lemonade"
	case "provider":
		return "the online provider"
	}
	return "the model server"
}

// loadTitle names what a measured count fills: a server's memory, or for an
// online model only the window its request had.
func loadTitle(source string) string {
	if source == "provider" {
		return "Context in use"
	}
	return "Model server load"
}
