package ui

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/event"
)

// okEnvelope is the shape GAIA's tools document:
// `{"ok": true, "data": …}` / `{"ok": false, "error": …}`.
func okEnvelope(ok bool, body string) []byte {
	if ok {
		return []byte(`{"ok": true, "data": {` + body + `}}`)
	}
	return []byte(`{"ok": false, "error": "` + body + `"}`)
}

// `run --help` promises exit 0 on an answer and 1 on an error, and that promise
// is what makes --query usable from a script. A turn whose only tool call came
// back `{"ok": false, …}` and which then wrote an apology used to exit 0, so
// `gaia tui run … && next-step` fired over work that never happened.
func TestFailedToolMakesTheTurnExitNonZero(t *testing.T) {
	res, out, errW := captureOneShot(t,
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "list_inbox"},
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: okEnvelope(false, "CONNECTOR_ERROR: no forwarded credential"),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "There seems to be a connection issue."},
	)

	if res.ExitCode != 1 {
		t.Fatalf("exit = %d, want 1: the only tool call failed and no work was done", res.ExitCode)
	}
	if len(res.FailedTools) != 1 || res.FailedTools[0] != "list_inbox" {
		t.Errorf("FailedTools = %v, want [list_inbox]", res.FailedTools)
	}
	if !strings.Contains(errW, "exit 1") {
		t.Errorf("stderr does not explain the exit code:\n%s", errW)
	}
	// The agent's answer is still the answer; only the exit code judges it.
	if !strings.Contains(out, "connection issue") {
		t.Errorf("the answer was dropped from stdout:\n%s", out)
	}
}

// An agent that retries and succeeds has recovered; that turn is a success.
func TestARetriedToolThatSucceedsClearsTheFailure(t *testing.T) {
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: okEnvelope(false, "CONNECTOR_ERROR: token expired"),
		},
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: okEnvelope(true, `"unread": 3`),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "You have 3 unread."},
	)

	if res.ExitCode != 0 {
		t.Fatalf("exit = %d, want 0: the retry succeeded", res.ExitCode)
	}
	if len(res.FailedTools) != 0 {
		t.Errorf("FailedTools = %v, want none after a successful retry", res.FailedTools)
	}
}

// Two tools run through call_tool are still two tools.
func TestAToolRunThroughCallToolIsJudgedByItsOwnName(t *testing.T) {
	call := func(name string) event.CanonicalToolCallEvent {
		return event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool",
			Args: json.RawMessage(`{"name":"` + name + `","arguments":{}}`)}
	}
	res, _, errW := captureOneShot(t,
		call("list_inbox"),
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(false, "token expired")},
		call("take_screenshot"),
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(true, `"path": "a.png"`)},
		event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
	)
	if res.ExitCode != 1 || !slices.Equal(res.FailedTools, []string{"list_inbox"}) {
		t.Errorf("exit %d, failed %v, want 1 and [list_inbox]", res.ExitCode, res.FailedTools)
	}
	if !strings.Contains(errW, "list_inbox failed") || !strings.Contains(errW, "take_screenshot returned") ||
		strings.Contains(errW, "call_tool") {
		t.Errorf("stderr should name the tools that ran:\n%s", errW)
	}
}

func TestOneShotWrappedToolRetry(t *testing.T) {
	const named = `{"name":"list_inbox","arguments":{}}`
	for _, tc := range []struct {
		name, firstArgs string
		retryData       string
		wantExit        int
		wantFailed      []string
	}{
		{"missing name corrected", `{}`, `{"status":"success"}`, 0, nil},
		{"same tool recovered", named, `{"status":"success"}`, 0, nil},
		{"unknown retry after missing name", `{}`, `{}`, 1, []string{"call_tool"}},
		{"unknown retry after named failure", named, `{}`, 1, []string{"list_inbox"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			res, _, _ := captureOneShot(t,
				event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(tc.firstArgs)},
				event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(false, "missing required parameter")},
				event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(named)},
				event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: json.RawMessage(tc.retryData)},
				event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
			)
			if res.ExitCode != tc.wantExit || !slices.Equal(res.FailedTools, tc.wantFailed) {
				t.Errorf("exit %d, failed %v, want %d and %v", res.ExitCode, res.FailedTools, tc.wantExit, tc.wantFailed)
			}
		})
	}
}

