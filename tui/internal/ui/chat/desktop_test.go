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

func TestDesktopApprovalDetailDoesNotRepeatHeadlineTime(t *testing.T) {
	start := time.Now()
	item := ActivityItem{Tool: "pc_app", Content: "Open Google Flights", Done: true,
		At: start, End: start.Add(8 * time.Second), Approval: "approved"}
	entry := workEntry{kind: "act", text: item.Content, items: []ActivityItem{item}}
	lines := (ChatModel{}).renderActExpanded(entry, false, 100)
	if len(lines) != 1 || !strings.Contains(lines[0], "approved") || strings.Contains(lines[0], "8.0s") || strings.Contains(lines[0], ")") {
		t.Fatalf("unexpected approval detail: %v", lines)
	}
}

func TestDesktopFlightProgress(t *testing.T) {
	for raw, want := range map[string]string{
		`{"operation":"controls","app":"app:managedchrome","query":"Scroll right"}`:                                        "Check the date grid",
		`{"operation":"click","app":"app:managedchrome","control":"$58, cheapest price, Jan 24 to Jan 28 [012345abcdef]"}`: "Preview dates",
		`{"operation":"click","app":"app:managedchrome","control":"Close dialog [012345abcdef]"}`:                          "Dismiss the pop-up",
		`{"operation":"click","app":"app:managedchrome","control":"Cancel [012345abcdef]"}`:                                "Close the date grid",
		`{"operation":"click","app":"app:chrome","control":"Cancel [012345abcdef]"}`:                                       "Click control in Chrome",
		`{"operation":"open","query":"Google Flights","value":"private"}`:                                                  "Open Google Flights",
		`{"operation":"controls","app":"Managed Chrome","query":"Date grid"}`:                                              "Check the date grid",
		`{"operation":"click","app":"app:managedchrome","control":"Scroll right [012345abcdef]"}`:                          "Check later departures",
		`{"operation":"click","app":"app:managedchrome","control":"Scroll up [012345abcdef]"}`:                             "Check earlier returns",
		`{"operation":"click","app":"app:managedchrome","control":"Departure next day arrow [012345abcdef]"}`:              "Move departure one day later",
		`{"operation":"click","app":"app:managedchrome","control":"Return previous day arrow [012345abcdef]"}`:             "Move return one day earlier",
		`{"operation":"click","app":"app:chrome","control":"Return previous day arrow [012345abcdef]"}`:                    "Click control in Chrome",
		`{"operation":"click","app":"app:managedchrome","control":"Scroll right private [012345abcdef]"}`:                  "Click control in Chrome",
	} {
		if got := toolNarration("pc_app", json.RawMessage(raw), "private"); got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
	for raw, want := range map[string]string{
		`{"confirmed":true,"selected":"private","applied":false}`:                                    "Previewed dates without applying them",
		`{"calendar":{"partial":true,"lowest_first":["private"]},"status":"loading"}`:                "Read available prices while others load",
		`{"calendar":{"lowest_first":["private","private"]}}`:                                        "Read 2 date pairs",
		`{"confirmed":true,"compared_listings":[{},{}],"flight_search":{"results_status":"loaded"}}`: "Compared round-trip fares",
		`{"confirmed":true,"compared_listings":[{}],"flight_search":{"results_status":"loaded"}}`:    "Flight results loaded",
		`{"flight_search":{"results_status":"error"}}`:                                               "Flight results didn't load",
		`{"flight_search":{"results_status":"loaded"}}`:                                              "Flight results loaded",
	} {
		got := toolResultDetail(event.CanonicalToolResultEvent{Tool: "pc_app", Data: json.RawMessage(raw)})
		if got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
}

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
	listing := read
	listing.Call.Derived = "Check flight results"
	listing.Detail = "Flight results loaded"
	otherRead := read
	otherRead.Detail = listing.Detail
	log := []ActivityItem{listing, otherRead}
	folded := buildEntries(log, false, true)
	if len(folded) != 1 || len(folded[0].items) != 2 || entryText(folded[0]) != listing.Detail {
		t.Fatalf("repeated flight results did not collapse: %+v", folded)
	}
	if len(buildEntries(log, true, true)) != 2 {
		t.Fatal("expanded view lost distinct Chrome reads")
	}
	log[1].Detail = "Flight results didn't load"
	if len(buildEntries(log, false, true)) != 2 {
		t.Fatal("a search error was folded into an earlier success")
	}
	if item("refresh", "app:managedchrome").Content != "Refresh Google Flights" {
		t.Fatal("missing flight refresh narration")
	}
	if item("calculate", "Calculator").Content != "Click Calculator buttons and check the display" {
		t.Fatal("missing Calculator action narration")
	}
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
