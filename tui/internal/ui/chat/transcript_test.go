// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/components"
)

// A turn is read one small piece at a time (#4445). One bugfix turn used to
// paint a wall: model messages run together ("first.Reproduced: …"), narration
// rows, three transcript lines per confirmation, and 100-column temp paths.
// Every test here asserts on the FRAME — what the terminal paints — because
// the model can hold the right data while the screen shows the wrong thing.

func ctrlO(t *testing.T, m ChatModel) ChatModel {
	t.Helper()
	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyCtrlO})
	return updated.(ChatModel)
}

func frameOf(m ChatModel) string {
	m.updateViewport()
	return ansi.Strip(visibleFrame(m))
}

// withPaths points path shortening at base and home for one test.
func withPaths(t *testing.T, base, home string) {
	t.Helper()
	oldBase, oldHome := pathBase, homeDir
	pathBase, homeDir = base, home
	t.Cleanup(func() { pathBase, homeDir = oldBase, oldHome })
}

func tok(s string) event.CanonicalTokenEvent {
	return event.CanonicalTokenEvent{Type: "token", Delta: s}
}

func toolCall(tool, args string) event.CanonicalToolCallEvent {
	return event.CanonicalToolCallEvent{Type: "tool_call", Tool: tool, Args: json.RawMessage(args)}
}

func toolDone(tool, preview string) event.CanonicalToolResultEvent {
	return event.CanonicalToolResultEvent{Type: "tool_result", Tool: tool, Preview: preview}
}

// The headline defect: every model message in a turn streamed into ONE buffer,
// so the screen read "Let me reproduce the bug first.Reproduced: …Now the
// fix.Fixed and verified". Text before a tool call is that step's preamble;
// only what comes after the last one is the answer.
func TestSuccessiveModelMessagesAreNeverConcatenated(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m = feed(t, m,
		tok("Let me reproduce the bug first."),
		toolCall("run_python", `{"code":"parse('z')"}`),
		toolDone("run_python", "ValueError: unconverted data remains: z"),
		tok("Reproduced: `z` raises. Now the fix."),
		toolCall("edit_file", `{"file_path":"toybox/dates.py"}`),
		toolDone("edit_file", "1 edit"),
		tok("Fixed and verified — all 4 tests pass."),
	)
	m = repaint(t, m)

	frame := frameOf(m)
	for _, glued := range []string{"first.Reproduced", "fix.Fixed"} {
		if strings.Contains(frame, glued) {
			t.Errorf("two model messages ran together (%q):\n%s", glued, frame)
		}
	}
	if !strings.Contains(frame, "Fixed and verified") {
		t.Errorf("the answer being written is not on screen:\n%s", frame)
	}
	// What the model said before a call is its narration: shown as plain
	// prose on a bullet of its own, never glued to the answer.
	if !strings.Contains(frame, "● Let me reproduce the bug first.") {
		t.Errorf("a step's preamble must be its own narration bullet:\n%s", frame)
	}

	// No `answer` on the final: the streamed text is the answer — and only the
	// text after the last step.
	m = feed(t, m, event.CanonicalFinalEvent{Type: "final"})
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleAssistant || last.Content != "Fixed and verified — all 4 tests pass." {
		t.Errorf("the answer carried the preamble with it: %+v", last)
	}

	// The preamble stays in the record once the turn is over.
	if frame := frameOf(m); !strings.Contains(frame, "Let me reproduce the bug first.") {
		t.Errorf("the narration left the record when the turn ended:\n%s", frame)
	}
}

// Statuses where the model thinks aloud ("Hmm, should I fix it too?", "Let me
// do it.") are not what the agent is doing. Folded, none of it is on screen —
// not even as the status line, which names the state instead — and Ctrl+O
// brings every word back.
func TestMusingIsFoldedUntilAskedFor(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m = feed(t, m, event.CanonicalStatusEvent{Type: "status", Message: "Hmm, should I fix it too?"})
	frame := frameOf(m)
	if strings.Contains(frame, "should I fix it") {
		t.Errorf("the model's musing reached the status line:\n%s", frame)
	}
	if !strings.Contains(frame, "Waiting for the model") {
		t.Errorf("the status line must still say what state the turn is in:\n%s", frame)
	}

	m = feed(t, m,
		toolCall("list_directory", `{"directory":"toybox"}`),
		toolDone("list_directory", "2 files"),
		event.CanonicalStatusEvent{Type: "status", Message: "Let me do it."},
		toolCall("read_file", `{"file_path":"toybox/dates.py"}`),
	)
	frame = frameOf(m)
	for _, said := range []string{"should I fix it", "Let me do it."} {
		if strings.Contains(frame, said) {
			t.Errorf("musing %q is on screen:\n%s", said, frame)
		}
	}
	for _, step := range []string{"Look through toybox", "Read dates.py"} {
		if !strings.Contains(frame, step) {
			t.Errorf("step %q is missing:\n%s", step, frame)
		}
	}
	if frame := frameOf(ctrlO(t, m)); !strings.Contains(frame, "Let me do it.") {
		t.Errorf("Ctrl+O must bring the musing back:\n%s", frame)
	}
}

