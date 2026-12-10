// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"github.com/muesli/termenv"

	"github.com/amd/gaia/tui/internal/event"
)

// delegateAdvice is the model-facing text no view may print.
const delegateAdvice = "A FAILED helper returned nothing usable: do that work yourself or tell the user it is missing."

func delegateCall(narration string) event.CanonicalToolCallEvent {
	return event.CanonicalToolCallEvent{
		Type: "tool_call", Tool: "delegate_task", Narration: narration,
		Args: json.RawMessage(`{"tasks":[{"task":"a"},{"task":"b"},{"task":"c"},{"task":"d"}]}`),
	}
}

func helpersStatus(message string) event.CanonicalStatusEvent {
	return event.CanonicalStatusEvent{Type: "status", Message: message, Phase: "helpers"}
}

type helperFixture struct {
	ID         int    `json:"id"`
	Task       string `json:"task"`
	Status     string `json:"status"`
	Reason     string `json:"reason,omitempty"`
	Conclusion string `json:"conclusion,omitempty"`
	Error      string `json:"error,omitempty"`
}

// delegateResult builds the tool_result the agent sends for a delegation.
func delegateResult(t *testing.T, status, summary string, helpers []helperFixture) event.CanonicalToolResultEvent {
	t.Helper()
	body := map[string]interface{}{"status": status, "summary": summary, "helpers": helpers, "width": 4}
	preview := summary
	if status != "success" {
		body["advice"] = delegateAdvice
	}
	if status == "error" {
		body["error"] = summary + " " + delegateAdvice
		// What an agent older than the preview fix sends.
		preview = summary + " " + delegateAdvice
	}
	data, err := json.Marshal(body)
	if err != nil {
		t.Fatal(err)
	}
	return event.CanonicalToolResultEvent{Type: "tool_result", Tool: "delegate_task", Data: data, Preview: preview}
}

var mixedHelpers = []helperFixture{
	{ID: 1, Task: "Who owns notes_01.md and when is it due?", Status: "ok", Conclusion: "Owner: Ada Okonkwo; due 14 March\nEvidence: notes_01.md line 3"},
	{ID: 2, Task: "Who owns notes_02.md and when is it due?", Status: "ok", Conclusion: "Owner: Li Wei; due 3 April"},
	{ID: 3, Task: "Summarise the Q3 pricing change", Status: "partial", Reason: "step_limit", Conclusion: "Pricing rises 4% in the third quarter for every plan"},
	{ID: 4, Task: "Find the budget in notes_04.md", Status: "failed", Reason: "timeout", Error: "No answer within 600 s."},
}

// modelAt is a streaming chat at one width, folded or expanded.
func modelAt(t *testing.T, width int, expanded bool) ChatModel {
	t.Helper()
	m := NewChatModel(&nullClient{}, "gaia", "")
	m.width, m.height = width, 60
	m.resize()
	m.streaming = true
	m.queryStart = time.Now()
	m.expandWork = expanded
	return m
}

func liveRows(m ChatModel) []string { return rowsOf(m.renderLiveRegion()) }

func statusItems(m ChatModel) int {
	n := 0
	for _, item := range m.activity {
		if item.Kind == "status" {
			n++
		}
	}
	return n
}

func noRowWider(t *testing.T, rows []string, width int) {
	t.Helper()
	for _, r := range rows {
		if w := displayWidth(r); w > width {
			t.Errorf("row is %d columns on a %d-column window: %q", w, width, r)
		}
	}
}

// Progress rides on the status line while the helpers run, in every view, and
// adds no row to the work log.
func TestHelperProgressRidesOnTheStatusLine(t *testing.T) {
	narrations := []string{"Handing 4 tasks to helpers", "Handing work to helpers"}
	steps := []struct{ message, suffix string }{
		{"", ""},
		{"1 of 4 helpers done", " · 1 of 4 done"},
		{"2 of 4 helpers done", " · 2 of 4 done"},
		{"3 of 4 helpers done, 1 failed", " · 3 of 4 done, 1 failed"},
	}
	for _, expanded := range []bool{false, true} {
		for _, narration := range narrations {
			t.Run(fmt.Sprint(expanded)+"/"+narration, func(t *testing.T) {
				m := feed(t, modelAt(t, 100, expanded), delegateCall(narration))
				for _, s := range steps {
					if s.message != "" {
						m = feed(t, m, helpersStatus(s.message))
					}
					if n := statusItems(m); n != 0 {
						t.Fatalf("after %q the log holds %d status rows: %+v", s.message, n, m.activity)
					}
					if m.phase.name != "" {
						t.Fatalf("after %q the helpers phase replaced the step: %+v", s.message, m.phase)
					}
					line := ansi.Strip(m.statusLine(m.now()))
					if !strings.Contains(line, narration+s.suffix+"…") {
						t.Errorf("after %q the status line reads %q, want %q", s.message, line, narration+s.suffix)
					}
					if live := strings.Join(liveRows(m), "\n"); strings.Contains(live, "helpers done") || strings.Contains(live, narration) {
						t.Errorf("the running delegation is in the work log as well: %q", live)
					}
				}
			})
		}
	}
}

