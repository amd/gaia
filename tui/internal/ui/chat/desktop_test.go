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

func TestDesktopReadingIntent(t *testing.T) {
	for query, want := range map[string]string{
		"window Private | Visible Document": "Read the visible page",
		"Visual Table":                      "Read visible rows",
		"visible table":                     "Read visible rows",
		"visible document Private":          "Read the app",
	} {
		info := desktopCall(json.RawMessage(`{"operation":"controls","app":"unknown","query":"` + query + `"}`))
		if info.Derived != want {
			t.Errorf("%s: got %q, want %q", query, info.Derived, want)
		}
	}
}

func TestDesktopFoldVerifiedSlideInsertion(t *testing.T) {
	var items []ActivityItem
	for _, args := range []string{
		`{"operation":"controls","app":"LibreOffice Impress","query":"Slide"}`,
		`{"operation":"expand","app":"app:simpress","control":"Slide [abcdef123456]"}`,
		`{"operation":"controls","app":"app:simpress","query":"New Slide"}`,
		`{"operation":"press","app":"app:simpress","control":"New Slide Ctrl+M [abcdef123456]"}`,
	} {
		call := desktopCall(json.RawMessage(args))
		items = append(items, ActivityItem{Kind: "note", Content: "Let me look for the Slide menu."},
			ActivityItem{Kind: "tool", Tool: "pc_app", Call: call, Content: call.Derived, Done: true})
	}
	items[3].Detail = "Section expanded"
	if got := buildEntries(items, false, true); len(got) != 1 || entryText(got[0]) != "Added a slide in Impress" || len(got[0].items) != 4 {
		t.Fatalf("expected one verified edit, got %+v", got)
	}
	if len(buildEntries(items, true, true)) != 8 {
		t.Fatal("lost expanded actions")
	}
	items[7].DesktopUnconfirmed = true
	if len(buildEntries(items, false, true)) == 1 {
		t.Fatal("hid uncertainty")
	}
	items[7].DesktopUnconfirmed = false
	items[0].Content = "Should I add this slide?"
	if len(buildEntries(items, false, true)) == 1 {
		t.Fatal("hid a question")
	}
}

func TestDesktopPreambleRemainsInExpandedView(t *testing.T) {
	call := desktopCall(json.RawMessage(`{"operation":"controls","app":"LibreOffice Impress","query":"slide title"}`))
	note := "I'll help you set the title on the slide in LibreOffice Impress. Let me first find the slide title control."
	items := []ActivityItem{{Kind: "note", Content: note}, {Kind: "tool", Tool: "pc_app", Call: call, Content: call.Derived, Done: true}}
	if len(buildEntries(items, false, true)) != 1 || len(buildEntries(items, true, true)) != 2 {
		t.Fatal("expected just the action when folded and the original narration on expansion")
	}
	for _, text := range []string{note + " Is that right?", "I found the title.", "I'll help you in Paint. Let me first find the label."} {
		items[0].Content = text
		if len(buildEntries(items, false, true)) != 2 {
			t.Errorf("hid %q", text)
		}
	}
}

func TestDesktopImpressActivityNamesOnlyKnownFields(t *testing.T) {
	for _, tc := range []struct{ op, app, query, control, want string }{
		{"compose_slide", "", "", "", "Create and verify a slide in Impress"},
		{"press", "app:simpress", "", "New Slide Ctrl+M [abcdef123456]", "Add a slide in Impress"},
		{"controls", "app:simpress", "slide position", "", "Check the slide number in Impress"},
		{"controls", "LibreOffice Impress", "slide body", "", "Find the text placeholder in Impress"},
		{"controls", "app:simpress", "slide title", "", "Find the slide title in Impress"},
		{"controls", "app:simpress", "private", "", "Read LibreOffice Impress"},
		{"type", "app:simpress", "slide body", "", "Add body text in Impress"},
		{"type", "app:simpress", "slide title", "", "Set the slide title in Impress"},
		{"type", "app:simpress", "slide body", "Other", "Enter text in Impress"},
		{"type", "app:simpress", "", "Click to add Title [abcdef123456]", "Set the slide title in Impress"},
		{"type", "LibreOffice Impress", "", "Click to add Text [abcdef123456]", "Add body text in Impress"},
		{"type", "app:simpress", "", "private [abcdef123456]", "Enter text in Impress"},
		{"dismiss", "app:simpress", "", "Select a Template [abcdef123456]", "Close the Impress template picker"},
		{"open", "", "LibreOffice Calc", "", "Open LibreOffice Calc"},
	} {
		args, err := json.Marshal(map[string]string{"operation": tc.op, "app": tc.app, "query": tc.query, "control": tc.control, "value": "private"})
		if err != nil {
			t.Fatal(err)
		}
		if got := desktopCall(args).Derived; got != tc.want {
			t.Errorf("got %q, want %q", got, tc.want)
		}
	}
}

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