func phase(name string, words int) event.CanonicalStatusEvent {
	return event.CanonicalStatusEvent{Type: "status", Message: "agent words for " + name, Phase: name, Words: words}
}

// A one-word thought is "1 word", not "1 words".
func TestTheLiveLineCountsOneReasoningWordInTheSingular(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m = feed(t, m, phase("reasoning", 1))
	frame := frameOf(m)
	if !strings.Contains(frame, "Reasoning · 1 word") || strings.Contains(frame, "1 words") {
		t.Fatalf("the live line should say %q:\n%s", "Reasoning · 1 word", frame)
	}
}

// "Getting started" sat on the live line through the whole silent opening of a
// thinking model's turn. The line now names each phase the agent reports, as it
// reports it, and no phase report becomes narration.
func TestTheLiveLineNamesTheModelsPhase(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m.modelDisplay = "Qwen3.6 35B"
	steps := []struct {
		evt  interface{}
		want string
	}{
		{phase("reading", 0), "Reading your request"},
		{phase("loading_model", 0), "Loading Qwen3.6 35B into memory"},
		{phase("reading", 0), "Reading your request"},
		{phase("loading_tools", 0), "Loading more tools"},
		{phase("reasoning", 0), "Reasoning"},
		// Reasoning text is narration: folded, and it must not end the phase.
		{event.CanonicalStatusEvent{Type: "status", Message: "The user wants revenue by region."}, "Reasoning"},
		{phase("reasoning", 1234), "Reasoning · 1,234 words"},
		{phase("tool_call", 3200), "agent words for tool_call"},
	}
	for _, step := range steps {
		m = feed(t, m, step.evt)
		frame := frameOf(m)
		if !strings.Contains(frame, step.want) {
			t.Fatalf("after %+v the live line should say %q:\n%s", step.evt, step.want, frame)
		}
		if strings.Contains(frame, "revenue by region") {
			t.Fatalf("reasoning reached the screen unasked:\n%s", frame)
		}
	}

	m = feed(t, m,
		toolCall("analyze_data_file", `{"file_path":"sales.csv"}`),
		toolDone("analyze_data_file", "4 groups by region · 120 rows"),
	)
	if frame := frameOf(m); strings.Contains(frame, "Reasoning") || strings.Contains(frame, "agent words") {
		t.Errorf("a finished tool must clear the previous call's phase:\n%s", frame)
	}
	m = feed(t, m, phase("reading", 0))
	if frame := frameOf(m); !strings.Contains(frame, "Reading the tool results") {
		t.Errorf("after a tool, the model is reading its result:\n%s", frame)
	}
	m = feed(t, m, tok("Revenue was highest in the West."))
	if frame := frameOf(m); !strings.Contains(frame, "Writing your answer") {
		t.Errorf("answer text outranks any phase:\n%s", frame)
	}
	if frame := frameOf(ctrlO(t, m)); strings.Contains(frame, "agent words for") {
		t.Errorf("a phase report is not narration and must not reach Ctrl+O:\n%s", frame)
	}
}

// A dictation records for minutes. Its step row said "Running dictate document"
// the whole time, so a long recording looked the same as a stuck one.
func TestARunningToolsOwnProgressIsOnTheLiveLine(t *testing.T) {
	m := sizedChat(t, 120, 40)
	progress := func(message string) event.CanonicalStatusEvent {
		return event.CanonicalStatusEvent{Type: "status", Phase: "dictation", Message: message}
	}
	m = feed(t, m, toolCall("dictate_document", `{"file_path":"report.pdf"}`))
	before := frameOf(m)
	if strings.Contains(before, "Recording") {
		t.Fatalf("no progress has been reported yet:\n%s", before)
	}
	for _, said := range []string{
		"Writing the listening script: part 2 of 7",
		"Recording about 40 min of audio: part 12 of 60",
	} {
		m = feed(t, m, progress(said))
		if frame := frameOf(m); !strings.Contains(frame, said) {
			t.Fatalf("the live line should say %q:\n%s", said, frame)
		}
	}
	// The model's own phases are not a tool's progress.
	m = feed(t, m, phase("reading", 0))
	if frame := frameOf(m); strings.Contains(frame, "Recording about") {
		t.Errorf("a model phase must replace the tool's last progress:\n%s", frame)
	}
	m = feed(t, m, progress("Recording about 40 min of audio: part 13 of 60"),
		toolDone("dictate_document", "saved"))
	if frame := frameOf(m); strings.Contains(frame, "part 13 of 60") {
		t.Errorf("progress must not outlive the tool:\n%s", frame)
	}
	if frame := frameOf(ctrlO(t, m)); strings.Contains(frame, "part 13 of 60") {
		t.Errorf("progress is not narration and must not reach Ctrl+O:\n%s", frame)
	}
}