func TestOneShotMatchesNestedWrappedResults(t *testing.T) {
	bad := event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(`{}`)}
	failed := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(false, "missing required parameter")}
	res, _, errW := captureOneShot(t,
		bad, failed,
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(`{"name":"list_inbox","arguments":{}}`)},
		bad, failed, // The open inbox call predates this new failure.
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "list_folders", Data: okEnvelope(true, "")},
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(true, "")},
		event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
	)
	if res.ExitCode != 1 || !slices.Equal(res.FailedTools, []string{"call_tool"}) || !strings.Contains(errW, "list_inbox returned") {
		t.Errorf("expected the inbox result and an unresolved wrapper error, exit %d, failed %v:\n%s", res.ExitCode, res.FailedTools, errW)
	}
}

func oneShotSkillCall(skill, tool string, wrapped bool) event.CanonicalToolCallEvent {
	args := `{"skill":"` + skill + `","tool":"` + tool + `","arguments":{}}`
	wire := "run_skill_tool"
	if wrapped {
		wire = "call_tool"
		args = `{"name":"run_skill_tool","arguments":` + args + `}`
	}
	return event.CanonicalToolCallEvent{Type: "tool_call", Tool: wire, Args: json.RawMessage(args)}
}

func TestOneShotSkillRetriesMatchBothNamesAcrossWrappers(t *testing.T) {
	sell := oneShotSkillCall("sample", "sell", false)
	wrappedSell := oneShotSkillCall("sample", "sell", true)
	textArgs := wrappedSell
	textArgs.Args = json.RawMessage(`{"name":"run_skill_tool","arguments":"{\"skill\":\"sample\",\"tool\":\"sell\",\"arguments\":{}}"}`)
	buy := oneShotSkillCall("sample", "buy", false)
	other := oneShotSkillCall("another", "sell", false)
	for _, tc := range []struct {
		name          string
		first, second event.CanonicalToolCallEvent
		wantExit      int
	}{
		{"different tool", sell, buy, 1},
		{"different skill", sell, other, 1},
		{"wrapped siblings", wrappedSell, oneShotSkillCall("sample", "buy", true), 1},
		{"arguments sent as JSON text", textArgs, buy, 1},
		{"same tool", sell, sell, 0},
		{"direct to wrapped", sell, wrappedSell, 0},
		{"wrapped to direct", wrappedSell, sell, 0},
		{"missing skill corrected", oneShotSkillCall("", "sell", false), wrappedSell, 0},
		{"missing tool corrected", oneShotSkillCall("sample", "", true), sell, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			res, _, errW := captureOneShot(t,
				tc.first, event.CanonicalToolResultEvent{Type: "tool_result", Tool: tc.first.Tool, Data: okEnvelope(false, "failed")},
				tc.second, event.CanonicalToolResultEvent{Type: "tool_result", Tool: tc.second.Tool, Data: okEnvelope(true, "")},
				event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
			)
			var failed []string
			if tc.wantExit == 1 {
				failed = []string{"sample/sell"}
				if !strings.Contains(errW, "sample/sell failed") || strings.Contains(errW, "run_skill_tool") {
					t.Errorf("stderr should name the failed skill tool:\n%s", errW)
				}
			}
			if res.ExitCode != tc.wantExit || !slices.Equal(res.FailedTools, failed) {
				t.Errorf("exit %d, failed %v, want %d and %v", res.ExitCode, res.FailedTools, tc.wantExit, failed)
			}
		})
	}
}

