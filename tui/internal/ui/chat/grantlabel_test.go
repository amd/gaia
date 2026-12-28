// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/components"
)

func folderPrompt() event.CanonicalNeedsConfirmationEvent {
	return event.ParseCanonicalEvent([]byte(`{
		"type":"needs_confirmation","run_id":"r1","confirm_id":"files-1","action":"write_files",
		"summary":"2 new files in /out\na.md\nb.md","risk":"write",
		"always_scope":"new files in /out","changes_scope":"changes to files in /out"
	}`)).(event.CanonicalNeedsConfirmationEvent)
}

func TestFolderGrantSendsAndRecordsOnlyTheChosenScope(t *testing.T) {
	e := folderPrompt()
	for _, tc := range []struct {
		key   string
		want  client.PermissionDecision
		scope string
	}{
		{"y", client.PermissionAllow, ""},
		{"a", client.PermissionAlways, "new files in /out"},
		{"c", client.PermissionAlwaysChanges, "changes to files in /out"},
		{"n", client.PermissionDeny, ""},
	} {
		t.Run(tc.key, func(t *testing.T) {
			m, c := liveModel(t)
			m.streaming = true
			m = feed(t, m, e)
			frame := strings.Join(strings.Fields(plainFrame(m)), " ")
			for _, want := range []string{"a always: new files in /out", "c always: changes to files in /out", "n/esc deny"} {
				if !strings.Contains(frame, want) {
					t.Fatalf("missing %q in %s", want, frame)
				}
			}
			updated, cmd := answerKey(t, m, tc.key)
			if cmd == nil {
				t.Fatal("missing decision")
			}
			msg := cmd().(components.ConfirmationDecidedMsg)
			if msg.AlwaysScope != tc.scope || msg.Always != (tc.scope != "") || msg.Approved != (tc.key != "n") {
				t.Fatalf("unexpected grant %+v", msg)
			}
			updated, deliver := updated.(ChatModel).Update(msg)
			m = applyDelivery(t, updated.(ChatModel), deliver)
			if len(c.decisions) != 1 || c.decisions[0] != tc.want || c.confirmIDs[0] != e.ConfirmID {
				t.Fatalf("sent %v for %v, want %s for %s", c.decisions, c.confirmIDs, tc.want, e.ConfirmID)
			}
			if tc.scope != "" && !strings.Contains(approvalOf(m), "'"+tc.scope+"'") {
				t.Errorf("transcript omitted the chosen scope: %s", approvalOf(m))
			}
		})
	}
}

func TestFolderChangesNeverGrantedByTyping(t *testing.T) {
	m, c := liveModel(t)
	m.streaming = true
	m = feed(t, m, folderPrompt())
	updated, cmd := m.handleKey(runeKeyMsg("C"))
	m = updated.(ChatModel)
	if cmd != nil || !m.confirmation.Chosen() || !strings.Contains(plainFrame(m), "enter to confirm") {
		t.Fatalf("a lone C must only highlight the choice:\n%s", plainFrame(m))
	}
	m = typeAndSettle(t, m, "heck the draft")
	m, cmd = press(t, m, tea.KeyEnter)
	promptStillWaiting(t, m)
	if cmd != nil || m.input.Value() != "Check the draft" || m.confirmation.Chosen() || len(c.decisions) != 0 {
		t.Fatalf("a draft changed the grant: %q, decisions %v", m.input.Value(), c.decisions)
	}
}

func TestLongFolderApprovalKeepsTheFileAndTheGrantVisible(t *testing.T) {
	m, _ := liveModel(t)
	m.width = 72
	grant := "approved this session — 'changes to files in /home/a-long-folder-name/another-folder/monthly-reports'"
	item := ActivityItem{Content: "Write invoice.txt", Done: true, Approval: grant}
	rows := m.renderAct(workEntry{kind: "act", text: item.Content, items: []ActivityItem{item}}, true, false, m.logWidth())
	for _, row := range rows {
		if displayWidth(row) > m.width {
			t.Errorf("approval overflows the terminal: %q", row)
		}
	}
	text := strings.Join(rows, "")
	if !strings.Contains(text, "invoice.txt") || !strings.Contains(text, "monthly-reports") {
		t.Errorf("incomplete approval: %s", text)
	}
}

