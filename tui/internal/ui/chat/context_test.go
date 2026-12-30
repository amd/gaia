// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"
	"time"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

// A 64K window: 8K of prompt and tools, 24K of history before turns drop.
func report(conversation, documents int) event.CanonicalContextUsageEvent {
	return event.CanonicalContextUsageEvent{
		Type: "context_usage", Window: 65536, System: 3000,
		Tools: 5000, ToolDefinitions: 5000, History: conversation, Documents: documents,
		HistoryUsed: conversation + documents, HistoryBudget: 24000,
	}
}

func TestContextMeterMovesWhenALongFileIsRead(t *testing.T) {
	m, now := frameChat(t, 120, 24)
	if _, ok := m.contextHint(); ok {
		t.Fatal("a meter before any report would be a guess")
	}
	startTurn(m, *now, "hi")
	at(t, m, now, time.Second, report(1000, 0), event.CanonicalFinalEvent{Type: "final", Answer: "Hello."})
	before, _ := m.contextHint()
	startTurn(m, *now, "read big.txt")
	at(t, m, now, time.Second, report(1500, 12000), event.CanonicalFinalEvent{Type: "final", Answer: "Read it."})
	after, _ := m.contextHint()
	if before.text != "ctx 28%" || after.text != "ctx 67%" {
		t.Errorf("meter read %q then %q, want ctx 28%% then ctx 67%%", before.text, after.text)
	}
	if !strings.Contains(screen(*m), "ctx 67%") {
		t.Errorf("the meter is not in the status bar:\n%s", screen(*m))
	}
}

func TestContextNearlyFullSaysSoInWords(t *testing.T) {
	m, _ := frameChat(t, 120, 24)
	m.takeContextUsage(report(15000, 6000))
	h, _ := m.contextHint()
	if h.text != "ctx 90% nearly full" || h.rank <= rankAffordance {
		t.Errorf("near-full meter is %+v", h)
	}
}

func TestContextWarningLandsUnderTheAnswerBeforeTurnsDrop(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "and one more thing")
	r := report(23000, 0)
	r.AtRisk = []string{"Review the 8 contracts in ./contracts", "Summarise them", "Now the NDAs"}
	at(t, m, now, time.Second, r, event.CanonicalFinalEvent{Type: "final", Answer: "Done."})
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleStatus || !strings.Contains(last.Content, "the oldest 3 turns") ||
		!strings.Contains(last.Content, "Review the 8 contracts") || !strings.HasPrefix(last.Content, "[!]") {
		t.Errorf("want the warning after the answer, got %+v", last)
	}
	if prev := m.messages[len(m.messages)-2]; prev.Role != RoleAssistant {
		t.Errorf("the warning should follow the answer, it follows %s", prev.Role)
	}
}

// The warning is said once per step closer to the limit, not after every answer.
func TestContextWarningIsNotRepeatedWhileNothingNewIsAtRisk(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	r := report(19000, 0)
	r.AtRisk = []string{"first question"}
	warnings := 0
	for i := 0; i < 3; i++ {
		startTurn(m, *now, "again")
		at(t, m, now, time.Second, r, event.CanonicalFinalEvent{Type: "final", Answer: "Done."})
		for _, msg := range m.messages {
			if strings.HasPrefix(msg.Content, "[!] Context is nearly full") {
				warnings++
			}
		}
		m.messages = nil
	}
	if warnings != 1 {
		t.Errorf("an unchanged at-risk list warned %d times, want once", warnings)
	}
}

func TestContextBreakdownNamesEachPart(t *testing.T) {
	m, _ := frameChat(t, 100, 30)
	if got := m.contextBreakdown(); !strings.Contains(got, "No context report yet") {
		t.Errorf("before a report: %q", got)
	}
	m.takeContextUsage(report(4000, 9000))
	got := m.contextBreakdown()
	for _, want := range []string{"21.0k of 32.0k tokens (65%)", "instructions", "tool definitions", "conversation", "files and pages", "9.0k", "Past 24.0k tokens"} {
		if !strings.Contains(got, want) {
			t.Errorf("breakdown lacks %q:\n%s", want, got)
		}
	}
	mm, _ := m.submit("/context")
	if c := mm.(ChatModel).messages; len(c) == 0 || c[len(c)-1].Content != got {
		t.Errorf("/context did not print the breakdown")
	}
}

