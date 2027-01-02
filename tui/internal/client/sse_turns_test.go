// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"testing"
)

// toolTurn is a turn as the agent records it, with a field this client has no
// name for.
const toolTurn = `[{"role":"user","content":"triage my inbox"},` +
	`{"role":"assistant","content":null,"tool_calls":[{"id":"c1","function":{"name":"list_inbox","arguments":"{}"}}]},` +
	`{"role":"tool","tool_call_id":"c1","name":"list_inbox","content":[{"type":"text","text":"3 unread"}],"x_new":1.50},` +
	`{"role":"assistant","content":"done"}]`

// turnsRelay is the flagship at a contract that takes `turns`.
func turnsRelay(t *testing.T) *fakeRelay {
	t.Helper()
	f := newFakeRelay(t)
	f.contractVersion = "2.28"
	f.strictBody = true
	return f
}

// ask runs one turn that ends in final and returns the request body it sent.
func ask(t *testing.T, f *fakeRelay, c *SSEClient, query, final string) string {
	t.Helper()
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, final)
		flush()
	}
	ch, err := c.Send(context.Background(), query)
	if err != nil {
		t.Fatalf("Send(%q): %v", query, err)
	}
	if !hasFinal(collect(t, ch)) {
		t.Fatalf("the turn %q did not complete", query)
	}
	return f.lastRawBody()
}

func finalWith(record string) string {
	return `{"type":"final","answer":"done","model_messages":` + record + `}`
}

// wantTurns checks that a request carries exactly these turns and no `context`.
func wantTurns(t *testing.T, body string, turns ...string) {
	t.Helper()
	want := `"turns":[` + strings.Join(turns, ",") + `]`
	if !strings.Contains(body, want) || !strings.Contains(body, `"context":[]`) {
		t.Errorf("request = %s\nwant %s and an empty context", body, want)
	}
}

func TestTheFlagshipIsSentTheEarlierTurnsAsItRecordedThem(t *testing.T) {
	f := turnsRelay(t)
	f.contractVersion = "2.25"
	c := f.clientFor(t, "gaia")

	wantTurns(t, ask(t, f, c, "triage my inbox", finalWith(toolTurn)))
	second := `[{"role":"user","content":"and now?"},{"role":"assistant","content":"done"}]`
	wantTurns(t, ask(t, f, c, "and now?", finalWith(second)), toolTurn)
	wantTurns(t, ask(t, f, c, "thanks", finalWith(toolTurn)), toolTurn, second)
}

// Any other peer refuses or misreads `turns`, so it keeps getting `context`.
func TestOnlyTheFlagshipAt225IsSentTurns(t *testing.T) {
	const history = `"context":[{"role":"user","content":"triage my inbox"},{"role":"assistant","content":"done"}]`
	for _, tc := range []struct {
		name, agent, version string
		status               int
	}{
		{"another agent", "notes", "2.36", 0},
		{"an older flagship", "gaia", "2.24", 0},
		{"a failed probe", "gaia", "2.36", http.StatusServiceUnavailable},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFakeRelay(t)
			f.contractVersion, f.versionStatus = tc.version, tc.status
			c := f.clientFor(t, tc.agent)
			first := ask(t, f, c, "triage my inbox", `{"type":"final","answer":"done"}`)
			second := ask(t, f, c, "and now?", `{"type":"final","answer":"done"}`)
			if strings.Contains(first+second, `"turns"`) || !strings.Contains(second, history) {
				t.Errorf("requests = %s\n%s", first, second)
			}
			if tc.status != 0 {
				want := fmt.Sprintf(`{"query":"and now?","run_id":%q,%s}`, f.lastQuery().RunID, history)
				if second != want {
					t.Errorf("request = %s\nwant %s", second, want)
				}
			}
		})
	}
}