func TestFolderChangesRequireAnExplicitOffer(t *testing.T) {
	for name, alter := range map[string]func(*event.CanonicalNeedsConfirmationEvent){
		"no changes":   func(e *event.CanonicalNeedsConfirmationEvent) { e.ChangesScope = "" },
		"no primary":   func(e *event.CanonicalNeedsConfirmationEvent) { e.AlwaysScope = "" },
		"unsafe label": func(e *event.CanonicalNeedsConfirmationEvent) { e.AlwaysLabel = "new files in /out\x1b[2J" },
		"no prompt id": func(e *event.CanonicalNeedsConfirmationEvent) { e.ConfirmID = "" },
		"blank id":     func(e *event.CanonicalNeedsConfirmationEvent) { e.ConfirmID = "  " },
		"malformed":    func(e *event.CanonicalNeedsConfirmationEvent) { e.ChangesScope += "\x1b[2J" },
		"personal":     func(e *event.CanonicalNeedsConfirmationEvent) { e.NeedsPerson = true },
		"rerun":        func(e *event.CanonicalNeedsConfirmationEvent) { e.RerunQuestion = "Allow this once?" },
	} {
		t.Run(name, func(t *testing.T) {
			e := folderPrompt()
			alter(&e)
			m, c := liveModel(t)
			m.streaming = true
			m = feed(t, m, e)
			if strings.Contains(plainFrame(m), "c always") {
				t.Fatalf("offered an unsupported grant:\n%s", plainFrame(m))
			}
			updated, cmd := answerKey(t, m, "c")
			m = updated.(ChatModel)
			promptStillWaiting(t, m)
			if cmd != nil || len(c.decisions) != 0 || m.input.Value() != "c" {
				t.Error("c should be ordinary text")
			}
		})
	}
}

// The "always" choice of a multi-line command: gaiacpp sends the grant with
// each line break as [U+000A], and the label repeated all 49 lines of it.
func TestAMultiLineCommandsAlwaysChoiceShowsItsFirstLine(t *testing.T) {
	lines := []string{"python3 -c 'import os", "total = 0"}
	for i := 0; i < 40; i++ {
		lines = append(lines, "x = 1 # step")
	}
	lines = append(lines, "print(total)'")
	command := strings.Join(lines, "\n")

	m, _ := liveModel(t)
	m.streaming = true
	m = feed(t, m, event.CanonicalNeedsConfirmationEvent{
		Type: "needs_confirmation", RunID: "run-1", Action: "run_shell_command",
		Summary: command, ConfirmID: "cid-1", Risk: "execute",
		AlwaysScope: "Run `" + strings.Join(lines, "[U+000A]") + "`",
	})

	frame := plainFrame(m)
	t.Logf("\n%s", frame)
	if strings.Contains(frame, "U+000A") {
		t.Error("the always choice shows line breaks as [U+000A]")
	}
	if !strings.Contains(frame, "a always: Run `python3 -c 'import os … (this session)") {
		t.Error("the always choice does not name the command by its first line")
	}
	if n := strings.Count(frame, "total = 0"); n != 1 {
		t.Errorf("the command's second line is painted %d times, want once (on the card)", n)
	}
}

// Over the daemon, gaiacpp's always_scope is its own key and always_label its
// wording; the key is not something to show anyone.
func TestTheAlwaysChoiceUsesTheAgentsWordingOverItsKey(t *testing.T) {
	m, _ := liveModel(t)
	m.streaming = true
	m = feed(t, m, event.CanonicalNeedsConfirmationEvent{
		Type: "needs_confirmation", RunID: "run-1", Action: "run_shell_command",
		Summary: "ps -o pid -p 1", ConfirmID: "cid-1", Risk: "execute",
		AlwaysScope: "bash_execute:exact:ps -o pid -p 1",
		AlwaysLabel: "Run `ps -o pid -p 1`",
	})

	frame := plainFrame(m)
	if strings.Contains(frame, "bash_execute:exact") {
		t.Errorf("the always choice shows the agent's internal key:\n%s", frame)
	}
	if !strings.Contains(frame, "a always: Run `ps -o pid -p 1` (this session)") {
		t.Errorf("the always choice does not use the agent's wording:\n%s", frame)
	}
}

func TestGrantShown(t *testing.T) {
	for _, c := range []struct{ label, scope, want string }{
		{"", "pytest", "pytest"},
		{"Run `gh issue list`", "bash_execute:exact:gh issue list", "Run `gh issue list`"},
		{"", "Run `a  [U+000A]b`", "Run `a …"},
		{"Run `a\nb\nc`", "", "Run `a …"},
	} {
		if got := grantShown(c.label, c.scope); got != c.want {
			t.Errorf("grantShown(%q, %q) = %q, want %q", c.label, c.scope, got, c.want)
		}
	}
}