func TestOneHelperProgressDropsTheWordToo(t *testing.T) {
	if got := helperProgress("1 of 1 helper done"); got != "1 of 1 done" {
		t.Errorf("got %q", got)
	}
	if got := helperProgress("16 of 16 helpers done, 12 failed"); got != "16 of 16 done, 12 failed" {
		t.Errorf("got %q", got)
	}
}

// Any other phase still drives the status line and nothing else.
func TestOtherPhasesStillDriveTheStatusLine(t *testing.T) {
	m := feed(t, modelAt(t, 100, false),
		event.CanonicalStatusEvent{Type: "status", Message: "Reasoning", Phase: "reasoning", Words: 1200})
	if len(m.activity) != 0 {
		t.Fatalf("a phase report landed in the work log: %+v", m.activity)
	}
	if m.phase.name != "reasoning" || m.phase.words != 1200 {
		t.Fatalf("phase not recorded: %+v", m.phase)
	}
	if line := ansi.Strip(m.statusLine(m.now())); !strings.Contains(line, "Reasoning · 1,200 words") {
		t.Errorf("status line: %q", line)
	}

	// With a tool open, another phase is still not put on its step.
	m = feed(t, m, delegateCall("Handing 4 tasks to helpers"),
		event.CanonicalStatusEvent{Type: "status", Message: "Loading more tools", Phase: "loading_tools"})
	if m.activity[0].Progress != "" || m.phase.name != "loading_tools" {
		t.Errorf("another phase was treated as helper progress: %+v, %+v", m.activity[0], m.phase)
	}
}

// With no step to carry it, helper progress is an ordinary status.
func TestHelperProgressWithNoOpenToolIsANormalStatus(t *testing.T) {
	for _, tc := range []struct {
		name string
		prep []interface{}
	}{
		{"nothing running", nil},
		{"the tool already finished", []interface{}{
			event.CanonicalToolCallEvent{Type: "tool_call", Tool: "read_file"},
			event.CanonicalToolResultEvent{Type: "tool_result", Tool: "read_file", Data: json.RawMessage(`{"ok":true}`)},
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := feed(t, modelAt(t, 100, true), tc.prep...)
			m = feed(t, m, helpersStatus("2 of 4 helpers done"))
			last := m.activity[len(m.activity)-1]
			if last.Kind != "status" || last.Content != "2 of 4 helpers done" {
				t.Fatalf("the status was not kept as a normal one: %+v", m.activity)
			}
			if m.phase.name != "" {
				t.Errorf("it also became a phase: %+v", m.phase)
			}
			if rows := liveRows(m); !strings.Contains(strings.Join(rows, "\n"), "2 of 4 helpers done") {
				t.Errorf("not on screen when expanded: %q", rows)
			}
		})
	}
}

// Success, partial and error each read differently, in words and in colour.
func TestFinishedDelegationRow(t *testing.T) {
	prev := lipgloss.ColorProfile()
	lipgloss.SetColorProfile(termenv.TrueColor)
	t.Cleanup(func() { lipgloss.SetColorProfile(prev) })

	allOK := []helperFixture{{ID: 1, Task: "a", Status: "ok", Conclusion: "x"}, {ID: 2, Task: "b", Status: "ok", Conclusion: "y"}}
	allFailed := []helperFixture{{ID: 1, Task: "a", Status: "failed", Reason: "error"}, {ID: 2, Task: "b", Status: "failed", Reason: "error"}}
	cases := []struct {
		name, status, summary string
		helpers               []helperFixture
		wantDetail            string
		wantFailed, wantWarn  bool
		wantHint              bool
	}{
		{"success", "success", "2 of 2 helpers finished.", allOK, "└ 2 of 2 helpers finished.", false, false, false},
		{"partial", "partial", "2 of 4 helpers finished, 1 stopped short, 1 failed.", mixedHelpers,
			"└ 2 of 4 helpers finished, 1 stopped short, 1 failed.", false, true, true},
		{"error", "error", "0 of 2 helpers finished, 2 failed.", allFailed,
			"└ ✗ failed: 0 of 2 helpers finished, 2 failed.", true, false, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			m := feed(t, modelAt(t, 100, false), delegateCall("Handing work to helpers"),
				helpersStatus("1 of 2 helpers done"), delegateResult(t, tc.status, tc.summary, tc.helpers))
			item := m.activity[0]
			if !item.Done || item.Progress != "" {
				t.Fatalf("the step was not closed cleanly: %+v", item)
			}
			if failed := item.Success != nil && !*item.Success; failed != tc.wantFailed {
				t.Errorf("failed = %v, want %v", failed, tc.wantFailed)
			}
			if item.Partial != tc.wantWarn {
				t.Errorf("Partial = %v, want %v", item.Partial, tc.wantWarn)
			}
			for _, msg := range m.messages {
				if msg.Role == RoleError {
					t.Errorf("a delegation drew an error panel: %q", msg.Content)
				}
			}

			// The settled record, as the transcript keeps it after the turn.
			work := Message{Role: RoleWork, Work: m.activity}
			styled := m.renderWork(&work)
			plain := ansi.Strip(styled)
			if strings.Contains(plain, "yourself") || strings.Contains(plain, "FAILED helper") {
				t.Errorf("the model's advice is on screen:\n%s", plain)
			}
			rows := strings.Split(plain, "\n")
			if len(rows) != 2 {
				t.Fatalf("folded, a delegation is its row and one detail row; got %q", rows)
			}
			detail := strings.TrimSpace(rows[1])
			wantRow := tc.wantDetail
			if tc.wantHint {
				wantRow += " · Ctrl+O details"
			}
			if detail != wantRow {
				t.Errorf("detail row %q, want %q", detail, wantRow)
			}
			for style, want := range map[string]bool{
				failStyle.Render(tc.wantDetail):       tc.wantFailed,
				helperWarnStyle.Render(tc.wantDetail): tc.wantWarn,
				detailStyle.Render(tc.wantDetail):     !tc.wantFailed && !tc.wantWarn,
			} {
				if strings.Contains(styled, style) != want {
					t.Errorf("detail colour wrong (want %v for %q) in:\n%q", want, style, styled)
				}
			}
			if red := strings.Contains(styled, dotFailStyle.Render(glyphDot)); red != tc.wantFailed {
				t.Errorf("bullet marked failed = %v, want %v", red, tc.wantFailed)
			}
		})
	}
}