// `turns` is the whole chat. The agent is told so when it takes the field, and
// it needs the chat's id beside it.
func TestTheAgentIsToldItGetsTheWholeChat(t *testing.T) {
	for _, tc := range []struct {
		name, version, body string
		want                bool
	}{
		{"by version", "2.34", "", true},
		{"by capability", "", `{"apiVersion":"2.27","capabilities":{"turns_complete":true}}`, true},
		{"neither", "2.33", "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := turnsRelay(t)
			f.contractVersion, f.versionBody = tc.version, tc.body
			c := f.clientFor(t, "gaia")
			for _, query := range []string{"triage my inbox", "and now?"} {
				body := ask(t, f, c, query, finalWith(toolTurn))
				if got := strings.Contains(body, `"turns_complete":true`); got != tc.want {
					t.Errorf("turns_complete sent = %t, want %t: %s", got, tc.want, body)
				}
				if tc.want && !strings.Contains(body, `"session_id":"`) {
					t.Errorf("turns_complete without a session id: %s", body)
				}
			}
		})
	}
}

func TestAChatTooLargeToSendPointsToClear(t *testing.T) {
	f := turnsRelay(t)
	f.queryStatus = http.StatusRequestEntityTooLarge
	_, err := f.clientFor(t, "gaia").Send(context.Background(), "and now?")
	if err == nil || !strings.Contains(err.Error(), "/clear") {
		t.Errorf("err = %v, want it to name /clear", err)
	}
}

// A turn without a usable record is not dropped: it goes as the text `context`
// would have carried, the card the user saw included.
func TestATurnWithoutARecordIsSentAsItsText(t *testing.T) {
	for name, final := range map[string]string{
		"missing":    `{"type":"final","answer":"done"}`,
		"null":       finalWith(`null`),
		"empty":      finalWith(`[]`),
		"not a list": finalWith(`{"role":"user"}`),
	} {
		t.Run(name, func(t *testing.T) {
			f := turnsRelay(t)
			c, ch, stop := heldRun(t, f, context.Background(),
				`{"type":"tool_result","tool":"make_image","render":"media","data":{}}`+"\n\ndata: "+final)
			if err := c.SendFollowUp(context.Background(), "only the unread ones"); err != nil {
				t.Fatalf("SendFollowUp: %v", err)
			}
			stop()
			collect(t, ch)

			text, err := json.Marshal(c.transcriptSnapshot())
			if err != nil {
				t.Fatal(err)
			}
			for _, want := range []string{"triage my inbox", "only the unread ones", "media card displayed"} {
				if !strings.Contains(string(text), want) {
					t.Errorf("the turn's text lacks %q: %s", want, text)
				}
			}
			wantTurns(t, ask(t, f, c, "and now?", finalWith(toolTurn)), string(text))
		})
	}
}

// followUpTurn is a turn whose record holds these follow-ups the way the agent
// writes them.
func followUpTurn(t *testing.T, followUps ...string) string {
	t.Helper()
	messages := []Turn{{Role: "user", Content: "triage my inbox"}}
	for _, f := range followUps {
		messages = append(messages, Turn{Role: "user", Content: followUpPreamble + f})
	}
	raw, err := json.Marshal(append(messages, Turn{Role: "assistant", Content: "done"}))
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

// A delivered follow-up reaches the next request once: in the agent's record if
// it is there, else on its own after it.
func TestADeliveredFollowUpIsSentOnceBesideARecord(t *testing.T) {
	const alone = `[{"role":"user","content":"yes"}]`
	for _, tc := range []struct {
		name            string
		sent            []string
		record          string
		want            []string
		afterTheTurnEnd bool
	}{
		{name: "recorded", sent: []string{"yes"}, record: followUpTurn(t, "yes")},
		{name: "recorded with the agent's own note under it", sent: []string{"yes"},
			record: followUpTurn(t, "yes\n\nThe user approved the call.")},
		{name: "taken too late to be recorded", sent: []string{"yes"}, record: toolTurn, want: []string{alone}},
		{name: "only longer words recorded", sent: []string{"yes"}, record: followUpTurn(t, "yes please"),
			want: []string{alone}},
		{name: "sent twice, recorded once", sent: []string{"yes", "yes"}, record: followUpTurn(t, "yes"),
			want: []string{alone}},
		{name: "confirmed after the turn, recorded", sent: []string{"yes"}, record: followUpTurn(t, "yes"),
			afterTheTurnEnd: true},
		{name: "confirmed after the turn, not recorded", sent: []string{"yes"}, record: toolTurn,
			want: []string{alone}, afterTheTurnEnd: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := turnsRelay(t)
			c, ch, stop := heldRun(t, f, context.Background(), finalWith(tc.record))
			if tc.afterTheTurnEnd {
				f.onFollowUp = func() {
					stop()
					for range ch {
					}
				}
			}
			for _, text := range tc.sent {
				if err := c.SendFollowUp(context.Background(), text); err != nil {
					t.Fatalf("SendFollowUp: %v", err)
				}
			}
			stop()
			collect(t, ch)
			wantTurns(t, ask(t, f, c, "and now?", finalWith(toolTurn)), append([]string{tc.record}, tc.want...)...)
		})
	}
}

