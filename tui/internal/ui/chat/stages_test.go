// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/event"
)

// stages is an update_plan call: each pair is a stage's words and its status.
func stages(pairs ...string) event.CanonicalToolCallEvent {
	var items []map[string]string
	for i := 0; i+1 < len(pairs); i += 2 {
		items = append(items, map[string]string{"content": pairs[i], "status": pairs[i+1]})
	}
	args, _ := json.Marshal(map[string]interface{}{"items": items})
	return call(planTool, string(args))
}

func planStates(m *ChatModel) string {
	var s []string
	for i := range m.plan.labels {
		s = append(s, m.plan.planState(i))
	}
	return strings.Join(s, ",")
}

func TestStagesDrawAsTheChecklistNotAsSteps(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Look up the fears about Bitcoin and write me a post")
	at(t, m, now, time.Second,
		stages("Find recent coverage", "in_progress", "Compare the sources", "pending", "Write the post", "pending"),
		result(planTool, `{"status":"success","message":"The user sees the plan."}`),
		call("web_search", `{"query":"bitcoin fundamentals fears"}`),
		result("web_search", `{"success":true}`),
		stages("Find recent coverage", "completed", "Compare the sources", "in_progress", "Write the post", "pending"),
		result(planTool, `{"status":"success","message":"The user sees the plan."}`),
	)
	got := screen(*m)
	if strings.Contains(got, "Updating the plan") || strings.Contains(got, "update_plan") {
		t.Errorf("a stage update drew a step row:\n%s", got)
	}
	for _, want := range []string{"Plan · 1 of 3 done", "✓ Find recent coverage", "▸ Compare the sources", "○ Write the post"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q:\n%s", want, got)
		}
	}
	for _, it := range m.activity {
		if it.Tool == planTool {
			t.Errorf("update_plan left an activity item: %+v", it)
		}
	}
	if got := planStates(m); got != "done,running,pending" {
		t.Errorf("stage states: %s", got)
	}
}

// update_plan's result must not close another step: with a search still open,
// the plan's result used to be hung on the search.
func TestStageResultLeavesTheOpenStepAlone(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Compare sources")
	at(t, m, now, time.Second,
		call("web_search", `{"query":"x"}`),
		stages("Search", "in_progress", "Compare", "pending"),
		result(planTool, `{"status":"success"}`),
	)
	if len(m.activity) != 1 || m.activity[0].Tool != "web_search" || m.activity[0].Done {
		t.Fatalf("the open search was touched by update_plan's result: %+v", m.activity)
	}
}

func TestStagesFinishedTurnRecordHasNoPlanRows(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Compare sources")
	at(t, m, now, time.Second,
		stages("Search", "in_progress", "Compare", "pending"),
		result(planTool, `{"status":"success"}`),
		call("web_search", `{"query":"x"}`),
		result("web_search", `{"success":true}`),
		stages("Search", "completed", "Compare", "completed"),
		result(planTool, `{"status":"success"}`),
		event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
	)
	if got := screen(*m); strings.Contains(got, "Updating the plan") {
		t.Errorf("the finished turn kept a stage row:\n%s", got)
	}
}

// A refused list (the model gets an error and sends it again) changes nothing.
func TestStagesRefusedListKeepsTheLastOne(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Compare sources")
	at(t, m, now, time.Second,
		stages("Search", "in_progress", "Compare", "pending"),
		call(planTool, `{"items":"Search, Compare"}`),
		result(planTool, `{"status":"error","error":"items needs 1 to 8 stages"}`),
	)
	if got := planStates(m); got != "running,pending" {
		t.Errorf("a refused list moved the checklist: %s", got)
	}
	if len(m.activity) != 0 {
		t.Errorf("a refused list drew a row: %+v", m.activity)
	}
}

// The agent's own step plan names update_plan as its first step when it starts
// a staged job; that step is not shown, and once stages are up, a step plan
// does not replace them.
func TestStepPlanNeitherShowsNorReplacesStages(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Compare sources")
	at(t, m, now, time.Second, planEvent(0,
		event.PlanStep{Tool: planTool, Args: json.RawMessage(`{"items":[]}`)},
		event.PlanStep{Tool: "web_search", Args: json.RawMessage(`{"query":"x"}`)},
		event.PlanStep{Tool: "fetch_page", Args: json.RawMessage(`{"url":"https://example.com"}`)},
	))
	if got := screen(*m); strings.Contains(got, "Updating the plan") {
		t.Errorf("the step plan showed update_plan as a step:\n%s", got)
	}
	if len(m.plan.labels) != 2 || m.plan.current != 0 {
		t.Errorf("update_plan was not dropped from the step plan: %+v", m.plan)
	}
	at(t, m, now, time.Second,
		stages("Search", "in_progress", "Compare", "pending", "Write", "pending"),
		planEvent(1,
			event.PlanStep{Tool: "web_search", Args: json.RawMessage(`{"query":"x"}`)},
			event.PlanStep{Tool: "fetch_page", Args: json.RawMessage(`{"url":"https://example.com"}`)},
		),
	)
	if got := strings.Join(m.plan.labels, "|"); got != "Search|Compare|Write" {
		t.Errorf("a step plan replaced the stages: %s", got)
	}
}

func TestStagesFromTheLegacyStream(t *testing.T) {
	m, now := frameChat(t, 100, 30)
	startTurn(m, *now, "Compare sources")
	at(t, m, now, time.Second,
		event.ToolStartEvent{Type: "tool_start", Tool: "read_file"},
		event.ToolResultEvent{Type: "tool_result", Success: true, Summary: "12 lines"},
		event.ToolStartEvent{Type: "tool_start", Tool: planTool},
		event.ToolArgsEvent{Type: "tool_args", Tool: planTool, Args: json.RawMessage(`{"items":[{"content":"Read","status":"completed"},{"content":"Summarise","status":"in_progress"}]}`)},
		event.ToolResultEvent{Type: "tool_result", Success: true, Summary: "The user sees the plan."},
		event.ToolEndEvent{Type: "tool_end", Success: true},
	)
	if len(m.activity) != 1 || strings.Contains(m.activity[0].Content, "sees the plan") {
		t.Errorf("update_plan showed on the legacy stream: %+v", m.activity)
	}
	if got := planStates(m); got != "done,running" {
		t.Errorf("legacy stage states: %s", got)
	}
}

func TestFrameStagesMidTurn(t *testing.T) {
	m, now := frameChat(t, 100, 24)
	startTurn(m, *now, "Look up current fears about Bitcoin's fundamentals and write me an X post")
	at(t, m, now, time.Second,
		stages("Find recent coverage", "in_progress", "Compare the sources", "pending", "Write the post", "pending"),
		result(planTool, `{"status":"success"}`),
		call("web_search", `{"query":"bitcoin fundamentals fears this week"}`))
	at(t, m, now, 3*time.Second, result("web_search", `{"success":true}`))
	at(t, m, now, time.Second,
		stages("Find recent coverage", "completed", "Compare the sources", "in_progress", "Write the post", "pending"),
		result(planTool, `{"status":"success"}`),
		call("fetch_page", `{"url":"https://example.com/bitcoin-hashrate"}`))
	*now = now.Add(5 * time.Second)
	got := screen(*m)
	golden(t, "stages-running", got)
	if nc := noColorView(t, *m, "Plan ·", "✓", "▸", "○"); nc != got {
		t.Errorf("the NO_COLOR frame differs:\n%s", nc)
	}
}