// While the turn runs, a delegation with nothing usable is an error the agent
// may still work past, in the same words every failed step uses.
func TestAllFailedDelegationWhileTheTurnRuns(t *testing.T) {
	m := feed(t, modelAt(t, 100, false), delegateCall("Handing 2 tasks to helpers"),
		delegateResult(t, "error", "0 of 2 helpers finished, 2 failed.", []helperFixture{
			{ID: 1, Task: "a", Status: "failed", Reason: "error"}, {ID: 2, Task: "b", Status: "failed", Reason: "error"}}))
	plain := strings.Join(liveRows(m), "\n")
	if !strings.Contains(plain, "└ error: 0 of 2 helpers finished, 2 failed.") {
		t.Errorf("live detail:\n%s", plain)
	}
	if strings.Contains(plain, "yourself") {
		t.Errorf("the model's advice is on screen:\n%s", plain)
	}
}

func expandedRows(t *testing.T, width int, res event.CanonicalToolResultEvent) (ChatModel, []string) {
	t.Helper()
	m := feed(t, modelAt(t, width, true), delegateCall("Handing 4 tasks to helpers"), res)
	work := Message{Role: RoleWork, Work: m.activity}
	return m, strings.Split(ansi.Strip(m.renderWork(&work)), "\n")
}

// Ctrl+O lists every helper: mark, number, task, then what it concluded.
func TestExpandedDelegationListsEachHelper(t *testing.T) {
	_, rows := expandedRows(t, 120, delegateResult(t, "partial",
		"2 of 4 helpers finished, 1 stopped short, 1 failed.", mixedHelpers))
	want := []string{
		"  ● Handing 4 tasks to helpers",
		"      2 of 4 helpers finished, 1 stopped short, 1 failed.",
		"       ✓ 1  Who owns notes_01.md and when is it due?   Owner: Ada Okonkwo; due 14 March",
		"       ✓ 2  Who owns notes_02.md and when is it due?   Owner: Li Wei; due 3 April",
		"       ~ 3  Summarise the Q3 pricing change            stopped short (out of steps): Pricing rises 4% in the third qu…",
		"       ✗ 4  Find the budget in notes_04.md             failed: no answer in time",
	}
	if len(rows) != len(want) {
		t.Fatalf("got %d rows, want %d:\n%s", len(rows), len(want), strings.Join(rows, "\n"))
	}
	for i := range want {
		if rows[i] != want[i] {
			t.Errorf("row %d\n got %q\nwant %q", i, rows[i], want[i])
		}
	}
	noRowWider(t, rows, 120)
}

// Folded shows no helper rows; the hint says where they are.
func TestFoldedDelegationShowsNoHelperRows(t *testing.T) {
	m := feed(t, modelAt(t, 120, false), delegateCall("Handing 4 tasks to helpers"),
		delegateResult(t, "partial", "2 of 4 helpers finished, 1 stopped short, 1 failed.", mixedHelpers))
	work := Message{Role: RoleWork, Work: m.activity}
	plain := ansi.Strip(m.renderWork(&work))
	if strings.ContainsAny(plain, "✓✗~") || strings.Contains(plain, "notes_01") {
		t.Errorf("helper rows shown while folded:\n%s", plain)
	}
	if !strings.Contains(plain, "Ctrl+O details") {
		t.Errorf("no hint at full width:\n%s", plain)
	}
	// Too narrow for the whole hint: it is left out, not clipped.
	m.width = 62
	plain = ansi.Strip(m.renderWork(&work))
	if strings.Contains(plain, "Ctrl") {
		t.Errorf("a clipped hint on a narrow window:\n%s", plain)
	}
	noRowWider(t, strings.Split(plain, "\n"), 62)
}

