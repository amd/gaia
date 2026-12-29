// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/event"
)

func TestComputerConnectorActivity(t *testing.T) {
	for _, tc := range []struct{ verb, args, label string }{
		{"pc_find", `{"kind":"app","query":"slack"}`, "Find Slack"},
		{"pc_find", `{"kind":"app","query":"private"}`, "Find an app"},
		{"pc_act", `{"address":"app:slack","action":"quit","value":"private"}`, "Quit Slack"},
		{"pc_act", `{"address":"app:private","action":"launch"}`, "Open an app"},
		{"pc_set", `{"address":"setting:dark_mode","value":"on"}`, "Change dark mode"},
		{"pc_get", `{"address":"window:private"}`, "Check a window"},
		{"pc_find", `{"kind":"setting","query":"dark mode"}`, "Find dark mode"},
		{"pc_find", `{"kind":"setting","query":"volume"}`, "Find volume"},
		{"pc_get", `{"address":"setting:volume"}`, "Check volume"},
		{"pc_wait", `{}`, "Wait for a desktop change"},
		{"pc_batch", `{}`, "Run desktop steps"},
		{"pc_save", `{}`, "Save desktop state"},
		{"pc_restore", `{}`, "Restore desktop state"},
		{"pc_look", `{}`, "Inspect the screen"},
		{"request_app_access", `{"app":"slack"}`, "Request access to Slack"},
	} {
		tool := "mcp_gaia-computer_" + tc.verb
		if got := toolNarration(tool, json.RawMessage(tc.args), "private"); got != tc.label {
			t.Errorf("%s: got %q, want %q", tool, got, tc.label)
		}
	}
	if got := toolNarration("mcp_other_pc_find", nil, "custom narration"); got != "custom narration" {
		t.Fatal(got)
	}
}

func TestComputerConnectorResults(t *testing.T) {
	for _, tc := range []struct {
		verb, data, detail string
		ok                 bool
	}{
		{"pc_find", `{"results":[{"title":"private"}],"total":1}`, "1 match", true},
		{"pc_find", `{"results":[],"total":0}`, "No matches", true},
		{"pc_find", `{"results":[],"total":17}`, "17 matches", true},
		{"pc_act", `{"confirmed":true,"running":false}`, "Confirmed", true},
		{"pc_set", `{"confirmed":false,"value":"private"}`, "Change not confirmed", false},
		{"pc_act", `{}`, "Change not confirmed", false},
		{"pc_act", `{"confirmed":true,"success":false}`, "Desktop action failed", false},
		{"pc_restore", `{"confirmed":false}`, "Change not confirmed", false},
		{"pc_batch", `{"completed":1,"of":3,"stopped_at":2}`, "Stopped on step 2 of 3", false},
		{"pc_batch", `{"completed":2,"of":2}`, "Completed 2 steps", true},
		{"pc_batch", `{"completed":0,"of":2}`, "Stopped on step 1 of 2", false},
		{"pc_wait", `{"met":false}`, "Condition not met", false},
		{"pc_batch", `{"of":1,"completed":0,"results":[{"do":"wait","met":false}]}`, "Condition not met", false},
		{"pc_wait", `{}`, "Condition not met", false},
		{"pc_wait", `{"met":true}`, "Condition met", true},
		{"pc_batch", `{"completed":2,"of":2,"results":[{"met":false},{"confirmed":true}]}`, "Some steps could not be verified", false},
		{"pc_batch", `{"completed":1,"of":1,"results":[{"confirmed":false}]}`, "Some steps could not be verified", false},
		{"pc_batch", `{}`, "Steps not confirmed", false},
		{"pc_batch", `{"of":2,"completed":2,"stopped_at":2}`, "Steps not confirmed", false},
		{"pc_batch", `{"of":2,"completed":2,"results":[{"confirmed":true}]}`, "Steps not confirmed", false},
		{"pc_get", `{"value":"private"}`, "", true},
	} {
		for _, wrapped := range []bool{false, true} {
			tool := "mcp_gaia-computer_" + tc.verb
			data := json.RawMessage(tc.data)
			if wrapped {
				data, _ = json.Marshal(map[string]string{"content": tc.data})
			}
			m, _ := newTestModel(t)
			m.streaming = true
			m = feed(t, m, event.CanonicalToolCallEvent{Type: "tool_call", Tool: tool}, event.CanonicalToolResultEvent{Type: "tool_result", Tool: tool, Data: data, Preview: "private"})
			item := m.activity[0]
			if item.Success == nil || *item.Success != tc.ok || item.Detail != tc.detail {
				t.Errorf("%s wrapped=%t: %q want %q, success=%v", tc.data, wrapped, item.Detail, tc.detail, item.Success)
			}
		}
	}
}

func TestComputerResultMatchesOpenTool(t *testing.T) {
	m, _ := newTestModel(t)
	m.streaming = true
	m = feed(t, m, event.CanonicalToolCallEvent{Type: "tool_call", Tool: "mcp_gaia-computer_pc_find"}, event.CanonicalToolCallEvent{Type: "tool_call", Tool: "pc_app"}, event.CanonicalToolResultEvent{Type: "tool_result", Tool: "mcp_gaia-computer_pc_find", Data: json.RawMessage(`{"total":2}`)})
	if !m.activity[0].Done || m.activity[1].Done || !strings.Contains(m.activity[0].Detail, "2 matches") {
		t.Errorf("wrong activity row: %+v", m.activity)
	}
}

func TestComputerConnectorGrouping(t *testing.T) {
	for _, tc := range []struct {
		verb string
		want int
	}{{"pc_find", 1}, {"pc_get", 1}, {"pc_set", 2}, {"pc_act", 2}, {"pc_batch", 2}} {
		tool := "mcp_gaia-computer_" + tc.verb
		item := ActivityItem{Kind: "tool", Tool: tool, Done: true, Call: describeCall(tool, nil, "")}
		rows := buildEntries([]ActivityItem{item, item}, false, true)
		if len(rows) != tc.want {
			t.Errorf("%s got %d rows, want %d", tool, len(rows), tc.want)
		}
		failed := item
		ok := false
		failed.Success = &ok
		if len(buildEntries([]ActivityItem{item, failed}, false, true)) != 2 {
			t.Errorf("%s folded a failure", tool)
		}
	}
}

func TestComputerConnectorQuestion(t *testing.T) {
	for _, allow := range []bool{true, false} {
		m, _ := newTestModel(t)
		tool := "mcp_gaia-computer_pc_act"
		m.activity = []ActivityItem{{Kind: "tool", Tool: tool}}
		m.awaitApproval("connector_question")
		if len(m.activity) != 1 || m.activity[0].Approval != approvalWaiting {
			t.Fatalf("expected one waiting step: %+v", m.activity)
		}
		outcome := "declined by you"
		if allow {
			outcome = "approved"
		}
		m.recordApproval("connector_question", outcome, allow)
		if m.activity[0].Done {
			t.Fatal("approval alone finished the action")
		}
		m.setOpenToolOutcome(tool, allow, "")
		if m.activity[0].Approval != outcome || !m.activity[0].Done {
			t.Fatalf("decision lost: %+v", m.activity)
		}
	}
	m, _ := newTestModel(t)
	m.activity = []ActivityItem{{Kind: "tool", Tool: "pc_app"}, {Kind: "tool", Tool: "mcp_gaia-computer_pc_act"}}
	m.awaitApproval("connector_question")
	if len(m.activity) != 3 || m.activity[1].Approval != "" {
		t.Fatal("guessed which pending tool owns the question")
	}
}