// A confirmation used to reach the screen four times: "[!] confirmation needed",
// "[!] … resolved: approved — running it", "[!] approved decision … delivered",
// plus the modal. Now: the modal asks, and the step it gated is the record.
func TestAConfirmationIsShownOnceThenQuiet(t *testing.T) {
	m, _ := liveModel(t)
	m.width, m.height = 120, 40
	m.resize()
	m.streaming = true
	m = feed(t, m, shellCall("pwd"), gatedShellCall())

	frame := frameOf(m)
	if !strings.Contains(frame, "esc deny") {
		t.Fatalf("the modal is the prompt and must be on screen:\n%s", frame)
	}
	if !strings.Contains(frame, "pwd · "+approvalWaiting) {
		t.Errorf("the gated step must say it is waiting on the user:\n%s", frame)
	}

	updated, cmd := answerKey(t, m, "y")
	m = updated.(ChatModel)
	decided := cmd().(components.ConfirmationDecidedMsg)
	updated, deliver := m.Update(decided)
	m = updated.(ChatModel)
	updated, _ = m.Update(deliver())
	m = updated.(ChatModel)
	m = feed(t, m,
		toolDone("run_shell_command", "/home/u/proj"),
		event.CanonicalFinalEvent{Type: "final", Answer: "You are in /home/u/proj."},
	)

	frame = frameOf(m)
	for _, noise := range []string{"[!]", "confirmation needed", "resolved:", "delivered", "running it"} {
		if strings.Contains(frame, noise) {
			t.Errorf("the confirmation lifecycle leaked %q into the transcript:\n%s", noise, frame)
		}
	}
	// A plain yes is the expected answer and costs no words; the step is
	// still there, once. A no or a timeout does say so (see
	// TestDifferentAnswersNeverFoldTogether).
	if n := strings.Count(frame, "approved"); n != 0 {
		t.Errorf("a plain approval was spelled out %d times:\n%s", n, frame)
	}
	if n := strings.Count(frame, "Run pwd"); n != 1 {
		t.Errorf("the gated step must be on record exactly once, found %d:\n%s", n, frame)
	}
}

// The issue's own frame: a browse step printed a 100-column temp path and a
// "success: … · 0ms" outcome. Folded, it is one row relative to the project,
// and the outcome says only what was found.
func TestAStepIsOneShortRowRelativeToTheProject(t *testing.T) {
	base := filepath.Join(t.TempDir(), "scratchpad", "newuser", "proj")
	withPaths(t, base, filepath.Dir(base))
	pycache := filepath.Join(base, "toybox", "__pycache__")

	m := sizedChat(t, 120, 40)
	m = feed(t, m,
		event.CanonicalToolCallEvent{
			Type: "tool_call", Tool: "browse_directory",
			Args:      json.RawMessage(`{"path":` + quote(pycache) + `}`),
			Narration: "Running browse directory: " + pycache,
		},
		toolDone("browse_directory", "success: Listing 1 items in __pycache__ (0 folders, 1 files) · 0ms"),
	)
	frame := frameOf(m)
	if strings.Contains(frame, base) {
		t.Errorf("an absolute path inside the project reached the screen:\n%s", frame)
	}
	if want := "Look through __pycache__"; !strings.Contains(frame, want) {
		t.Errorf("want %q on screen:\n%s", want, frame)
	}
	if !strings.Contains(frame, "└ Listing 1 items in __pycache__ (0 folders, 1 files)") {
		t.Errorf("the outcome must say what was found:\n%s", frame)
	}
	for _, noise := range []string{"success", "0ms"} {
		if strings.Contains(frame, noise) {
			t.Errorf("the folded outcome still carries %q:\n%s", noise, frame)
		}
	}
}