func TestHelperReasonsInPlainWords(t *testing.T) {
	reasons := map[string]string{
		"step_limit": "out of steps",
		"loop":       "kept repeating a step",
		"empty":      "no answer",
		"error":      "ran into an error",
		"timeout":    "no answer in time",
		"cancelled":  "stopped",
		"new_reason": "new reason",
	}
	for reason, words := range reasons {
		failed := helperOutcomeText(helperOutcome{Status: helperFailed, Reason: reason, Conclusion: "ignored"})
		want := "failed: " + words
		if reason == "cancelled" {
			// Stopped by the user is not a failure.
			want = "stopped"
		}
		if failed != want {
			t.Errorf("failed/%s: %q", reason, failed)
		}
		short := helperOutcomeText(helperOutcome{Status: helperPartial, Reason: reason, Conclusion: "Half an answer"})
		if short != "stopped short ("+words+"): Half an answer" {
			t.Errorf("partial/%s: %q", reason, short)
		}
	}
	if got := helperOutcomeText(helperOutcome{Status: helperFailed}); got != "failed" {
		t.Errorf("no reason: %q", got)
	}
	if got := helperOutcomeText(helperOutcome{Status: helperPartial, Conclusion: "x"}); got != "stopped short: x" {
		t.Errorf("partial, no reason: %q", got)
	}
	if got := helperOutcomeText(helperOutcome{Status: helperOK, Conclusion: "Owner: Ada"}); got != "Owner: Ada" {
		t.Errorf("ok: %q", got)
	}
}

// A status this client has never heard of is not drawn as a success.
func TestUnknownHelperStatusReadsAsFailed(t *testing.T) {
	d, ok := delegationOf(json.RawMessage(
		`{"status":"partial","summary":"1 of 2 helpers finished.","helpers":[{"id":2,"task":"b","status":"exploded"},{"id":1,"task":"a","status":"ok","conclusion":"x"}]}`))
	if !ok || len(d.helpers) != 2 {
		t.Fatalf("not read: %+v", d)
	}
	if d.helpers[0].ID != 1 || d.helpers[1].ID != 2 {
		t.Errorf("not in id order: %+v", d.helpers)
	}
	if d.helpers[1].Status != helperFailed {
		t.Errorf("unknown status drawn as %q", d.helpers[1].Status)
	}
}

// One row per helper at any width: clipped with an ellipsis, never wrapped.
func TestHelperRowsClipAtAnyWidth(t *testing.T) {
	nasty := []helperFixture{
		{ID: 1, Task: "Line one\nline two\twith a tab \x1b[31mand red\x1b[0m \x07bell " + strings.Repeat("W", 300),
			Status: "ok", Conclusion: "\n\n  First real line \x1b[1mbold\x1b[0m\tend\nsecond line"},
		{ID: 2, Task: "short", Status: "partial", Reason: "loop", Conclusion: strings.Repeat("long conclusion ", 40)},
		{ID: 3, Task: strings.Repeat("词", 200), Status: "failed", Reason: "empty"},
	}
	for _, width := range []int{60, 100, 160} {
		t.Run(fmt.Sprint(width), func(t *testing.T) {
			m, rows := expandedRows(t, width, delegateResult(t, "partial", "1 of 3 helpers finished, 1 stopped short, 1 failed.", nasty))
			// The step, its summary (wrapped on a narrow window), then one row per helper.
			if len(rows) < 5 {
				t.Fatalf("want the step, its summary and 3 helper rows, got %d:\n%s", len(rows), strings.Join(rows, "\n"))
			}
			helperRows := rows[len(rows)-3:]
			for i, mark := range []string{"✓ 1", "~ 2", "✗ 3"} {
				if !strings.HasPrefix(strings.TrimSpace(helperRows[i]), mark) {
					t.Fatalf("helper row %d is not one row: %q\n%s", i+1, helperRows[i], strings.Join(rows, "\n"))
				}
			}
			noRowWider(t, rows, width)
			all := strings.Join(rows, "\n")
			for _, bad := range []string{"\x1b", "\x07", "\t"} {
				if strings.Contains(all, bad) {
					t.Errorf("control text %q reached the screen", bad)
				}
			}
			if flatTask := "Line one line two with a tab and red bell W"; !strings.Contains(helperRows[0], flatTask[:13]) ||
				(width == 160 && !strings.Contains(helperRows[0], flatTask)) {
				t.Errorf("task not flattened to one line: %q", helperRows[0])
			}
			if !strings.Contains(helperRows[0], "…") {
				t.Errorf("a clipped task shows no ellipsis: %q", helperRows[0])
			}
			if !strings.Contains(helperRows[0], "First real") || strings.Contains(helperRows[0], "second line") {
				t.Errorf("conclusion is not its first line: %q", helperRows[0])
			}
			if !strings.Contains(helperRows[1], "stopped short (kept") || !strings.HasSuffix(helperRows[1], "…") {
				t.Errorf("partial row: %q", helperRows[1])
			}
			if !strings.HasSuffix(helperRows[2], "failed: no answer") {
				t.Errorf("failed row: %q", helperRows[2])
			}
			// Outcomes start in one column.
			col := -1
			for i, marker := range []string{"First real", "stopped short", "failed: no answer"} {
				at := displayWidth(helperRows[i][:strings.Index(helperRows[i], marker)])
				if col >= 0 && at != col {
					t.Errorf("outcome column %d on helper row %d, %d above it:\n%s", at, i+1, col, all)
				}
				col = at
			}
			// The live region holds the same rows to its own height budget.
			if live := liveRows(m); len(live) > m.logRows() {
				t.Errorf("live region is %d rows, budget %d", len(live), m.logRows())
			}
		})
	}
}