func TestPrimaryScreenProgress(t *testing.T) {
	info := desktopCall(json.RawMessage(`{"operation":"controls","app":"Primary display","query":"Describe everything visible on the screen in detail."}`))
	if info.Derived != "Read the primary screen locally" || info.desktopStep != "image" {
		t.Fatalf("unexpected primary display progress: %+v", info)
	}
}

func TestDesktopPointerFailureOmitsInternalInstructions(t *testing.T) {
	for _, detail := range []string{
		"Did not click: another window is in front of the control or has taken the focus. Call pc_find again once it is gone.",
		"No resource at private. The visual label changed or moved. Find it again.",
		"No resource at private. The window image changed size. Find the target again.",
	} {
		it := ActivityItem{Tool: "pc_app", Detail: detail}
		got := failureLine(it, true)
		if !strings.Contains(got, "no click") || strings.Contains(got, "pc_find") || strings.Contains(got, "private") {
			t.Fatalf("unexpected desktop failure: %s", got)
		}
	}
}

func TestDesktopLayoutProgress(t *testing.T) {
	info := desktopCall(json.RawMessage(`{"operation":"find","query":"desktop layout"}`))
	if info.Derived != "Check open windows" || info.Category != "desktop-read" {
		t.Fatalf("unexpected layout progress: %+v", info)
	}
}

func TestDesktopVisualWindowProgress(t *testing.T) {
	for _, query := range []string{"visual question private", "visual menu private", "window private | Visual overview", "window private|visual label private"} {
		args, err := json.Marshal(map[string]string{"operation": "controls", "app": "Paint", "query": query})
		if err != nil {
			t.Fatal(err)
		}
		info := desktopCall(args)
		if info.desktopStep != "image" || info.Derived != "Check the window image in Paint" {
			t.Fatalf("unexpected image progress for %q: %+v", query, info)
		}
	}
}