// The live drive: the sidecar clips its narration before anything can shorten
// the path, leaving "Reading file: C:\Users\…\workt…" — the one useless part.
// The full value is still in the call's args, so the line names the file.
func TestASidecarClippedPathIsRestoredThenShortened(t *testing.T) {
	base := filepath.Join(t.TempDir(), "scratchpad", "proj")
	withPaths(t, base, "")
	full := filepath.Join(base, "toybox", "dates.py")
	clipped := "Reading file: " + full[:30] + "…"

	m := feed(t, sizedChat(t, 120, 40), event.CanonicalToolCallEvent{
		Type: "tool_call", Tool: "read_file",
		Args: json.RawMessage(`{"file_path":` + quote(full) + `}`), Narration: clipped,
	})
	frame := frameOf(m)
	if !strings.Contains(frame, "Read dates.py") {
		t.Errorf("want the file named on screen:\n%s", frame)
	}
	if strings.Contains(frame, full[:30]) {
		t.Errorf("the clipped head of the path reached the screen:\n%s", frame)
	}
}

// Folded, a command costs one row however long it is; Ctrl+O wraps it.
func TestAFoldedStepIsOneRow(t *testing.T) {
	m := feed(t, chatAt(t, term{"standard", 80, 24}), shellCall(longShell),
		event.CanonicalToolResultEvent{Type: "tool_result", Tool: "run_shell_command", Data: json.RawMessage(`{"success":true}`)})
	rowsWith := func(m ChatModel) int {
		n := 0
		for _, r := range rowsOf(m.renderLiveRegion()) {
			if strings.Contains(r, "--json") || strings.Contains(r, "--jq") || strings.Contains(r, "length") {
				n++
			}
		}
		return n
	}
	if n := rowsWith(m); n != 1 {
		t.Errorf("a folded command took %d rows:\n%s", n, ansi.Strip(m.renderLiveRegion()))
	}
	if !strings.Contains(ansi.Strip(m.renderLiveRegion()), "…") {
		t.Errorf("a cut must be marked:\n%s", ansi.Strip(m.renderLiveRegion()))
	}
	if n := rowsWith(ctrlO(t, m)); n < 2 {
		t.Errorf("Ctrl+O must show the whole command, got %d rows", n)
	}
}

// A failure is the one outcome a user has to act on, and its remedy is its
// tail — so folding never cuts it.
func TestAFoldedFailureKeepsItsRemedy(t *testing.T) {
	m := feed(t, chatAt(t, term{"standard", 80, 24}),
		toolCall("write_file", `{}`),
		toolDone("write_file", "failed - permission denied; run gaia from a shell with write access to that folder"),
	)
	got := flat(rowsOf(m.renderLiveRegion()))
	if !strings.Contains(got, "run gaia from a shell with write access to that folder") {
		t.Errorf("the folded log cut a failure's remedy: %s", got)
	}
}

// Narration between two calls of the same tool is hidden, so it must not keep
// them apart either: the live drive printed "Editing file" twice in a row.
func TestRepeatsFoldAcrossHiddenNarration(t *testing.T) {
	m := feed(t, sizedChat(t, 120, 40),
		toolCall("edit_file", `{"file_path":"toybox/dates.py"}`),
		toolDone("edit_file", "1 edit"),
		event.CanonicalStatusEvent{Type: "status", Message: "Now the test."},
		toolCall("edit_file", `{"file_path":"tests/test_dates.py"}`),
		toolDone("edit_file", "1 edit"),
		event.CanonicalFinalEvent{Type: "final", Answer: "Done."},
	)
	frame := frameOf(m)
	if n := strings.Count(frame, "● Edited"); n != 1 || !strings.Contains(frame, "Edited dates.py, test_dates.py") {
		t.Errorf("two consecutive edits must fold to one row naming both files, got %d rows:\n%s", n, frame)
	}
}

// The count is what turns thirteen identical rows into one.
func TestAFoldedRowKeepsItsCounter(t *testing.T) {
	m := chatAt(t, term{"standard", 80, 24})
	for i := 0; i < 13; i++ {
		m = feed(t, m, shellCall(longShell),
			event.CanonicalToolResultEvent{Type: "tool_result", Tool: "run_shell_command", Data: json.RawMessage(`{"success":true}`)})
	}
	if got := flat(rowsOf(m.renderLiveRegion())); !strings.Contains(got, "Ran 13 commands") {
		t.Errorf("the repeat count was cut off the folded row: %s", got)
	}
}