func TestOneShotSkillConfirmationNeedsALaterMatchingResult(t *testing.T) {
	sell := oneShotSkillCall("sample", "sell", false)
	wrappedSell := oneShotSkillCall("sample", "sell", true)
	buy := oneShotSkillCall("sample", "buy", false)
	gate := event.CanonicalNeedsConfirmationEvent{Type: "needs_confirmation", Action: "sample/sell"}
	final := event.CanonicalFinalEvent{Type: "final", Answer: "Done."}
	directOK := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "run_skill_tool", Data: okEnvelope(true, "")}
	wrappedOK := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(true, "")}
	// The outer wrapper's result must leave the open direct call alone.
	res, _, _ := captureOneShot(t, wrappedSell, gate, buy, wrappedOK,
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "run_skill_tool", Data: json.RawMessage(`{}`)}, final)
	if res.ExitCode != 0 || len(res.WithheldActions) != 0 || !slices.Equal(res.UndeterminedTools, []string{"sample/buy"}) {
		t.Errorf("confirmed skill was withheld: %+v", res)
	}
	// Neither an earlier sell nor a later buy resolves this sell. Its own result is unknown.
	res, _, _ = captureOneShot(t, sell, directOK, wrappedSell, gate, buy, directOK,
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: json.RawMessage(`{}`)}, final)
	if res.ExitCode != ExitApprovalRequired || !slices.Equal(res.WithheldActions, []string{"sample/sell"}) {
		t.Errorf("expected approval for sample/sell to remain pending: %+v", res)
	}
}

func TestOneShotInstalledSkillConfirmationMatchesTheOpenCall(t *testing.T) {
	const url = "http://127.0.0.1:8765/confirm/sell"
	gate := event.CanonicalNeedsConfirmationEvent{Type: "needs_confirmation", Action: "run_skill_tool", ConfirmURL: url}
	final := event.CanonicalFinalEvent{Type: "final", Answer: "Done."}
	for _, wrapped := range []bool{false, true} {
		sell := oneShotSkillCall("sample", "sell", wrapped)
		buy := oneShotSkillCall("sample", "buy", !wrapped)
		t.Run(sell.Tool, func(t *testing.T) {
			ok := event.CanonicalToolResultEvent{Type: "tool_result", Tool: sell.Tool, Data: okEnvelope(true, "")}
			res, _, errW := captureOneShot(t, sell, gate, ok, final)
			if res.ExitCode != 0 || len(res.WithheldActions) != 0 || strings.Contains(errW, "Nothing changed") {
				t.Errorf("the approved sale ran, got %+v\n%s", res, errW)
			}

			unknown := event.CanonicalToolResultEvent{Type: "tool_result", Tool: sell.Tool, Data: json.RawMessage(`{}`)}
			bought := event.CanonicalToolResultEvent{Type: "tool_result", Tool: buy.Tool, Data: okEnvelope(true, "")}
			res, _, errW = captureOneShot(t, sell, gate, unknown, buy, bought, final)
			if res.ExitCode != ExitApprovalRequired || !slices.Equal(res.WithheldActions, []string{"sample/sell"}) ||
				!strings.Contains(errW, "approve sample/sell at: "+url) {
				t.Errorf("the purchase cannot resolve the sale, got %+v\n%s", res, errW)
			}
		})
	}
}