func TestSixteenHelpersAreAllListed(t *testing.T) {
	var helpers []helperFixture
	for i := 16; i >= 1; i-- {
		helpers = append(helpers, helperFixture{ID: i, Task: fmt.Sprintf("Read notes_%02d.md and report its owner", i),
			Status: "ok", Conclusion: fmt.Sprintf("Owner %d", i)})
	}
	m, rows := expandedRows(t, 100, delegateResult(t, "success", "16 of 16 helpers finished.", helpers))
	if len(rows) != 18 {
		t.Fatalf("want 18 rows, got %d:\n%s", len(rows), strings.Join(rows, "\n"))
	}
	for i := 1; i <= 16; i++ {
		want := fmt.Sprintf("       ✓ %2d  Read notes_%02d.md and report its owner   Owner %d", i, i, i)
		if rows[i+1] != want {
			t.Errorf("row %d\n got %q\nwant %q", i, rows[i+1], want)
		}
	}
	noRowWider(t, rows, 100)

	// Mid-turn the list is cut to the live region's height, step row first.
	live := liveRows(m)
	if len(live) > m.logRows() {
		t.Fatalf("live region is %d rows, budget %d:\n%s", len(live), m.logRows(), strings.Join(live, "\n"))
	}
	if joined := strings.Join(live, "\n"); !strings.Contains(joined, "Handing 4 tasks to helpers") {
		t.Errorf("the cut list lost its step row:\n%s", joined)
	}
}

// A shared-out task's helpers are all listed, up to the 64 one call can run.
func TestEveryHelperOfASharedOutTaskIsListed(t *testing.T) {
	var helpers []helperFixture
	for i := 1; i <= 38; i++ {
		helpers = append(helpers, helperFixture{ID: i, Task: "t", Status: "ok", Conclusion: "c"})
	}
	_, rows := expandedRows(t, 100, delegateResult(t, "success", "38 of 38 helpers finished.", helpers))
	if len(rows) != 40 || strings.Contains(strings.Join(rows, "\n"), "more") {
		t.Errorf("got %d rows, last %q", len(rows), rows[len(rows)-1])
	}
}

// Esc saves the turn with the helper step open; the late count and result must
// land on that step, not draw a stray status line and a second, failed step.
func TestAResultAfterEscClosesTheSavedStepOnce(t *testing.T) {
	m := modelAt(t, 100, true)
	m.cancelFn = func() {}
	m = feed(t, m, delegateCall("Handing 4 tasks to helpers"), helpersStatus("0 of 4 helpers done"))
	updated, _ := m.requestCancel()
	m = updated.(ChatModel)
	m = feed(t, m, helpersStatus("1 of 4 helpers done"), delegateResult(t, "partial",
		"1 of 4 helpers finished, 3 stopped.", []helperFixture{
			{ID: 1, Task: "a", Status: "ok", Conclusion: "done"},
			{ID: 2, Task: "b", Status: "failed", Reason: "cancelled"},
			{ID: 3, Task: "c", Status: "failed", Reason: "cancelled"},
			{ID: 4, Task: "d", Status: "failed", Reason: "cancelled"},
		}))

	steps, stray := 0, 0
	for _, msg := range m.messages {
		if msg.Role == RoleStatus && strings.Contains(msg.Content, "helpers done") {
			stray++
		}
		for _, item := range msg.Work {
			if item.Tool == "delegate_task" {
				steps++
				if !item.Done || len(item.Helpers) != 4 {
					t.Errorf("saved step not closed with its helpers: done=%v helpers=%d", item.Done, len(item.Helpers))
				}
			}
		}
	}
	for _, item := range m.activity {
		if item.Tool == "delegate_task" {
			steps++
		}
	}
	if steps != 1 || stray != 0 {
		t.Fatalf("want one helper step and no stray count, got %d steps, %d stray lines", steps, stray)
	}
}

// At 80 columns a long step title is shortened so the helper count still shows.
func TestTheHelperCountSurvivesALongTitleAt80Columns(t *testing.T) {
	m := modelAt(t, 80, false)
	m = feed(t, m, event.CanonicalToolCallEvent{Type: "tool_call", Tool: "delegate_task",
		Narration: "Run 8 delegate_task helpers over the 256 ticket files, each with a full brief and its own share",
		Args:      json.RawMessage(`{"tasks":[{"task":"a"}]}`)},
		helpersStatus("12 of 35 helpers done"))
	got := m.statusPhrase()
	if !strings.HasSuffix(got, "12 of 35 done") {
		t.Fatalf("status = %q", got)
	}
	if w := displayWidth(got); w > 80 {
		t.Fatalf("status is %d wide", w)
	}
}

// Every helper stopped is not a failed step.
func TestAllHelpersStoppedIsNotAFailedStep(t *testing.T) {
	m := feed(t, modelAt(t, 100, true), delegateCall("Handing 4 tasks to helpers"),
		delegateResult(t, "error", "0 of 2 helpers finished, 2 stopped.", []helperFixture{
			{ID: 1, Task: "a", Status: "failed", Reason: "cancelled"},
			{ID: 2, Task: "b", Status: "failed", Reason: "cancelled"},
		}))
	item := m.activity[len(m.activity)-1]
	if item.Success == nil || !*item.Success || strings.Contains(item.Detail, "failed:") {
		t.Fatalf("all-stopped step drawn as failed: success=%v detail=%q", item.Success, item.Detail)
	}
}