// The steps outlive the turn as one compact record directly above the answer,
// with a blank row between them so the answer does not read as one more step.
func TestTheWorkOutlivesTheTurnAboveTheAnswer(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m.messages = append(m.messages, Message{Role: RoleUser, Content: "fix the z bug"})
	m = feed(t, m,
		toolCall("read_file", `{"file_path":"toybox/dates.py"}`),
		toolDone("read_file", "success · 328ms"),
		toolCall("run_shell_command", `{"command":"python -m pytest -q"}`),
		toolDone("run_shell_command", "4 passed"),
		event.CanonicalFinalEvent{Type: "final", Answer: "Fixed — all 4 tests pass."},
	)

	rows := strings.Split(frameOf(m), "\n")
	step, answer := -1, -1
	for i, r := range rows {
		if strings.Contains(r, "Read dates.py") && step < 0 {
			step = i
		}
		if strings.Contains(r, "Fixed — all 4 tests pass.") {
			answer = i
		}
	}
	if step < 0 || answer < 0 || step > answer {
		t.Fatalf("the work record must sit above the answer (step row %d, answer row %d):\n%s",
			step, answer, strings.Join(rows, "\n"))
	}
	if strings.TrimSpace(rows[answer-1]) != "" {
		t.Errorf("no blank row separates the answer from the steps:\n%s", strings.Join(rows, "\n"))
	}
	frame := strings.Join(rows, "\n")
	if !strings.Contains(frame, "└ 4 passed") {
		t.Errorf("a step's result is missing from the record:\n%s", frame)
	}
	if strings.Contains(frame, "success") || strings.Contains(frame, "328ms") {
		t.Errorf("a bare success outcome earned a row:\n%s", frame)
	}
	if !strings.Contains(frame, "Ctrl+O details") {
		t.Errorf("once idle, the status bar must say how to open the detail:\n%s", frame)
	}
}

func TestShortenPaths(t *testing.T) {
	type tc struct{ in, want string }
	run := func(t *testing.T, base, home string, cases []tc) {
		withPaths(t, base, home)
		for _, c := range cases {
			if got := shortenPaths(c.in); got != c.want {
				t.Errorf("shortenPaths(%q) = %q, want %q", c.in, got, c.want)
			}
		}
	}
	t.Run("posix", func(t *testing.T) {
		run(t, "/home/u/proj", "/home/u", []tc{
			{"Reading /home/u/proj/toybox/dates.py", "Reading toybox/dates.py"},
			{"ls /home/u/notes/a.txt", "ls ~/notes/a.txt"},
			{"cd /home/u/proj", "cd ."},
			{"see /home/u/proj/a.py.", "see a.py."},
			{"fetch https://example.com/a/b", "fetch https://example.com/a/b"},
			{"/model fireworks.x", "/model fireworks.x"},
			{"cat /opt/vendor/really/quite/deeply/nested/tree/of/folders/file.txt",
				"cat …/quite/deeply/nested/tree/of/folders/file.txt"},
		})
	})
	t.Run("windows", func(t *testing.T) {
		run(t, `C:\Users\K\proj`, `C:\Users\K`, []tc{
			// Tool errors echo the path lower-cased; it is still the project.
			{`failed: c:\users\k\proj\toybox\x.pyc: denied`, `failed: toybox\x.pyc: denied`},
			{`Reading C:\Users\K\AppData\Local\Temp\x.py`, `Reading ~\AppData\Local\Temp\x.py`},
			{`Reading C:/Users/K/proj/a.py`, `Reading a.py`},
			{`C:\USERS\K\PROJ\b.py`, `b.py`},
		})
	})
}

func quote(s string) string {
	b, _ := json.Marshal(s)
	return string(b)
}

// Review finding: two calls to one tool, approved then declined, must not fold
// into one row — the "no" has to stay visible on its own step.
func TestDifferentAnswersNeverFoldTogether(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m.activity = replySteps("approved", "declined by you")
	m.activity = append(m.activity, ActivityItem{Kind: "tool", Tool: "noop", Content: "Waiting"})
	frame := frameOf(m)
	if !strings.Contains(frame, "· declined by you") {
		t.Errorf("the decline is not on its step:\n%s", frame)
	}
	if n := strings.Count(frame, "Send a reply"); n != 2 || strings.Contains(frame, "x2") {
		t.Errorf("steps with different answers were folded (%d rows):\n%s", n, frame)
	}
}

// replySteps is one closed send_reply step per answer, as the live log holds them.
func replySteps(approvals ...string) []ActivityItem {
	var out []ActivityItem
	for _, a := range approvals {
		ok := a == "approved"
		out = append(out, ActivityItem{
			Kind: "tool", Tool: "send_reply", Content: "Sending a reply",
			Done: true, Success: &ok, Approval: a,
		})
	}
	return out
}

