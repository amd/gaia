// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package chat

import (
	"encoding/json"
	"github.com/amd/gaia/tui/internal/event"
	"testing"
)

func TestDesktopWorkLog(t *testing.T) {
	item := func(op, app string) ActivityItem {
		args, _ := json.Marshal(map[string]string{"operation": op, "app": app, "control": "private [1234]", "value": "private", "description": "private"})
		call := describeCall("pc_app", args, "private")
		content := toolNarration("pc_app", args, "private")
		if content != call.Derived {
			t.Fatalf("inconsistent narration: %q vs %q", content, call.Derived)
		}
		return ActivityItem{Kind: "tool", Tool: "pc_app", Content: content, Call: call, Done: true}
	}
	read := item("controls", "app:managedchrome")
	if read.Content != "Read Chrome" || item("type", "app:unknown").Content != "Enter text" {
		t.Fatal("desktop data leaked into the work log")
	}
	entry := workEntry{kind: "act", items: []ActivityItem{read}, src: headDerived, text: read.Content}
	if !canJoin(entry, read, read.Content, headDerived) {
		t.Fatal("sequential Chrome reads should fold")
	}
	failed := read
	failed.Detail = "failed"
	permission := read
	permission.Approval = approvalWaiting
	for _, next := range []ActivityItem{failed, permission, item("controls", "Slack"), item("click", "app:managedchrome")} {
		if canJoin(entry, next, next.Content, headDerived) {
			t.Fatalf("folded distinct action %v", next)
		}
	}
	click := item("click", "app:managedchrome")
	entry.items = []ActivityItem{click}
	entry.text = click.Content
	if canJoin(entry, click, click.Content, headDerived) {
		t.Fatal("repeated clicks must stay visible")
	}
	result := event.CanonicalToolResultEvent{Tool: "pc_app", Preview: "private", Data: json.RawMessage(`{"confirmed":true,"calendar_status":"loading"}`)}
	if got := toolResultDetail(result); got != "Waiting for calendar prices" {
		t.Fatal(got)
	}
}