// A sentence of narration before a long helper call must not hide "Preparing work for helpers".
func TestPreparingTheCallOutranksNarration(t *testing.T) {
	m := modelAt(t, 100, false)
	m = feed(t, m, event.CanonicalTokenEvent{Type: "token", Delta: "Sending 32 helpers, four files each."},
		event.CanonicalStatusEvent{Type: "status", Phase: "tool_call",
			Message: "Preparing work for helpers — 3,025 characters so far"})
	if got := m.statusPhrase(); !strings.Contains(got, "Preparing work for helpers") {
		t.Fatalf("status = %q", got)
	}
}

// A helper the user stopped is drawn as stopped, not as a red failure.
func TestAStoppedHelperIsNotDrawnAsAFailure(t *testing.T) {
	helpers := []helperFixture{
		{ID: 1, Task: "Read a.md", Status: "ok", Conclusion: "Owner Ada"},
		{ID: 2, Task: "Read b.md", Status: "failed", Reason: "cancelled"},
	}
	m, rows := expandedRows(t, 100, delegateResult(t, "partial", "1 of 2 helpers finished, 1 stopped.", helpers))
	var stopped string
	for _, row := range rows {
		if strings.Contains(row, "Read b.md") {
			stopped = row
		}
	}
	if !strings.Contains(stopped, glyphHelperStopped+" 2") || strings.Contains(stopped, glyphHelperFailed) {
		t.Fatalf("stopped row %q", stopped)
	}
	if !strings.HasSuffix(strings.TrimSpace(stopped), "stopped") {
		t.Errorf("stopped row %q should end with its outcome", stopped)
	}
	item := m.activity[len(m.activity)-1]
	styled := strings.Join(m.renderHelperLines(item, 0), "\n")
	if strings.Contains(styled, failStyle.Render(glyphHelperFailed)) {
		t.Errorf("a stopped helper used the failure style:\n%s", styled)
	}
}

// Helpers the sender left off its list are counted, as "hidden" says.
func TestHelpersTheSenderLeftOutAreCounted(t *testing.T) {
	d, ok := delegationOf(json.RawMessage(`{"status":"success","summary":"40 of 40 helpers finished.","hidden":24,"helpers":[` +
		`{"id":1,"task":"t","status":"ok","conclusion":"c"}]}`))
	if !ok || d.more != 24 || len(d.helpers) != 1 {
		t.Fatalf("got ok=%v more=%d helpers=%d", ok, d.more, len(d.helpers))
	}
}

// More helpers than the agent's own limit are counted, not dropped unsaid.
func TestHelpersPastTheLimitAreCounted(t *testing.T) {
	var helpers []helperFixture
	for i := 1; i <= 68; i++ {
		helpers = append(helpers, helperFixture{ID: i, Task: "t", Status: "ok", Conclusion: "c"})
	}
	_, rows := expandedRows(t, 100, delegateResult(t, "success", "68 of 68 helpers finished.", helpers))
	if len(rows) != 67 || strings.TrimSpace(rows[66]) != "… 4 more" {
		t.Errorf("got %d rows, last %q", len(rows), rows[len(rows)-1])
	}
}