// Review finding: a declined step the sidecar never closes must not sit in the
// live slot with a ticking clock, as if it were running.
func TestADeniedStepIsNeverTheLiveLine(t *testing.T) {
	m := sizedChat(t, 120, 40)
	m.activity = []ActivityItem{{Kind: "tool", Tool: "send_reply", Content: "Sending a reply", Approval: "declined by you"}}
	region := ansi.Strip(m.renderLiveRegion())
	if !strings.Contains(region, "● Send a reply · declined by you") {
		t.Errorf("a declined step must render as a finished row:\n%s", region)
	}
}

func TestDesktopApprovalFitsNextToAction(t *testing.T) {
	text, ok := confirmationOutcomeText(components.ConfirmationDecidedMsg{
		Approved: true, Always: true, AlwaysScope: "desktop app control in this chat",
	})
	if !ok || text != "desktop access allowed for this chat" {
		t.Fatalf("unexpected desktop grant: %q", text)
	}
}

// Review finding: agent-supplied scope text reaches the row through clean().
func TestTheAlwaysScopeIsSanitized(t *testing.T) {
	text, _ := confirmationOutcomeText(components.ConfirmationDecidedMsg{
		Approved: true, Always: true, AlwaysScope: "pwd\x1b[2J\x07",
	})
	if strings.ContainsAny(text, "\x1b\x07") {
		t.Errorf("control bytes survived into the outcome: %q", text)
	}
}

// Review finding: answer, then one more tool, then an empty `final`. The
// answer was stashed as narration by the tool call and must still be shown.
func TestAnAnswerBeforeATrailingToolCallSurvivesAnEmptyFinal(t *testing.T) {
	m := feed(t, sizedChat(t, 120, 40),
		tok("All 4 tests pass."),
		toolCall("remember", `{"fact":"project uses pytest"}`),
		toolDone("remember", "saved"),
		event.CanonicalFinalEvent{Type: "final"},
	)
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleAssistant || last.Content != "All 4 tests pass." {
		t.Errorf("the answer was lost to the trailing tool call: %+v", last)
	}
}

// Found reading the live frames: an edit to dates.py and one to test_dates.py
// folded into "Editing file: toybox/dates.py x2" — a row naming the wrong file.
func TestAFoldedRowNamesEveryTargetItTouched(t *testing.T) {
	m := feed(t, sizedChat(t, 120, 40),
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "edit_file", Narration: "Editing file: toybox/dates.py"},
		toolDone("edit_file", "1 edit"),
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "edit_file", Narration: "Editing file: tests/test_dates.py"},
		toolDone("edit_file", "1 edit"),
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "edit_file", Narration: "Editing file: toybox/dates.py"},
		toolDone("edit_file", "1 edit"),
	)
	want := "Edited dates.py, test_dates.py x3"
	if frame := frameOf(m); !strings.Contains(frame, want) {
		t.Errorf("want %q on screen:\n%s", want, frame)
	}
}

// Esc mid-turn clears the live log; what already ran must stay on record.
func TestCancellingKeepsTheStepsThatRan(t *testing.T) {
	m := feed(t, sizedChat(t, 120, 40),
		toolCall("read_file", `{"file_path":"toybox/dates.py"}`),
		toolDone("read_file", "3 symbols"),
	)
	m.cancelFn = func() {}
	updated, _ := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(ChatModel)
	if len(m.activity) != 0 {
		t.Errorf("the live log must start over on cancel: %+v", m.activity)
	}
	if frame := frameOf(m); !strings.Contains(frame, "Read dates.py") {
		t.Errorf("the steps that ran before the cancel vanished:\n%s", frame)
	}
}

// The bar thinned its hints against a guessed width — the bare agent name plus
// " connected" — while it drew "agent gaia streaming", so from 38 to 150
// columns the last hint came out cut mid-word ("Ctrl+C q…"). Swept across every
// width, busy and idle: every hint whole, no row wider than the terminal, and
// never taller than the window.
func TestTheFrameFitsEveryWidth(t *testing.T) {
	for _, streaming := range []bool{true, false} {
		for w := 38; w <= 200; w++ {
			m := sizedChat(t, w, 30)
			m.streaming = streaming
			m.updateViewport()
			rows := strings.Split(m.View(), "\n")
			if len(rows) > 30 {
				t.Errorf("w=%d streaming=%v: %d rows on a 30-row terminal", w, streaming, len(rows))
			}
			for i, r := range rows {
				if got := ansi.StringWidth(ansi.Strip(r)); got > w {
					t.Errorf("w=%d streaming=%v: row %d is %d columns", w, streaming, i, got)
				}
			}
			if bar := strings.TrimSpace(ansi.Strip(rows[len(rows)-1])); strings.HasSuffix(bar, "…") {
				t.Errorf("w=%d streaming=%v: a hint was cut mid-word: %q", w, streaming, bar)
			}
		}
	}
}