// A call the model got wrong and then corrected is not a failed step.
func TestACorrectedCallToolExitsZero(t *testing.T) {
	call := func(args string) event.CanonicalToolCallEvent {
		return event.CanonicalToolCallEvent{Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(args)}
	}
	result := func(ok bool, rest string) event.CanonicalToolResultEvent {
		return event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(ok, rest)}
	}
	right := call(`{"name":"list_inbox","arguments":{}}`)
	for name, bad := range map[string][2]string{
		"no tool name":     {`{}`, "missing required parameter 'name'"},
		"misspelled name":  {`{"name":"list_inbx","arguments":{}}`, "Tool 'list_inbx' not found"},
		"broken arguments": {`{"name":`, "invalid arguments"},
	} {
		t.Run(name, func(t *testing.T) {
			final := event.CanonicalFinalEvent{Type: "final", Answer: "You have 3 unread."}
			res, _, _ := captureOneShot(t, call(bad[0]), result(false, bad[1]), right, result(true, `"unread": 3`), final)
			if res.ExitCode != 0 || len(res.FailedTools) != 0 {
				t.Errorf("corrected: exit = %d, FailedTools = %v, want 0 and none", res.ExitCode, res.FailedTools)
			}
			res, _, errOut := captureOneShot(t, call(bad[0]), result(false, bad[1]), final)
			if res.ExitCode != 1 || !strings.Contains(errOut, "call_tool failed") {
				t.Errorf("never corrected: exit = %d, stderr = %q, want 1 naming call_tool", res.ExitCode, errOut)
			}
		})
	}
}

func TestOneShotRetryAfterSkillHint(t *testing.T) {
	first := event.CanonicalToolCallEvent{
		Type: "tool_call", Tool: "call_tool", Args: json.RawMessage(`{"name":"verify_workbook","arguments":{}}`),
	}
	const hint = "Tool 'verify_workbook' not found. It belongs to the office-docs skill: " +
		"call run_skill_tool with skill=office-docs, tool=verify_workbook, arguments={file_path}."
	retry := oneShotSkillCall("office-docs", "verify_workbook", true)
	ok := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(true, "")}
	final := event.CanonicalFinalEvent{Type: "final", Answer: "Done."}
	failed := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "call_tool", Data: okEnvelope(false, hint)}

	res, _, _ := captureOneShot(t, first, failed, retry, ok, final)
	if res.ExitCode != 0 || len(res.FailedTools) != 0 {
		t.Errorf("corrected skill call: exit %d, failed %v", res.ExitCode, res.FailedTools)
	}
	res, _, _ = captureOneShot(t, first, failed, final)
	if res.ExitCode != 1 || !slices.Equal(res.FailedTools, []string{"call_tool"}) {
		t.Errorf("no retry: exit %d, failed %v", res.ExitCode, res.FailedTools)
	}

	// A failure inside a real tool must still be charged to that tool.
	failed.Data = okEnvelope(false, "Tool 'verify_workbook' not found in the selected folder.")
	res, _, _ = captureOneShot(t, first, failed, retry, ok, final)
	if res.ExitCode != 1 || !slices.Equal(res.FailedTools, []string{"verify_workbook"}) {
		t.Errorf("different error: exit %d, failed %v", res.ExitCode, res.FailedTools)
	}
}

// A DIFFERENT tool succeeding is not evidence that the failed one recovered.
func TestAnotherToolSucceedingDoesNotClearAFailure(t *testing.T) {
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: okEnvelope(false, "CONNECTOR_ERROR: no credential"),
		},
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_folders",
			Data: okEnvelope(true, `"folders": 4`),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "I listed your folders instead."},
	)

	if res.ExitCode != 1 {
		t.Fatalf("exit = %d, want 1: list_inbox never recovered", res.ExitCode)
	}
}

// An unknown result is not recovery either: it is not evidence of anything.
func TestAnUnknownResultDoesNotClearAFailure(t *testing.T) {
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: okEnvelope(false, "CONNECTOR_ERROR: no credential"),
		},
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_inbox",
			Data: []byte(`{"messages": []}`), // no ok, no status, no error
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
	)

	if res.ExitCode != 1 {
		t.Fatalf("exit = %d, want 1: an unstated outcome is not a recovery", res.ExitCode)
	}
}