// A result cut down on the wire has no helper list: only the detail row.
func TestTruncatedDelegationShowsOnlyTheDetailRow(t *testing.T) {
	for _, tc := range []struct{ name, data string }{
		{"truncated", `{"truncated":true,"text":"{\"advice\":\"A FAILED helper returned nothing usable: do that work yourself\",\"helpers\":[{\"id\":1"}`},
		{"no helpers", `{"status":"success","summary":"2 of 2 helpers finished."}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			res := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "delegate_task",
				Data: json.RawMessage(tc.data), Preview: "2 of 2 helpers finished."}
			m, rows := expandedRows(t, 100, res)
			if len(m.activity[0].Helpers) != 0 {
				t.Fatalf("helpers read out of a result with no list: %+v", m.activity[0].Helpers)
			}
			if len(rows) != 2 || strings.TrimSpace(rows[1]) != "2 of 2 helpers finished." {
				t.Errorf("rows: %q", rows)
			}
			if strings.Contains(strings.Join(rows, "\n"), "yourself") {
				t.Errorf("advice on screen: %q", rows)
			}
		})
	}
}

// Two delegations in a row keep a bullet each: joined, one helper list would
// hide the other's.
func TestConsecutiveDelegationsDoNotFold(t *testing.T) {
	ok := []helperFixture{{ID: 1, Task: "a", Status: "ok", Conclusion: "x"}}
	m := feed(t, modelAt(t, 100, true),
		delegateCall("Handing 1 task to helpers"), delegateResult(t, "success", "1 of 1 helper finished.", ok),
		delegateCall("Handing 1 task to helpers"), delegateResult(t, "success", "1 of 1 helper finished.", ok),
		delegateCall("Handing 1 task to helpers"), helpersStatus("1 of 1 helper done"))
	steps := 0
	for _, r := range liveRows(m) {
		if strings.Contains(r, "Handing 1 task to helpers") {
			steps++
		}
	}
	if steps != 2 {
		t.Errorf("want two finished bullets, got %d:\n%s", steps, strings.Join(liveRows(m), "\n"))
	}
	if line := ansi.Strip(m.statusLine(m.now())); !strings.Contains(line, "Handing 1 task to helpers · 1 of 1 done") {
		t.Errorf("the running one lost its progress: %q", line)
	}
}

func liveHelpersStatus(message string, rows ...event.HelperRow) event.CanonicalStatusEvent {
	return event.CanonicalStatusEvent{Type: "status", Message: message, Phase: "helpers", Helpers: rows}
}

// While the helpers run, Ctrl+O lists each one: task, state, time and tokens.
func TestARunningDelegationListsEachHelperLive(t *testing.T) {
	m := feed(t, modelAt(t, 120, true), delegateCall("Handing 4 tasks to helpers"),
		liveHelpersStatus("1 of 4 helpers done",
			event.HelperRow{ID: 1, Task: "notes_01.md: who owns it?", Status: "ok", Steps: 2, WallS: 12.4, Tokens: 3180},
			event.HelperRow{ID: 2, Task: "notes_02.md: who owns it?", Status: "running", Steps: 1, WallS: 3.2, Tokens: 950},
			event.HelperRow{ID: 3, Task: "notes_03.md: who owns it?", Status: "running", WallS: 0.4},
			event.HelperRow{ID: 4, Task: "notes_04.md: who owns it?", Status: "waiting"},
		))
	rows := liveRows(m)
	want := []string{
		"       ✓ 1  notes_01.md: who owns it?   12s · 3.2k tok",
		"       ▸ 2  notes_02.md: who owns it?   3.2s · 950 tok   working, step 1",
		"       ▸ 3  notes_03.md: who owns it?             0.4s   working",
		"       ○ 4  notes_04.md: who owns it?                    waiting",
	}
	got := rows[len(rows)-len(want):]
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d\n got %q\nwant %q", i, got[i], want[i])
		}
	}
	noRowWider(t, rows, 120)
	if line := ansi.Strip(m.statusLine(m.now())); !strings.Contains(line, "1 of 4 done, 2 working") {
		t.Errorf("the status line reads %q, want the count and how many are working", line)
	}

	// Folded, the rows stay behind Ctrl+O.
	folded := feed(t, modelAt(t, 120, false), delegateCall("Handing 4 tasks to helpers"),
		liveHelpersStatus("0 of 1 helpers done", event.HelperRow{ID: 1, Task: "a", Status: "running"}))
	if live := strings.Join(liveRows(folded), "\n"); strings.Contains(live, "working") {
		t.Errorf("a folded log lists helper rows: %q", live)
	}
}

// A live list too short for 64 helpers shows the ones at work, then counts the rest.
func TestALongLiveHelperListLeadsWithTheOnesAtWork(t *testing.T) {
	var sent []event.HelperRow
	for i := 1; i <= 40; i++ {
		status := "ok"
		if i > 30 {
			status = "waiting"
		}
		if i == 29 || i == 30 {
			status = "running"
		}
		sent = append(sent, event.HelperRow{ID: i, Task: fmt.Sprintf("file_%02d.md", i), Status: status})
	}
	m := feed(t, modelAt(t, 100, true), delegateCall("Handing 40 files to helpers"),
		liveHelpersStatus("28 of 40 helpers done", sent...))
	rows := liveRows(m)
	live := strings.Join(rows, "\n")
	shown := strings.Count(live, "file_")
	for _, must := range []string{"▸ 29  file_29.md", "▸ 30  file_30.md", fmt.Sprintf("… %d more", 40-shown)} {
		if !strings.Contains(live, must) {
			t.Errorf("the live list lacks %q:\n%s", must, live)
		}
	}
	if shown < 2 || shown >= liveHelperRows {
		t.Errorf("the live list shows %d helpers, want 2 to %d", shown, liveHelperRows-1)
	}
	if strings.Contains(live, "✓") {
		t.Errorf("finished helpers took rows the ones at work or waiting need:\n%s", live)
	}
	noRowWider(t, rows, 100)
}

// A finished helper keeps its time and tokens, from a view (tokens) or an agent's own record.
func TestAFinishedHelperShowsItsTimeAndTokens(t *testing.T) {
	data := `{"status":"success","summary":"2 of 2 helpers finished.","helpers":[` +
		`{"id":1,"task":"Read a.md","status":"ok","conclusion":"Owner: Ada","steps":2,"wall_s":14.2,"tokens":3180},` +
		`{"id":2,"task":"Read b.md","status":"ok","conclusion":"Owner: Li","wall_s":65,"input_tokens":11000,"output_tokens":1400}]}`
	m := feed(t, modelAt(t, 100, true), delegateCall("Handing 2 tasks to helpers"),
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "delegate_task", Data: json.RawMessage(data)})
	work := Message{Role: RoleWork, Work: m.activity}
	rows := strings.Split(ansi.Strip(m.renderWork(&work)), "\n")
	want := []string{
		"       ✓ 1  Read a.md    14s · 3.2k tok   Owner: Ada",
		"       ✓ 2  Read b.md   1m 5s · 12k tok   Owner: Li",
	}
	got := rows[len(rows)-len(want):]
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("row %d\n got %q\nwant %q", i, got[i], want[i])
		}
	}
	// At 60 columns the task and outcome keep the row; the cost column gives way.
	narrow := feed(t, modelAt(t, 60, true), delegateCall("Handing 2 tasks to helpers"),
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "delegate_task", Data: json.RawMessage(data)})
	work = Message{Role: RoleWork, Work: narrow.activity}
	rows = strings.Split(ansi.Strip(narrow.renderWork(&work)), "\n")
	noRowWider(t, rows, 60)
	if joined := strings.Join(rows, "\n"); !strings.Contains(joined, "Owner: Ada") {
		t.Errorf("a narrow row lost its outcome:\n%s", joined)
	}
}

func TestCompactCount(t *testing.T) {
	for n, want := range map[int]string{0: "0", 950: "950", 3180: "3.2k", 12400: "12k", 1_400_000: "1.4M"} {
		if got := compactCount(n); got != want {
			t.Errorf("compactCount(%d) = %q, want %q", n, got, want)
		}
	}
}

// A helper call that first asks for the folder is still the step running once
// the answer is in: its count and its helpers stay on screen, not "Thinking".
func TestADelegationThatAskedForAFolderIsStillTheRunningStep(t *testing.T) {
	m := feed(t, modelAt(t, 120, true), delegateCall("Handing 1 task to helpers"),
		event.CanonicalNeedsConfirmationEvent{
			Type: "needs_confirmation", RunID: "r1", Action: "allow_path_access",
			Summary: "Allow GAIA to use the folder C:\notes?",
		})
	m.recordApproval("allow_path_access", "approved", true)
	m.confirmation = nil
	m = feed(t, m, liveHelpersStatus("1 of 2 helpers done",
		event.HelperRow{ID: 1, Task: "a.md: who owns it?", Status: "ok", WallS: 2, Tokens: 900},
		event.HelperRow{ID: 2, Task: "b.md: who owns it?", Status: "running", Steps: 1, WallS: 1.2},
	))
	line := ansi.Strip(m.statusLine(m.now()))
	if !strings.Contains(line, "Handing 1 task to helpers · 1 of 2 done, 1 working") {
		t.Errorf("the status line reads %q, want the running delegation and its count", line)
	}
	live := strings.Join(liveRows(m), "\n")
	if !strings.Contains(live, "▸ 2  b.md: who owns it?") {
		t.Errorf("the live list lacks the helper at work:\n%s", live)
	}
	if strings.Contains(live, "● Handing 1 task to helpers") {
		t.Errorf("the running step is in the work log as well as on the status line:\n%s", live)
	}
}

// Hundreds of live updates for 64 helpers, at every width and both folds:
// no row wider than the screen, no status row in the log, and the last update wins.
func TestLiveHelperUpdatesUnderLoad(t *testing.T) {
	states := []string{"waiting", "running", "ok", "partial", "failed", "exploded"}
	for _, width := range []int{20, 40, 60, 80, 120, 200} {
		for _, expanded := range []bool{false, true} {
			m := feed(t, modelAt(t, width, expanded), delegateCall("Handing 128 files to helpers"))
			for tick := 0; tick < 300; tick++ {
				rows := make([]event.HelperRow, 0, 70)
				for id := 70; id >= 1; id-- {
					rows = append(rows, event.HelperRow{
						ID:     id,
						Task:   strings.Repeat("ملف notes ", (id+tick)%9) + fmt.Sprintf("file_%03d.md", id),
						Status: states[(id*7+tick)%len(states)],
						Reason: []string{"", "cancelled", "rate_limit", "timeout"}[(id+tick)%4],
						Steps:  (id + tick) % 31,
						WallS:  float64((id*tick)%7000) / 10,
						Tokens: (id * tick * 977) % 3_000_000,
					})
				}
				m = feed(t, m, liveHelpersStatus(fmt.Sprintf("%d of 70 helpers done", tick%71), rows...))
				if tick%50 == 0 {
					noRowWider(t, liveRows(m), width)
					_ = m.statusLine(m.now())
				}
			}
			if n := statusItems(m); n != 0 {
				t.Fatalf("width %d: %d status rows reached the log", width, n)
			}
			it, ok := m.liveItem()
			if !ok || len(it.Helpers) != maxHelperRows || it.MoreHelpers != 70-maxHelperRows {
				t.Fatalf("width %d: live step holds %d helpers and %d more", width, len(it.Helpers), it.MoreHelpers)
			}
			// Tick 299's figures for helpers 1 and 64, not an earlier tick's.
			for _, id := range []int{1, 64} {
				h := it.Helpers[id-1]
				want := states[(id*7+299)%len(states)]
				if want == "exploded" {
					want = helperFailed
				}
				if h.ID != id || h.Steps != (id+299)%31 || h.Status != want || h.Tokens != (id*299*977)%3_000_000 {
					t.Fatalf("width %d: helper %d shows %+v, not the last update", width, id, h)
				}
			}
			noRowWider(t, liveRows(m), width)
		}
	}
}