// An answer's markdown was laid out once, at the width it arrived at. Narrow the
// window afterwards and its rows stayed that wide — the viewport clipped the
// right-hand side off tables, code and prose. Shrink and grow again: every row
// of the transcript fits the pane it is drawn in.
func TestAnAnswerReflowsWhenTheWindowNarrows(t *testing.T) {
	answer := "Fixed.\n\n| file | change | notes |\n|---|---|---|\n" +
		"| toybox/dates.py | endswith | a long note that keeps going past any sensible column |\n\n" +
		"```python\nif v.endswith((\"Z\", \"z\")):  # a trailing comment that runs well past eighty columns\n```\n\n" +
		strings.Repeat("Prose that wraps. ", 20)
	m := feed(t, sizedChat(t, 200, 40), event.CanonicalFinalEvent{Type: "final", Answer: answer})
	for _, w := range []int{100, 60, 160} {
		m.width = w
		m.resize()
		content := m.renderMessage(&m.messages[len(m.messages)-1])
		for i, row := range strings.Split(content, "\n") {
			if got := ansi.StringWidth(row); got > m.viewport.Width {
				t.Fatalf("at %d columns, row %d is %d wide — laid out for the old width: %q",
					w, i, got, ansi.Strip(row))
			}
		}
	}
}

// The chrome budget reserved two rows View never drew, so every frame stopped
// two rows short of the window. Those rows were never repainted — after a
// resize the terminal reflowed a stale status bar into them and it stayed. The
// frame fills the window exactly, full access banner and confirmation included.
func TestTheFrameFillsTheWindowExactly(t *testing.T) {
	for _, tc := range []struct {
		name string
		set  func(*ChatModel)
	}{
		{"idle", func(*ChatModel) {}},
		{"streaming", func(m *ChatModel) { m.streaming = true }},
		{"full access", func(m *ChatModel) { m.fullAccess = true }},
	} {
		for _, h := range []int{12, 24, 30, 50} {
			m := sizedChat(t, 100, h)
			m.streaming = false
			tc.set(&m)
			m.resize()
			if got := len(strings.Split(m.View(), "\n")); got != h {
				t.Errorf("%s at %d rows: the frame is %d rows", tc.name, h, got)
			}
		}
	}
	m, _ := liveModel(t)
	m.width, m.height = 100, 30
	m.resize()
	m.streaming = true
	m = feed(t, m, gatedShellCall())
	if got := len(strings.Split(m.View(), "\n")); got != 30 {
		t.Errorf("with a confirmation up the frame is %d rows of 30", got)
	}
}

// The live drive: pytest exited 2 and the step read "└ exit 2" in the success
// colour, because the shell tool reports success for a command that ran.
func TestANonZeroExitIsAFailedStep(t *testing.T) {
	for _, data := range []string{
		`{"success":true,"command_output":{"return_code":2,"stdout":"","stderr":"E   SyntaxError"}}`,
		`{"success":true,"return_code":1}`,
	} {
		m := feed(t, sizedChat(t, 120, 40),
			shellCall("python -m pytest -q"),
			event.CanonicalToolResultEvent{
				Type: "tool_result", Tool: "run_shell_command",
				Preview: "exit 2: E   SyntaxError", Data: json.RawMessage(data),
			},
		)
		item := m.activity[len(m.activity)-1]
		if item.Success == nil || *item.Success {
			t.Errorf("%s: a non-zero exit ticked as a success", data)
		}
		if !strings.HasPrefix(item.Detail, "failed") {
			t.Errorf("%s: the outcome must say it failed in words: %q", data, item.Detail)
		}
	}
	m := feed(t, sizedChat(t, 120, 40), shellCall("ls"), event.CanonicalToolResultEvent{
		Type: "tool_result", Tool: "run_shell_command", Preview: "exit 0 · 3 lines",
		Data: json.RawMessage(`{"success":true,"command_output":{"return_code":0}}`),
	})
	if item := m.activity[len(m.activity)-1]; item.Success == nil || !*item.Success {
		t.Error("a zero exit must stay a success")
	}
}