func TestAnUnansweredTurnIsSentOnlyWithItsFollowUps(t *testing.T) {
	const failed = `{"type":"error","detail":"model server went away","status":503}`
	for _, tc := range []struct {
		name, end, note string
		followUp        bool
	}{
		{"cancelled", "", unansweredCancelled, true},
		{"failed", failed, unansweredErrored, true},
		{"cancelled without a follow-up", "", "", false},
		{"failed without a follow-up", failed, "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := turnsRelay(t)
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			c, ch, stop := heldRun(t, f, ctx, tc.end)
			var want []string
			if tc.followUp {
				if err := c.SendFollowUp(context.Background(), "only the unread ones"); err != nil {
					t.Fatalf("SendFollowUp: %v", err)
				}
				want = []string{`[{"role":"user","content":"triage my inbox"},` +
					`{"role":"user","content":"only the unread ones"},` +
					`{"role":"assistant","content":"` + tc.note + `"}]`}
			}
			if tc.end == "" {
				cancel()
			} else {
				stop()
			}
			collect(t, ch)
			stop()
			wantTurns(t, ask(t, f, c, "and now?", finalWith(toolTurn)), want...)
		})
	}
}

// A turn can be stopped after its `final` was read but before the UI took it.
// Its record is not sent, so a follow-up confirmed after that has to be.
func TestAStoppedTurnsRecordDoesNotHoldALateFollowUp(t *testing.T) {
	c := turnsRelay(t).clientFor(t, "gaia")
	handle := &runHandle{}
	handle.keepRecord(json.RawMessage(followUpTurn(t, "yes")))
	c.fileUnansweredFollowUps(handle, "triage my inbox", unansweredCancelled)
	if handle.takeRecorded("yes") {
		t.Error("the follow-up counts as recorded, but the record is never sent")
	}
}

// A turn stopped before it said anything ends in an empty `final`. gaiacpp
// skipped the empty answer in `context`; in `turns` it would reach the model.
func TestAnEmptyAnswerIsNotSentAsAMessage(t *testing.T) {
	f := turnsRelay(t)
	c := f.clientFor(t, "gaia")
	ask(t, f, c, "hello", `{"type":"final","answer":""}`)
	wantTurns(t, ask(t, f, c, "and now?", finalWith(toolTurn)), `[{"role":"user","content":"hello"}]`)
}

func TestClearDropsTheRecordedTurns(t *testing.T) {
	f := turnsRelay(t)
	c := f.clientFor(t, "gaia")
	ask(t, f, c, "triage my inbox", finalWith(toolTurn))
	c.ResetTranscript()
	wantTurns(t, ask(t, f, c, "hi", finalWith(toolTurn)))
}

// The record holds every tool result in full, past the 4 MiB a line once could be.
func TestALargeRecordArrivesAndIsSentBack(t *testing.T) {
	f := turnsRelay(t)
	c := f.clientFor(t, "gaia")
	record := followUpTurn(t, strings.Repeat("x", 20<<20))
	ask(t, f, c, "read the big file", finalWith(record))
	if body := ask(t, f, c, "and now?", finalWith(toolTurn)); !strings.Contains(body, `"turns":[`+record+`]`) {
		t.Errorf("the record did not come back whole: a %d-byte request for a %d-byte record", len(body), len(record))
	}
}