func TestDesktopWindowActionsKeepPrivateTextOutOfProgress(t *testing.T) {
	for raw, want := range map[string]string{
		`{"operation":"controls","app":"app:mspaint","query":"visual icon private"}`:                   "Check the window image in Paint",
		`{"operation":"reorder","app":"app:notepad","control":"private","value":"after confidential"}`: "Arrange tabs in Notepad",
		`{"operation":"scroll","app":"app:notepad","value":"down"}`:                                    "Scroll down in Notepad",
		`{"operation":"scroll","app":"app:notepad","value":"private"}`:                                 "Scroll in Notepad",
		`{"operation":"drag","app":"app:mspaint","control":"private","value":"10,10 30,30"}`:           "Draw a shape in Paint",
		`{"operation":"dismiss","app":"app:slack","control":"private [012345abcdef]"}`:                 "Dismiss dropdown in Slack",
		`{"operation":"controls","app":"Clock","query":"visual icon private"}`:                         "Check the window image in Clock",
		`{"operation":"controls","app":"unknown","query":"visual label private"}`:                      "Check the screen",
	} {
		if got := toolNarration("pc_app", json.RawMessage(raw), "private"); got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
}

func TestDesktopSectionAndWindowReceipts(t *testing.T) {
	for raw, want := range map[string]string{
		`{"action":"scroll","confirmed":true,"moved":true,"direction":"down","pane":"left"}`:                    "Scrolled the left pane down",
		`{"action":"scroll","confirmed":true,"moved":true,"direction":"up","pane":"private"}`:                   "Scrolled up",
		`{"action":"scroll","confirmed":true,"moved":true,"direction":"up"}`:                                    "Scrolled up",
		`{"action":"scroll","confirmed":true,"moved":false,"edge":"bottom"}`:                                    "Already at the bottom",
		`{"action":"scroll","confirmed":true,"moved":true,"direction":"private"}`:                               "",
		`{"action":"expand","now":"expanded","confirmed":true}`:                                                 "Section expanded",
		`{"action":"collapse","now":"collapsed","confirmed":true}`:                                              "Section collapsed",
		`{"action":"collapse","now":"expanded","confirmed":true}`:                                               "",
		`{"action":"expand","now":"expanded","confirmed":false}`:                                                "",
		`{"results":[{"name":"private","properties":{"source":"window image","window_region":"middle left"}}]}`: "Window match · middle left",
		`{"results":[{"properties":{"source":"window image","window_region":"private"}}]}`:                      "",
		`{"results":[{"properties":{"source":"window image","window_region":"center"}}],"more":true}`:           "",
	} {
		if got := toolResultDetail(event.CanonicalToolResultEvent{Tool: "pc_app", Data: json.RawMessage(raw)}); got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
	if got := desktopCall(json.RawMessage(`{"operation":"collapse","app":"app:slack","control":"private"}`)).Derived; got != "Collapse section in Slack" {
		t.Errorf("unexpected section narration %q", got)
	}
}

func TestDesktopNotepadProgress(t *testing.T) {
	for raw, want := range map[string]string{
		`{"operation":"collapse","app":"app:notepad","control":"View [012345abcdef]"}`: "Close the View menu in Notepad",
		`{"operation":"expand","app":"app:notepad","control":"Edit [012345abcdef]"}`:   "Open the Edit menu in Notepad",
		`{"operation":"controls","app":"app:notepad","query":"visual menu View"}`:      "Check the View menu in Notepad",
		`{"operation":"controls","app":"Notepad","query":"Edit menu"}`:                 "Check the Edit menu in Notepad",
		`{"operation":"controls","app":"Notepad","query":"Word wrap"}`:                 "Check Word wrap in Notepad",
		`{"operation":"click","app":"app:notepad","control":"File [012345abcdef]"}`:    "Click the File menu in Notepad",
		`{"operation":"click","app":"app:notepad","control":"Private [012345abcdef]"}`: "Click control in Notepad",
		`{"operation":"click","app":"app:notepad","control":"View"}`:                   "Click control in Notepad",
	} {
		if got := desktopCall(json.RawMessage(raw)).Derived; got != want {
			t.Errorf("%s: got %q, want %q", raw, got, want)
		}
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
		`{"confirmed":true,"action":"reorder","transferred":true,"address":"private"}`:               "Moved tab between windows",
		`{"confirmed":true,"action":"reorder","changed":false}`:                                      "Tabs already in order",
		`{"confirmed":true,"action":"reorder","changed":true}`:                                       "Verified tab order",
		`{"flight_search":{"results_status":"loaded"}}`:                                              "Flight results loaded",
	} {
		got := toolResultDetail(event.CanonicalToolResultEvent{Tool: "pc_app", Data: json.RawMessage(raw)})
		if got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
}

func TestDesktopPreparationDetails(t *testing.T) {
	slider := desktopCall(json.RawMessage(`{"operation":"type","app":"app:settings","control":"Volume [012345abcdef]","value":"30"}`))
	if slider.Derived != "Adjust volume in Settings" {
		t.Fatalf("unexpected slider label: %s", slider.Derived)
	}
	for tool, payload := range map[string]string{
		"load_skill":   `{"instructions":"private","directory":"private"}`,
		"search_tools": `{"docs":"private"}`,
	} {
		e := event.CanonicalToolResultEvent{Tool: tool, Data: json.RawMessage(payload), Preview: "private"}
		if got := toolResultDetail(e); got != "" {
			t.Errorf("%s exposed %q", tool, got)
		}
		e.Data = json.RawMessage(`{"success":false,"error":"missing"}`)
		e.Preview = "missing"
		if !strings.Contains(toolResultDetail(e), "missing") {
			t.Errorf("%s lost error", tool)
		}
	}
	for query, want := range map[string]string{"Settings": "Open Settings", "private": "Open desktop app"} {
		args, _ := json.Marshal(map[string]string{"operation": "open", "query": query})
		if got := desktopCall(args).Derived; got != want {
			t.Errorf("got %s, want %s", got, want)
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
	section := []ActivityItem{item("controls", "Slack"), item("collapse", "app:slack"), item("controls", "Slack")}
	section[1].Detail = "Section collapsed"
	if entries := buildEntries(section, false, true); len(entries) != 1 || len(entries[0].items) != 3 || entryText(entries[0]) != "Collapsed a section in Slack" {
		t.Fatalf("missing verified section summary: %+v", entries)
	}
	if len(buildEntries(section, true, true)) != 3 {
		t.Fatal("expanded log lost checks")
	}
	for _, different := range []ActivityItem{item("controls", "Clock"), item("collapse", "Slack")} {
		if len(buildEntries(append(section[:2:2], different), false, true)) != 3 {
			t.Fatal("folded distinct activity")
		}
	}
	section[1].DesktopUnconfirmed = true
	if len(buildEntries(section, false, true)) != 3 {
		t.Fatal("unconfirmed change was folded")
	}
	settings := []ActivityItem{item("controls", "Settings"), item("controls", "app:settings"), item("toggle", "Settings"), item("controls", "Settings")}
	if entries := buildEntries(settings, false, true); len(entries) != 3 || len(entries[0].items) != 2 || entries[0].text != "Read Settings" || entries[1].text != "Toggle control in Settings" {
		t.Fatalf("Settings reads should group around the change: %+v", entries)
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

func TestPendingGridReadsKeepOneOutcomeWithoutHidingClicks(t *testing.T) {
	open := ActivityItem{Kind: "tool", Tool: "pc_app", Done: true, Detail: "Waiting for calendar prices",
		Call: callInfo{Category: "desktop", Derived: "Open the date grid"}}
	read := open
	read.Call = callInfo{Category: "desktop-read", Derived: "Check the date grid"}
	note := ActivityItem{Kind: "note", Content: "Prices are still loading. Let me inspect the grid."}
	log := []ActivityItem{open, note, read, note, read}
	for _, finished := range []bool{false, true} {
		got := buildEntries(log, false, finished)
		if len(got) != 1 || len(got[0].items) != 3 || entryText(got[0]) != open.Call.Derived {
			t.Fatalf("expected one grid action, got %+v", got)
		}
		if expanded := buildEntries(log, true, finished); len(expanded) != len(log) {
			t.Fatalf("expanded log lost detail: %+v", expanded)
		}
	}
	pan := open
	pan.Call.Derived = "Check later departures"
	moves := []ActivityItem{open, note, read, pan}
	live := buildEntries(moves, false, false)
	if len(live) != 2 || !live[0].supersededWait || live[1].supersededWait {
		t.Fatalf("only the latest wait should be visible: %+v", live)
	}
	if done := buildEntries(moves, false, true); !done[1].supersededWait {
		t.Fatal("finished turn still shows a live wait")
	}
	failed, approved, loaded := read, read, read
	failed.Detail, approved.Approval, loaded.Detail = "failed", "approved", "Read 5 date pairs"
	for _, next := range []ActivityItem{open, failed, approved, loaded} {
		if len(buildEntries([]ActivityItem{open, note, next}, false, true)) != 3 {
			t.Fatalf("lost a distinct event: %+v", next)
		}
	}
	note.Content = "Prices are loading. I found 5 dates."
	if len(buildEntries([]ActivityItem{open, note, read}, false, true)) != 3 {
		t.Fatal("lost a note with results")
	}
}

func TestUnconfirmedDesktopChangeHasItsOwnOutcome(t *testing.T) {
	ok := false
	m := ChatModel{activity: []ActivityItem{{Kind: "tool", Tool: "pc_app", Content: "Click control",
		Done: true, Success: &ok, Detail: "failed: private"}}}
	m.setToolOutputAt(0, event.CanonicalToolResultEvent{Tool: "pc_app", Data: json.RawMessage("{\"unconfirmed_change\":true,\"error\":\"private\"}")})
	entry := workEntry{kind: "act", text: "Click control", items: m.activity}
	folded := strings.Join(m.renderAct(entry, true, false, 96), " ")
	if !strings.Contains(folded, "change not verified") || strings.Contains(folded, "private") ||
		strings.Contains(folded, "paused") || !failedItem(m.activity[0]) {
		t.Fatalf("unexpected folded outcome %s", folded)
	}
}

func TestDesktopTakeoverKeepsFailureInDetailsOnly(t *testing.T) {
	for _, tc := range []struct {
		tool, reason string
		paused       bool
	}{
		{"pc_app", "Cannot verify the paused Calculator state. No buttons clicked.", true},
		{"pc_app", "The user resumed control. Recheck the target when idle.", true},
		{"pc_app", "The user is active. Pause until they ask to resume.", true},
		{"pc_app", "User input interrupted the action. Check the current app and result before continuing. Do not replay a previous action.", true},
		{"pc_app", "Window unavailable", false},
		{"file_write", "The user resumed control. Recheck the target when idle.", false},
	} {
		ok := false
		m := ChatModel{activity: []ActivityItem{{Kind: "tool", Tool: tc.tool, Content: "Check target",
			Done: true, Success: &ok, Detail: "failed: " + tc.reason}}}
		data, err := json.Marshal(map[string]string{"status": "error", "error": tc.reason})
		if err != nil {
			t.Fatal(err)
		}
		m.setToolOutputAt(0, event.CanonicalToolResultEvent{Tool: tc.tool, Data: data})
		entry := workEntry{kind: "act", text: "Check target", items: m.activity}
		folded := strings.Join(m.renderAct(entry, true, false, 110), " ")
		if strings.Contains(folded, "paused") != tc.paused || strings.Contains(folded, "failed") == tc.paused {
			t.Errorf("%s %s: %s", tc.tool, tc.reason, folded)
		}
		if !failedItem(m.activity[0]) || !strings.Contains(m.activity[0].Detail, tc.reason) {
			t.Errorf("lost the original result for %s", tc.reason)
		}
	}
}

func TestClockActivityNamesOnlyKnownSections(t *testing.T) {
	call := desktopCall(json.RawMessage(`{"operation":"click","app":"Clock","query":"Stopwatch"}`))
	if call.Derived != "Check Clock · Stopwatch" {
		t.Fatal(call.Derived)
	}
	for detail, want := range map[string]string{
		"Already selected":      "Checked Clock · Stopwatch",
		"Clicked · middle left": "Clicked in Clock · Stopwatch",
		"":                      "",
	} {
		if got := targetOutcome(ActivityItem{Call: call, Detail: detail}); got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
	private := desktopCall(json.RawMessage(`{"operation":"click","app":"Clock","query":"Private"}`))
	if private.desktopTab != "" || private.Derived != "Check Clock and click if needed" {
		t.Fatal("unexpected free-form query in Clock headline")
	}
}

func TestTargetedDesktopClickRendersOnlyVerifiedOutcome(t *testing.T) {
	args := json.RawMessage(`{"operation":"click","app":"Slack","query":"visual label Private"}`)
	yes := true
	note := ActivityItem{Kind: "note", Content: "I'll click the Files label in Slack."}
	call := ActivityItem{Kind: "tool", Tool: "pc_app", Call: desktopCall(args), Done: true, Success: &yes}
	for raw, want := range map[string]string{
		`{"confirmed":true,"action":"click","results":[{"properties":{"source":"window image","window_region":"top left"}}]}`:  "Clicked in Slack · top left",
		`{"confirmed":true,"action":"controls","already_selected":true}`:                                                       "Checked Slack · already selected",
		`{"confirmed":true,"action":"click","now":"selected"}`:                                                                 "Clicked in Slack · selection verified",
		`{"confirmed":false,"action":"click","results":[{"properties":{"source":"window image","window_region":"top left"}}]}`: "Check Slack and click if needed",
		`{"confirmed":true,"action":"click","unconfirmed_change":true,"now":"selected"}`:                                       "Check Slack and click if needed",
	} {
		call.Detail = toolResultDetail(event.CanonicalToolResultEvent{Tool: "pc_app", Data: json.RawMessage(raw)})
		items := []ActivityItem{note, call}
		entries := buildEntries(items, false, true)
		if len(entries) != 1 || entryText(entries[0]) != want || entries[0].items[0].Detail != "" {
			t.Errorf("got %+v, want %q", entries, want)
		}
		if expanded := buildEntries(items, true, true); len(expanded) != 2 || expanded[1].items[0].Detail != call.Detail {
			t.Fatal("lost evidence in expanded view")
		}
	}
	note.Content = "I'll click Home and check your messages."
	call.Detail = "Already selected"
	call.DesktopUnconfirmed = true
	entries := buildEntries([]ActivityItem{note, call}, false, true)
	if len(entries) != 2 || entryText(entries[1]) != "Check Slack and click if needed" {
		t.Fatal("hid a compound note or claimed an uncertain selection")
	}
}

func TestVisualQuestionIsReadOnly(t *testing.T) {
	info := desktopCall(json.RawMessage(`{"operation":"controls","app":"Paint","query":"visual question"}`))
	if info.Derived != "Check the window image in Paint" || info.Category != "desktop-read" {
		t.Fatalf("unexpected visual question: %+v", info)
	}
}

func TestWindowOverviewNamesTheCaptureWithoutAControl(t *testing.T) {
	info := desktopCall(json.RawMessage(`{"operation":"controls","app":"Paint","query":"visual overview"}`))
	if info.Derived != "Check the window image in Paint" || info.Category != "desktop-read" {
		t.Fatalf("unexpected overview: %+v", info)
	}
}

func TestDesktopRepeatedReadsMatchOnlyOneWindowTarget(t *testing.T) {
	read := func(app string) ActivityItem {
		args, _ := json.Marshal(map[string]string{"operation": "controls", "app": app})
		return ActivityItem{Kind: "tool", Tool: "pc_app", Call: desktopCall(args), Done: true}
	}
	a := read("PrivateEditor")
	b := read("OtherEditor")
	if entries := buildEntries([]ActivityItem{a, a, b}, false, true); len(entries) != 2 || len(entries[0].items) != 2 {
		t.Fatalf("unexpected read groups %+v", entries)
	}
	b = a
	b.DesktopUnconfirmed = true
	if len(buildEntries([]ActivityItem{a, b}, false, true)) != 2 {
		t.Fatal("hid an unconfirmed read")
	}
	if read("app:charmap").Call.Derived != "Read Character Map" {
		t.Fatal("missing Windows display name")
	}
}

func TestControlClicksKeepLookupAndExpandedEvidence(t *testing.T) {
	step := func(op, app string) ActivityItem {
		args, _ := json.Marshal(map[string]string{"operation": op, "app": app})
		return ActivityItem{Kind: "tool", Tool: "pc_app", Call: desktopCall(args), Done: true}
	}
	read, click := step("controls", "Paint"), step("click", "app:mspaint")
	items := []ActivityItem{read, click, read, click, read}
	got := buildEntries(items, false, true)
	if len(got) != 1 || got[0].desktopSummary != "Checked Paint after 2 clicks" || len(got[0].items) != 5 {
		t.Fatalf("unexpected compact view %+v", got)
	}
	withFind := append([]ActivityItem{step("find", "")}, items[:3]...)
	got = buildEntries(withFind, false, true)
	if len(got) != 2 || got[1].desktopSummary != "Clicked in Paint and checked the window" || len(got[1].items) != 3 {
		t.Fatalf("lost app lookup or click evidence %+v", got)
	}
	for _, op := range []string{"open", "launch"} {
		got = buildEntries(append([]ActivityItem{step(op, "Paint")}, items...), false, true)
		if len(got) != 2 || got[0].items[0].Call.desktopStep != op || got[1].desktopSummary != "Checked Paint after 2 clicks" {
			t.Fatalf("lost launch or verification: %+v", got)
		}
	}
	if len(buildEntries(items, true, true)) != 5 || len(buildEntries(items, false, false)) == 1 {
		t.Fatal("folded expanded or live clicks")
	}
	paused, unconfirmed, detail, failed := click, click, click, click
	paused.DesktopPaused = true
	unconfirmed.DesktopUnconfirmed = true
	detail.Detail = "Check the app"
	ok := false
	failed.Success = &ok
	for _, mid := range []ActivityItem{paused, unconfirmed, detail, failed, step("click", "Notepad"), step("press", "Paint")} {
		if len(buildEntries([]ActivityItem{read, mid, read}, false, true)) == 1 {
			t.Fatal("hid an interruption, detail or unrelated action")
		}
	}
	for _, seq := range [][]ActivityItem{items[:4], {read, click, click, read}, {click, read, click, read}} {
		if len(buildEntries(seq, false, true)) == 1 {
			t.Fatal("claimed an unobserved click")
		}
	}
}

func TestDesktopSearchSummaryPreservesDetailsAndFailures(t *testing.T) {
	step := func(op, app, control string) ActivityItem {
		args, _ := json.Marshal(map[string]string{"operation": op, "app": app, "query": "Character Map", "control": control})
		return ActivityItem{Kind: "tool", Tool: "pc_app", Call: desktopCall(args), Done: true}
	}
	read := step("controls", "Character Map", "")
	click := step("click", "app:charmap", "Search [abcdef123456]")
	items := []ActivityItem{step("open", "", ""), read, step("type", "charmap", ""), read, click, read}
	got := buildEntries(items, false, true)
	if len(got) != 1 || got[0].desktopSummary != "Searched in Character Map" || len(got[0].items) != len(items) {
		t.Fatalf("unexpected summary %+v", got)
	}
	if len(buildEntries(items, true, true)) != len(items) {
		t.Fatal("lost expanded steps")
	}
	for _, bad := range []ActivityItem{
		step("controls", "Notepad", ""), click,
		{Kind: "tool", Tool: "pc_app", Done: true, Call: read.Call, DesktopUnconfirmed: true},
		{Kind: "tool", Tool: "pc_app", Done: true, Call: read.Call, Detail: "failed"},
	} {
		if len(buildEntries(append(items, bad), false, true)) == 1 {
			t.Fatal("folded a different app, duplicate click or unverified outcome")
		}
	}
}

func TestDesktopImageClickSummary(t *testing.T) {
	step := func(op, app, query string) ActivityItem {
		args, _ := json.Marshal(map[string]string{"operation": op, "app": app, "query": query})
		return ActivityItem{Kind: "tool", Tool: "pc_app", Call: desktopCall(args), Done: true}
	}
	find := step("find", "", "PrivateEditor")
	icon := step("controls", "app:privateeditor", "visual icon play")
	icon.Detail = "Window match · bottom center"
	click := step("click", "privateeditor", "")
	check := step("controls", "privateeditor", "visual label secret")
	check.Detail = "Window match · top left"
	read := step("controls", "privateeditor", "secret")
	miss := icon
	miss.Detail = ""
	miss.Approval = "approved"
	search := []ActivityItem{miss, icon}
	folded := buildEntries(search, false, true)
	if len(folded) != 1 || len(folded[0].items) != 2 || entryText(folded[0]) != "Check the screen" ||
		len(buildEntries(search, true, true)) != 2 {
		t.Fatalf("image search did not retain its history: %+v", folded)
	}
	if len(buildEntries([]ActivityItem{icon, check}, false, true)) != 2 {
		t.Fatal("lost distinct matches")
	}
	miss.Success = new(bool)
	if len(buildEntries([]ActivityItem{miss, icon}, false, true)) != 2 {
		t.Fatal("lost failed observation")
	}
	items := []ActivityItem{find, read, icon, click, read, check}
	entries := buildEntries(items, false, true)
	if len(entries) != 1 || len(entries[0].items) != len(items) || entryText(entries[0]) != "Clicked and checked the screen" {
		t.Fatalf("bad image summary: %+v", entries)
	}
	if len(buildEntries(items, true, true)) != len(items) || len(buildEntries(items, false, false)) < 2 {
		t.Fatal("lost expanded or live activity")
	}
	for _, fail := range []string{"failure", "interrupted", "unconfirmed", "declined", "different", "missing", "repeat", "open"} {
		t.Run(fail, func(t *testing.T) {
			bad := append([]ActivityItem(nil), items...)
			switch fail {
			case "failure":
				bad[5].Success = new(bool)
			case "interrupted":
				bad[3].DesktopPaused = true
			case "unconfirmed":
				bad[3].DesktopUnconfirmed = true
			case "declined":
				bad[3].Approval = "declined"
			case "different":
				bad[5].Call.desktopTarget = "another"
			case "missing":
				bad[2].Detail = ""
			case "repeat":
				bad = append(bad, click, check)
			case "open":
				bad[5].Done = false
			}
			if len(buildEntries(bad, false, true)) < 2 {
				t.Fatal("summarized an incomplete or different action")
			}
		})
	}
}

func TestDesktopRouteLabels(t *testing.T) {
	if got := desktopCall(json.RawMessage(`{"operation":"settings_search","query":"private"}`)).Derived; got != "Search Windows Settings" {
		t.Errorf("unexpected Settings search label %q", got)
	}
	for query, want := range map[string]string{
		"Slack Files > Claude Chats": "Check Slack Files → Claude Chats",
		"Slack Files > private":      "Check app tabs",
	} {
		args, err := json.Marshal(map[string]string{"operation": "navigate", "query": query})
		if err != nil {
			t.Fatal(err)
		}
		if got := desktopCall(args).Derived; got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
}