// The shell tool now reports a failed command as status "error", which the
// SSE layer carries as success:false — that must read as a failure in words.
func TestAFailedCommandReportedAsAnErrorIsAFailedStep(t *testing.T) {
	m := feed(t, sizedChat(t, 120, 40), shellCall("python -m pytest -q"), event.CanonicalToolResultEvent{
		Type: "tool_result", Tool: "run_shell_command",
		Preview: "Command failed (exit 2): E   SyntaxError",
		Data: json.RawMessage(`{"success":false,"summary":"Command failed (exit 2): E   SyntaxError",` +
			`"command_output":{"return_code":2,"stderr":"E   SyntaxError"}}`),
	})
	item := m.activity[len(m.activity)-1]
	if item.Success == nil || *item.Success {
		t.Error("a command reported as an error ticked as a success")
	}
	if !strings.HasPrefix(item.Detail, "failed") {
		t.Errorf("the outcome must say it failed in words: %q", item.Detail)
	}
}

// grep exiting 1 means "no match": the tool marks it expected_exit, and a
// search that found nothing is an answer, not a failed step.
func TestAnExpectedExitStaysASuccess(t *testing.T) {
	for _, data := range []string{
		`{"success":true,"command_output":{"return_code":1,"expected_exit":"grep exits 1 when nothing matches"}}`,
		`{"status":"success","return_code":1,"expected_exit":"grep exits 1 when nothing matches"}`,
	} {
		m := feed(t, sizedChat(t, 120, 40), shellCall("grep -r TODO src"), event.CanonicalToolResultEvent{
			Type: "tool_result", Tool: "run_shell_command",
			Preview: "grep exits 1 when nothing matches (exit 1)", Data: json.RawMessage(data),
		})
		if item := m.activity[len(m.activity)-1]; item.Success == nil || !*item.Success {
			t.Errorf("%s: an expected exit ticked as a failure", data)
		}
	}
}

// A long or multi-line question wrapped flush to column 0, so its second line
// read as stray output under it. Every continuation hangs under the text.
func TestAWrappedQuestionHangsUnderItsText(t *testing.T) {
	m := sizedChat(t, 60, 30)
	msg := Message{Role: RoleUser, Content: strings.Repeat("parse_updated rejects a lowercase z ", 4) + "\nsecond line typed with Alt+Enter"}
	rows := strings.Split(ansi.Strip(m.renderMessage(&msg)), "\n")
	if len(rows) < 3 {
		t.Fatalf("expected the question to wrap, got %q", rows)
	}
	for i, r := range rows[1:] {
		if !strings.HasPrefix(r, "       ") || strings.TrimSpace(r) == "" {
			t.Errorf("continuation %d is not under the text: %q", i+1, r)
		}
		if w := ansi.StringWidth(r); w > m.answerWidth() {
			t.Errorf("continuation %d is %d columns, wider than the answer measure", i+1, w)
		}
	}
}

// Glamour wraps every document in a blank row above and below. On top of the
// transcript's own spacing that made every gap around an answer two rows, and
// the finished answer started a row lower than its streamed copy had.
func TestAnAnswerHasNoBlankRowsOfItsOwn(t *testing.T) {
	m := feed(t, sizedChat(t, 100, 30), event.CanonicalFinalEvent{Type: "final", Answer: "Fixed — all 4 tests pass."})
	msg := m.messages[len(m.messages)-1]
	msg.Duration = 0 // just the answer, no footnote
	rows := strings.Split(ansi.Strip(m.renderMessage(&msg)), "\n")
	if first := strings.TrimSpace(rows[0]); first != "Fixed — all 4 tests pass." {
		t.Errorf("the answer's first row is %q, not its text", first)
	}
	if last := strings.TrimSpace(rows[len(rows)-1]); last == "" {
		t.Errorf("the answer ends in a blank row: %q", rows)
	}
}

// Typing during a turn appended the Enter hint AFTER a composer that already
// spanned the pane, so that row overran the terminal and JoinVertical padded
// every row of the frame to match: the whole screen wrapped the moment the
// user typed mid-turn. The composer now gives the hint its width.
func TestTypingMidTurnKeepsTheFrameInsideTheTerminal(t *testing.T) {
	for _, w := range []int{40, 60, 80, 120, 200} {
		for _, text := range []string{"hi", strings.Repeat("a long follow up ", 12)} {
			m := sizedChat(t, w, 30)
			m.input.SetValue(text)
			m.syncComposerHeight()
			m.updateViewport()
			frame := m.View()
			for i, r := range strings.Split(frame, "\n") {
				if got := ansi.StringWidth(r); got > w {
					t.Fatalf("w=%d: row %d is %d columns: %q", w, i, got, ansi.Strip(r))
				}
			}
			if w >= 60 && !strings.Contains(ansi.Strip(frame), m.midTurnEnterHint()) {
				t.Errorf("w=%d: the Enter hint vanished though there is room for it", w)
			}
		}
	}
}