func TestContextMeterDropsOutOnNarrowTerminals(t *testing.T) {
	m, _ := frameChat(t, 40, 24)
	m.takeContextUsage(report(4000, 0))
	got := screen(*m)
	if strings.Contains(got, "ctx") {
		t.Errorf("a 40-column bar should keep the way out, not the meter:\n%s", got)
	}
	if !strings.Contains(got, "Ctrl+C quit") {
		t.Errorf("the way out was dropped:\n%s", got)
	}
}

func TestClearResetsTheMeter(t *testing.T) {
	m, _ := frameChat(t, 100, 30)
	m.takeContextUsage(report(4000, 0))
	mm, _ := m.handleConversationCleared(conversationClearedMsg{turnSeq: m.turnSeq})
	if _, ok := mm.(ChatModel).contextHint(); ok {
		t.Error("the meter outlived /clear")
	}
}

// The service's HTTP agent sends its measurement on `final`, not as an event.
func TestContextReportArrivesOnTheFinalOfAnHTTPAgent(t *testing.T) {
	m, now := frameChat(t, 120, 24)
	startTurn(m, *now, "hi")
	final := event.ParseCanonicalEvent([]byte(`{"type":"final","answer":"Hello.","context":{` +
		`"window":65536,"system":3000,"tools":5000,"tool_definitions":5000,"history":1000,` +
		`"history_used":1000,"history_budget":24000,"categories":[],"tokenizer":{"exact":true}}}`))
	at(t, m, now, time.Second, final)
	if h, ok := m.contextHint(); !ok || h.text != "ctx 28%" {
		t.Errorf("meter after the final is %+v (shown %v), want ctx 28%%", h, ok)
	}
	if got := m.contextBreakdown(); !strings.Contains(got, "9.0k of 32.0k tokens") {
		t.Errorf("/context printed:\n%s", got)
	}
}

func TestContextSaysWhyAFinalCameWithoutAReport(t *testing.T) {
	m, now := frameChat(t, 120, 24)
	startTurn(m, *now, "hi")
	at(t, m, now, time.Second, event.ParseCanonicalEvent([]byte(
		`{"type":"final","answer":"Hello.","context_error":"GAIA couldn't measure this chat's context: it did not finish within 15s."}`)))
	got := m.contextBreakdown()
	if !strings.Contains(got, "did not finish within 15s") || strings.Contains(got, "first answer") {
		t.Errorf("/context printed %q", got)
	}
}

func TestFrameContextWarning(t *testing.T) {
	for _, tc := range []struct {
		name string
		w, h int
	}{{"context-warning", 100, 20}, {"context-warning-40", 40, 24}} {
		t.Run(tc.name, func(t *testing.T) {
			m, now := frameChat(t, tc.w, tc.h)
			startTurn(m, *now, "Now compare it with last quarter's numbers")
			r := report(15500, 6000)
			r.AtRisk = []string{"Review the 8 contracts in ./contracts and build a risk register", "Summarise them"}
			at(t, m, now, 4*time.Second, r, event.CanonicalFinalEvent{Type: "final", Answer: "Revenue is up 4% on last quarter."})
			got := screen(*m)
			golden(t, tc.name, got)
			if nc := noColorView(t, *m, "[!]", "ctx "); nc != got {
				t.Errorf("the NO_COLOR frame differs:\n%s", nc)
			}
			for i, row := range strings.Split(got, "\n") {
				if w := ansi.StringWidth(row); w > tc.w {
					t.Errorf("row %d is %d columns wide: %q", i, w, row)
				}
			}
		})
	}
}

// Lemonade counted 410K of a 1M window while the estimate saw 100K: the meter
// shows what the server holds, updated during the turn, thinking included.
func TestContextMeterShowsTheMeasuredLoad(t *testing.T) {
	m, now := frameChat(t, 120, 24)
	startTurn(m, *now, "refactor the solver")
	r := report(90000, 2000)
	r.Window = 1_000_000
	r.Thinking = 120000
	r.Used = 410000
	r.Other = 15000
	r.Measured = &event.ContextMeasured{Source: "lemonade", PromptTokens: 409000, CompletionTokens: 1000, Window: 1_000_000}
	m.takeContextUsage(r)
	if h, _ := m.contextHint(); h.text != "ctx 41%" {
		t.Errorf("measured meter read %q, want ctx 41%%", h.text)
	}
	got := m.contextBreakdown()
	for _, want := range []string{"Model server load: 410.0k of 1000.0k tokens (41%), counted by Lemonade", "thinking sent back", "120.0k", "chat formatting and other", "15.0k"} {
		if !strings.Contains(got, want) {
			t.Errorf("breakdown lacks %q:\n%s", want, got)
		}
	}
}