// A missing `ok` means UNKNOWN, never success: it is a per-agent convention
// today, so an agent that omits it must not be reported green on its behalf —
// and must not be called a failure either. It is said out loud and left there.
//
// Canonical-only by nature: the subprocess vocabulary carries `success` as a
// field on the event itself, so a legacy tool result always states an outcome.
// That is why this case has no mock-agent equivalent.
func TestAnUnstatedOutcomeIsReportedAndDoesNotFailTheTurn(t *testing.T) {
	res, _, errW := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "search_messages",
			Data: []byte(`{"messages": [{"subject": "hi"}]}`),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "I found one message."},
	)

	if res.ExitCode != 0 {
		t.Fatalf("exit = %d, want 0: nothing reported a failure", res.ExitCode)
	}
	if len(res.UndeterminedTools) != 1 || res.UndeterminedTools[0] != "search_messages" {
		t.Errorf("UndeterminedTools = %v, want [search_messages]", res.UndeterminedTools)
	}
	if !strings.Contains(errW, "did not report whether the work succeeded") {
		t.Errorf("an unstated outcome was passed over in silence:\n%s", errW)
	}
}

// The ordinary case must stay quiet: a stated success is not "unverified".
func TestAStatedSuccessIsNotReportedAsUnverified(t *testing.T) {
	res, _, errW := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_folders", Data: okEnvelope(true, `"folders": 4`),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "You have 4 folders."},
	)

	if res.ExitCode != 0 {
		t.Fatalf("exit = %d, want 0", res.ExitCode)
	}
	if strings.Contains(errW, "unverified") {
		t.Errorf("a stated success was reported as unverified:\n%s", errW)
	}
}

// A turn with no tools at all is unaffected — most conversation turns.
func TestATurnWithNoToolsStillExitsZero(t *testing.T) {
	res, _, errW := captureOneShot(t,
		event.CanonicalFinalEvent{Type: "final", Answer: "Hello!"},
	)
	if res.ExitCode != 0 {
		t.Fatalf("exit = %d, want 0", res.ExitCode)
	}
	if strings.Contains(errW, "unverified") || strings.Contains(errW, "exit 1") {
		t.Errorf("a plain conversational turn was judged:\n%s", errW)
	}
}

// A sidecar's real shape: event says success:true, the tool's own
// envelope inside `summary` says ok:false. The envelope wins.
func TestTheSidecarsEncodedEnvelopeDecidesTheExitCode(t *testing.T) {
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "triage_inbox",
			Data: []byte(`{"summary":"{\"ok\": false, \"error\": \"CONNECTOR_ERROR: no credential\"}","success":true,"latency_ms":17.7}`),
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "There was a connection issue."},
	)

	if res.ExitCode != 1 {
		t.Fatalf("exit = %d, want 1: success:true on the event does not outrank ok:false in the envelope", res.ExitCode)
	}
}

func TestTruncatedPartialSuccessExitsZero(t *testing.T) {
	data, err := json.Marshal(map[string]any{
		"summary": `{"succeeded":["a","b"],"failed":[{"error":"already archived"`,
		"success": true,
	})
	if err != nil {
		t.Fatal(err)
	}
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "archive_message_batch",
			Data: data,
		},
		event.CanonicalFinalEvent{Type: "final", Answer: "Two messages archived."},
	)
	if res.ExitCode != 0 {
		t.Fatalf("exit = %d, want 0: visible successes prove the partial batch did work", res.ExitCode)
	}
	if len(res.FailedTools) != 0 {
		t.Fatalf("FailedTools = %v, want none", res.FailedTools)
	}
}

// A terminal error still exits 1 regardless of tools — unchanged behaviour.
func TestATerminalErrorStillExitsOne(t *testing.T) {
	res, _, _ := captureOneShot(t,
		event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "list_folders", Data: okEnvelope(true, `"folders": 4`),
		},
		event.CanonicalErrorEvent{Type: "error", Detail: "the model server went away"},
	)
	if res.ExitCode != 1 {
		t.Fatalf("exit = %d, want 1", res.ExitCode)
	}
}