// gaiacpp reports the load Lemonade counted, so /context runs there: the
// breakdown once a report came, and before one, why it may never come.
func TestContextRunsOnGaiacpp(t *testing.T) {
	m := nativeChat(t)
	updated, _ := m.submit("/context")
	next := updated.(ChatModel)
	if next.streaming || gateError(next) != "" {
		t.Fatalf("/context on gaiacpp was refused or sent: streaming=%v, %q", next.streaming, gateError(next))
	}
	before := next.messages[len(next.messages)-1].Content
	if !strings.Contains(before, "from the provider for an online model, from Lemonade for a local one") {
		t.Errorf("before a report, /context on gaiacpp printed %q", before)
	}

	r := report(90000, 2000)
	r.Window = 1_000_000
	r.Used = 410000
	r.Measured = &event.ContextMeasured{Source: "lemonade", PromptTokens: 409000, CompletionTokens: 1000, Window: 1_000_000}
	next.takeContextUsage(r)
	updated, _ = next.submit("/context")
	after := updated.(ChatModel).messages
	if got := after[len(after)-1].Content; !strings.Contains(got, "Model server load: 410.0k of 1000.0k tokens (41%), counted by Lemonade") {
		t.Errorf("after a report, /context on gaiacpp printed:\n%s", got)
	}
}

// An online model is counted by its provider, so /context never credits Lemonade,
// and gaiacpp's report has no history budget to talk about.
func TestContextNamesTheOnlineProvider(t *testing.T) {
	m := nativeChat(t)
	r := report(0, 0)
	r.Window = 200_000
	r.Used = 50_000
	r.HistoryBudget = 0
	r.Measured = &event.ContextMeasured{Source: "provider", PromptTokens: 49_000, CompletionTokens: 1000}
	m.takeContextUsage(r)
	if h, _ := m.contextHint(); h.text != "ctx 25%" {
		t.Errorf("meter read %q, want ctx 25%%", h.text)
	}
	got := m.contextBreakdown()
	if !strings.Contains(got, "Context in use: 50.0k of 200.0k tokens (25%), counted by the online provider") {
		t.Errorf("the provider is not named:\n%s", got)
	}
	for _, not := range []string{"Lemonade", "Model server", "Past "} {
		if strings.Contains(got, not) {
			t.Errorf("breakdown says %q:\n%s", not, got)
		}
	}
}

// A daemon agent sent the earlier turns reports while it works, before `final`.
func TestAStreamedContextReportShowsDuringTheTurn(t *testing.T) {
	m, now := frameChat(t, 120, 24)
	startTurn(m, *now, "and the NDAs")
	const report = `{"type":"context_usage","window":65536,"used":28000,` +
		`"system":3000,"tools":5000,"tool_definitions":5000,"history":20000,"history_used":20000,` +
		`"history_budget":24000,"turns_in_view":2,"turns_hidden":0,"at_risk":["Review the contracts"]}`
	at(t, m, now, time.Second, event.ParseCanonicalEvent([]byte(report)))
	if !m.streaming || !strings.Contains(screen(*m), "ctx 87% nearly full") {
		t.Errorf("the meter is not up during the turn (streaming %v):\n%s", m.streaming, screen(*m))
	}
	if got := m.contextBreakdown(); !strings.Contains(got, "28.0k of 32.0k tokens (87%)") {
		t.Errorf("/context during the turn: %q", got)
	}
	at(t, m, now, time.Second, event.ParseCanonicalEvent([]byte(`{"type":"final","answer":"Done.","context":`+report+`}`)))
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleStatus || !strings.Contains(last.Content, `the oldest turn, from "Review the contracts"`) {
		t.Errorf("want the at-risk warning under the answer, got %+v", last)
	}
}
