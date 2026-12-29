package components

import (
	"strconv"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/ui/theme"
)

// --- state machine: pending -> approved / denied / timed-out ---------------

func TestConfirmationStartsPending(t *testing.T) {
	if ActionTitle("pc_app") != "Allow desktop control?" {
		t.Fatal("the permission card should describe the desktop grant")
	}
	m := NewConfirmationModel("run-1", "write_file", "Write notes.md", "")
	if !m.Pending() {
		t.Fatalf("state = %v, want Pending", m.State())
	}
}

func TestConfirmationYApproves(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "Write notes.md", "")
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y")})
	if updated.State() != ConfirmationApproved {
		t.Errorf("state = %v, want Approved", updated.State())
	}
	if cmd == nil {
		t.Fatal("approving produced no command")
	}
	msg, ok := cmd().(ConfirmationDecidedMsg)
	if !ok {
		t.Fatalf("expected ConfirmationDecidedMsg, got %#v", cmd())
	}
	if !msg.Approved || msg.TimedOut {
		t.Errorf("decided msg = %+v, want Approved=true TimedOut=false", msg)
	}
	if msg.RunID != "run-1" || msg.Action != "write_file" {
		t.Errorf("decided msg lost identity: %+v", msg)
	}
}

func TestConfirmationCapitalYApproves(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "", "")
	updated, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("Y")})
	if updated.State() != ConfirmationApproved {
		t.Errorf("state = %v, want Approved", updated.State())
	}
}

func TestConfirmationNDenies(t *testing.T) {
	m := NewConfirmationModel("run-1", "forget_everything", "Erase every memory", "")
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("n")})
	if updated.State() != ConfirmationDenied {
		t.Errorf("state = %v, want Denied", updated.State())
	}
	msg := cmd().(ConfirmationDecidedMsg)
	if msg.Approved {
		t.Error("'n' must never approve")
	}
}

func TestConfirmationEscDenies(t *testing.T) {
	m := NewConfirmationModel("run-1", "forget_everything", "", "")
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if updated.State() != ConfirmationDenied {
		t.Errorf("state = %v, want Denied", updated.State())
	}
	msg := cmd().(ConfirmationDecidedMsg)
	if msg.Approved {
		t.Error("Esc must never approve")
	}
}

// No other key may approve or deny by accident — a stray keystroke while the
// user is mid-thought must not silently make an irreversible decision.
func TestConfirmationOtherKeysDoNothing(t *testing.T) {
	for _, key := range []tea.KeyMsg{
		{Type: tea.KeyRunes, Runes: []rune("x")},
		{Type: tea.KeyRunes, Runes: []rune("1")},
		{Type: tea.KeyRunes, Runes: []rune(" ")},
		{Type: tea.KeyEnter},
		{Type: tea.KeyTab},
		{Type: tea.KeyUp},
	} {
		m := NewConfirmationModel("run-1", "write_file", "", "")
		updated, cmd := m.Update(key)
		if updated.State() != ConfirmationPending {
			t.Errorf("key %v resolved the confirmation to %v; only y/n/esc may", key, updated.State())
		}
		if cmd != nil {
			t.Errorf("key %v produced a command; only y/n/esc may", key)
		}
	}
}

func TestConfirmationTimeoutDeniesWithWarning(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "Write report.md", "")
	updated, cmd := m.ResolveTimeout(m.ExpiryMsg())
	if updated.State() != ConfirmationTimedOut {
		t.Fatalf("state = %v, want TimedOut", updated.State())
	}
	if cmd == nil {
		t.Fatal("the timeout produced no decision")
	}
	msg := cmd().(ConfirmationDecidedMsg)
	if msg.Approved {
		t.Error("a timeout must never resolve to approved")
	}
	if !msg.TimedOut {
		t.Error("the decision must record that it came from the timeout, so the UI can warn")
	}
}

// A timer for a DIFFERENT (superseded) confirmation must never resolve this one.
func TestConfirmationTimeoutIgnoresAnotherRun(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "", "")
	updated, cmd := m.ResolveTimeout(ConfirmationTimeoutMsg{RunID: "run-2", Seq: m.Seq()})
	if updated.State() != ConfirmationPending {
		t.Errorf("state = %v, want still Pending (the timer was for a different run)", updated.State())
	}
	if cmd != nil {
		t.Error("a stale timer must not produce a decision")
	}
}

// Once resolved, further keys and a late timeout are no-ops — a decision is
// made once.
func TestConfirmationResolvedIgnoresFurtherInput(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "", "")
	m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y")})
	if m.State() != ConfirmationApproved {
		t.Fatalf("setup: state = %v, want Approved", m.State())
	}

	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("n")})
	if updated.State() != ConfirmationApproved {
		t.Errorf("a resolved confirmation flipped to %v on a further key", updated.State())
	}
	if cmd != nil {
		t.Error("a resolved confirmation must not emit a second decision")
	}

	updated, cmd = m.ResolveTimeout(m.ExpiryMsg())
	if updated.State() != ConfirmationApproved {
		t.Errorf("a resolved confirmation flipped to %v on a late timeout", updated.State())
	}
	if cmd != nil {
		t.Error("a resolved confirmation must not emit a second decision from a late timeout")
	}
}

// --- risk tiers --------------------------------------------------------

func TestClassifyActionRiskKnownActions(t *testing.T) {
	for action, want := range map[string]RiskTier{
		"write_file":                RiskWrite,
		"edit_file":                 RiskWrite,
		"edit_image":                RiskWrite,
		"upscale_image":             RiskWrite,
		"generate_3d_model":         RiskWrite,
		"install_skill":             RiskWrite,
		"share_engineering_context": RiskWrite,
		"forget_everything":         RiskDestructive,
		"run_python":                RiskDestructive,
	} {
		if got := ClassifyActionRisk(action); got != want {
			t.Errorf("ClassifyActionRisk(%q) = %v, want %v", action, got, want)
		}
	}
}

// The folder-access prompt read "WRITE Allow allow_path_access?" — the tool's
// internal name as the question.
func TestPathAccessPromptAsksInWords(t *testing.T) {
	if got := ActionTitle("allow_path_access"); strings.Contains(got, "_") {
		t.Errorf("ActionTitle(allow_path_access) = %q, want a plain question", got)
	}
}

func TestDesktopAccessBadgeCoversInspectionAndChanges(t *testing.T) {
	m := NewConfirmationModel("run-1", "pc_app", "This includes making changes.", "").WithRisk("write")
	if m.tier != RiskWrite {
		t.Fatal("desktop control must retain the agent's write risk")
	}
	view := m.View()
	if !strings.Contains(view, "ACCESS") || strings.Contains(view, "WRITE") || !strings.Contains(view, "making changes") {
		t.Errorf("unexpected desktop access card: %q", view)
	}
}

// A read outside the chat's folders raised this card headed WRITE.
func TestPathAccessPromptIsNotHeadedWrite(t *testing.T) {
	m := NewConfirmationModel("run-1", "allow_path_access", "Allow GAIA to use the file note.txt for this session?", "")
	view := m.View()
	if !strings.Contains(view, "ACCESS") || strings.Contains(view, "WRITE") {
		t.Errorf("path access card = %q, want it headed ACCESS, not WRITE", view)
	}
}

// Several new files are one question that shows every one of them.
func TestSavingSeveralFilesIsOneWritePromptThatListsThem(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_files",
		"2 new files in /out/reports\na.md\nb.md", "").
		WithLiveChannel("cid-1", "new files in /out/reports")
	m.SetWidth(100)
	view := stripANSI(m.View())
	for _, want := range []string{
		"WRITE", "Save these new files?", "a.md", "b.md", "y once",
		"a always: new files in /out/reports (this session)", "n/esc deny",
	} {
		if !strings.Contains(view, want) {
			t.Errorf("files card missing %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, "DESTRUCTIVE") {
		t.Errorf("files card is headed DESTRUCTIVE:\n%s", view)
	}
}

// The trust question is asked in words and is not mistaken for a destructive action.
func TestProjectTrustPromptAsksInWords(t *testing.T) {
	if got := ActionTitle("trust_project_folder"); strings.Contains(got, "_") {
		t.Errorf("ActionTitle(trust_project_folder) = %q, want a plain question", got)
	}
	if got := ClassifyActionRisk("trust_project_folder"); got != RiskWrite {
		t.Errorf("ClassifyActionRisk(trust_project_folder) = %v, want %v", got, RiskWrite)
	}
}

// The yes is kept for the folder, so the key must not promise "once".
func TestProjectTrustPromptNamesWhatYesKeeps(t *testing.T) {
	m := NewConfirmationModel("run-1", "trust_project_folder", "Trust this folder?", "").
		WithLiveChannel("cid-1", "")
	view := stripANSI(m.View())
	if !strings.Contains(view, "y trust this folder") {
		t.Errorf("trust prompt should offer y to trust the folder:\n%s", view)
	}
	if strings.Contains(view, "y once") {
		t.Errorf("trust prompt must not say once; the answer is saved:\n%s", view)
	}
}

// An action this client has never heard of still gated the sidecar on
// confirmation, so it gets the MORE cautious tier, not less.
func TestClassifyActionRiskUnknownDefaultsToDestructive(t *testing.T) {
	if got := ClassifyActionRisk("some_future_tool"); got != RiskDestructive {
		t.Errorf("unknown action classified as %v, want RiskDestructive (fail cautious)", got)
	}
}

// Risk-tier -> badge/appearance mapping for all four tiers, including the two
// (Read, Denied) that a live needs_confirmation event never actually carries —
// the type is a complete, reusable classification, not one built to fit only
// what the wire happens to send today.
func TestRiskTierBadgesAreDistinctForAllFourTiers(t *testing.T) {
	badges := map[RiskTier]string{}
	for _, tier := range []RiskTier{RiskRead, RiskWrite, RiskDestructive, RiskDenied} {
		b := tier.Badge()
		if strings.TrimSpace(b) == "" {
			t.Errorf("tier %v has an empty badge", tier)
		}
		badges[tier] = b
	}
	seen := map[string]RiskTier{}
	for tier, b := range badges {
		if other, dup := seen[b]; dup {
			t.Errorf("tiers %v and %v render the same badge %q", tier, other, b)
		}
		seen[b] = tier
	}
}

func TestRiskTierBadgeWords(t *testing.T) {
	for tier, want := range map[RiskTier]string{
		RiskRead:        "READ",
		RiskWrite:       "WRITE",
		RiskDestructive: "DESTRUCTIVE",
		RiskDenied:      "BLOCKED",
		RiskExecute:     "RUNS CODE",
	} {
		if b := tier.Badge(); !strings.Contains(b, want) {
			t.Errorf("Badge() for %v = %q, want it to contain %q", tier, b, want)
		}
	}
}

// --- rendering -----------------------------------------------------------

func TestConfirmationViewShowsActionSummaryAndBadge(t *testing.T) {
	m := NewConfirmationModel("run-1", "share_engineering_context", `Share build.log with reviewer@example.com — "nightly failure"?`, "")
	view := stripANSI(m.View())
	for _, want := range []string{"Share this snapshot with the coding app?", "reviewer@example.com", "WRITE"} {
		if !strings.Contains(view, want) {
			t.Errorf("view missing %q:\n%s", want, view)
		}
	}
}

// The destructive tier carries a visible extra warning the write tier does not.
func TestDestructiveTierShowsExtraWarning(t *testing.T) {
	write := stripANSI(NewConfirmationModel("run-1", "write_file", "x", "").View())
	destructive := stripANSI(NewConfirmationModel("run-1", "forget_everything", "x", "").View())

	if strings.Contains(write, "cannot be") {
		t.Errorf("write tier should not show the irreversibility warning:\n%s", write)
	}
	if !strings.Contains(destructive, "cannot be") && !strings.Contains(destructive, "not be reversible") {
		t.Errorf("destructive tier must show an extra warning:\n%s", destructive)
	}
}

// An UNDELIVERABLE prompt keeps the auto-deny, and says so. There is nothing
// to wait for: the run already ended, so expiring costs nothing and pretending
// otherwise would be the lie.
func TestConfirmationHintNamesTheKeysAndTimeout(t *testing.T) {
	view := stripANSI(NewConfirmationModel("run-1", "write_file", "x", "").View())
	for _, want := range []string{"y once", "n/esc deny", "30s"} {
		if !strings.Contains(view, want) {
			t.Errorf("hint missing %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, "a always") {
		t.Errorf("always must not be offered with no channel to grant it on:\n%s", view)
	}
}

// A LIVE prompt offers all three outcomes and runs the long clock, not the
// short one. This is the defect the whole change exists for: a real question
// that silently answered itself after 30s.
func TestLiveConfirmationOffersAlwaysAndABoundedClock(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command",
		`Run 'run_shell_command' with command="pwd"?`, "").
		WithLiveChannel("cid-1", "pwd")
	view := stripANSI(m.View())

	for _, want := range []string{
		"y once",
		"a always: pwd (this session)",
		"n/esc deny",
		"expires in 10",
		`command="pwd"`, // the payload the old prompt hid
	} {
		if !strings.Contains(view, want) {
			t.Errorf("live modal missing %q:\n%s", want, view)
		}
	}
	// The short clock belongs to an undeliverable prompt. Advertising 30s on a
	// live one is the defect the long bound exists to avoid: it steals a
	// decision the user was in the middle of making.
	if strings.Contains(view, "30s") {
		t.Errorf("a live prompt must not advertise the short countdown:\n%s", view)
	}
	if !m.Deliverable() {
		t.Error("a live prompt must be deliverable")
	}
	// Every prompt is bounded — unbounded is a hang with no way out — so the
	// live one differs only in how long it waits.
	if m.timeout() != DeliverableConfirmationTimeout {
		t.Errorf("live clock = %v, want %v", m.timeout(), DeliverableConfirmationTimeout)
	}
}

// The three outcomes are distinct on the wire, and "always" implies approval.
func TestEachOutcomeIsDistinct(t *testing.T) {
	for _, tc := range []struct {
		key          string
		wantApproved bool
		wantAlways   bool
		wantState    ConfirmState
	}{
		{"y", true, false, ConfirmationApproved},
		{"a", true, true, ConfirmationAlways},
		{"n", false, false, ConfirmationDenied},
	} {
		t.Run(tc.key, func(t *testing.T) {
			m := NewConfirmationModel("run-1", "run_shell_command", "x", "").
				WithLiveChannel("cid-1", "gh issue list")
			updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(tc.key)})
			if tc.key == "a" {
				// "Always" is only highlighted by its letter; Enter grants it.
				if cmd != nil || !updated.Pending() {
					t.Fatal("a alone granted always")
				}
				updated, cmd = updated.Update(tea.KeyMsg{Type: tea.KeyEnter})
			}
			if cmd == nil {
				t.Fatalf("%q did not resolve the confirmation", tc.key)
			}
			msg := cmd().(ConfirmationDecidedMsg)
			if msg.Approved != tc.wantApproved || msg.Always != tc.wantAlways {
				t.Errorf("%q -> Approved=%v Always=%v, want %v/%v",
					tc.key, msg.Approved, msg.Always, tc.wantApproved, tc.wantAlways)
			}
			if updated.State() != tc.wantState {
				t.Errorf("%q -> state %v, want %v", tc.key, updated.State(), tc.wantState)
			}
			if msg.ConfirmID != "cid-1" {
				t.Errorf("the decision lost the prompt id: %q", msg.ConfirmID)
			}
			if !msg.Deliverable {
				t.Error("a live decision must be marked deliverable")
			}
		})
	}
}

// "always" on a prompt with no channel would promise a suppression nobody
// records, so the key does nothing at all rather than lying.
func TestAlwaysIsInertWithoutALiveChannel(t *testing.T) {
	m := NewConfirmationModel("run-1", "write_file", "x", "")
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	if cmd != nil {
		t.Error("'a' must not resolve an undeliverable confirmation")
	}
	if !updated.Pending() {
		t.Error("the confirmation must still be pending")
	}
}

// The timeout is the one thing that must never change meaning: where it still
// applies, expiry denies; where it does not, it is not armed at all.
func TestTimeoutNeverApproves(t *testing.T) {
	t.Run("undeliverable expires to denied", func(t *testing.T) {
		m := NewConfirmationModel("run-1", "write_file", "x", "")
		updated, cmd := m.ResolveTimeout(m.ExpiryMsg())
		if cmd == nil {
			t.Fatal("the timeout produced no decision")
		}
		msg := cmd().(ConfirmationDecidedMsg)
		if msg.Approved || msg.Always || !msg.TimedOut {
			t.Errorf("expiry must deny: %+v", msg)
		}
		if updated.State() != ConfirmationTimedOut {
			t.Errorf("state = %v, want timed out", updated.State())
		}
	})

	// A live prompt used to ignore the tick entirely and wait forever. It now
	// waits far longer than a decision takes, and then denies — because a turn
	// that can never end is not the safer failure. What must NOT change is the
	// direction: expiry denies, never approves.
	t.Run("live prompt expires on the long clock, and denies", func(t *testing.T) {
		m := NewConfirmationModel("run-1", "run_shell_command", "x", "").
			WithLiveChannel("cid-1", "gh issue list")
		updated, cmd := m.ResolveTimeout(m.ExpiryMsg())
		if cmd == nil {
			t.Fatal("a live prompt must still be bounded")
		}
		msg := cmd().(ConfirmationDecidedMsg)
		if msg.Approved || msg.Always || !msg.TimedOut {
			t.Errorf("expiry must deny, never approve: %+v", msg)
		}
		if updated.State() != ConfirmationTimedOut {
			t.Errorf("state = %v, want timed out", updated.State())
		}
	})

	t.Run("the live clock is much longer than the undeliverable one", func(t *testing.T) {
		live := NewConfirmationModel("r", "a", "s", "").WithLiveChannel("c", "")
		dead := NewConfirmationModel("r", "a", "s", "")
		if live.timeout() <= dead.timeout() {
			t.Errorf("live %v must outlast undeliverable %v — a human is reading it",
				live.timeout(), dead.timeout())
		}
		if dead.timeout() != ConfirmationTimeout {
			t.Errorf("undeliverable clock changed: %v", dead.timeout())
		}
	})
}

// "Always" is the agent's call, not the renderer's. No scope on the event means
// no grant is on offer, however deliverable the decision is - a client that
// invented one would promise something nothing enforces.
func TestAlwaysNeedsAScopeFromTheAgent(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "x", "").
		WithLiveChannel("cid-1", "")
	view := stripANSI(m.View())
	if strings.Contains(view, " a allow ") {
		t.Errorf("always offered with no scope to grant:\n%s", view)
	}

	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	if cmd != nil || !updated.Pending() {
		t.Error("'a' must be inert when the agent named no scope")
	}
}

// The grant the modal promises is the one the agent will record - never widened
// to the whole tool. One keypress on `gh issue list` must not read as, or
// become, "any run_shell_command".
func TestAlwaysPromisesOnlyTheScopeTheAgentNamed(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command",
		`Run 'run_shell_command' with command="gh issue list"?`, "").
		WithLiveChannel("cid-1", "gh issue list")

	view := stripANSI(m.View())
	if !strings.Contains(view, "a always: gh issue list (this session)") {
		t.Errorf("the offer must name the scope:\n%s", view)
	}
	for _, forbidden := range []string{"any arguments", "any run_shell_command"} {
		if strings.Contains(view, forbidden) {
			t.Errorf("the offer must not read as tool-wide (%q):\n%s", forbidden, view)
		}
	}

	chosen, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	_, cmd := chosen.Update(tea.KeyMsg{Type: tea.KeyEnter})
	msg := cmd().(ConfirmationDecidedMsg)
	if msg.AlwaysScope != "gh issue list" {
		t.Errorf("the decision carried scope %q, want the one shown", msg.AlwaysScope)
	}
}

// A `pwd` must not be badged the same as a permanent delete: a badge that
// reads DESTRUCTIVE on everything stops carrying information.
func TestKnownToolsAreClassifiedRatherThanAllDestructive(t *testing.T) {
	for tool, want := range map[string]RiskTier{
		"write_file":        RiskWrite,
		"install_skill":     RiskWrite,
		"run_shell_command": RiskDestructive,
		"forget_everything": RiskDestructive,
	} {
		if got := ClassifyActionRisk(tool); got != want {
			t.Errorf("ClassifyActionRisk(%q) = %v, want %v", tool, got, want)
		}
	}
	// The cautious default for something this build has never heard of stands.
	if got := ClassifyActionRisk("some_tool_from_the_future"); got != RiskDestructive {
		t.Errorf("unknown tool tier = %v, want destructive", got)
	}
}

// Rendering at a narrow width must not panic and must not wrap raggedly — every
// line at or under the effective width (see #2518, a ragged-wrap defect in a
// neighbouring card this modal must not repeat). SetWidth floors at 24 — below
// that a bordered, padded panel has no room left for readable text — so a
// request under the floor is checked against the floor, not the raw ask.
func TestConfirmationRendersLegiblyAtNarrowWidths(t *testing.T) {
	for _, width := range []int{20, 24, 32, 40, 60, 80} {
		t.Run(strconv.Itoa(width), func(t *testing.T) {
			defer func() {
				if r := recover(); r != nil {
					t.Fatalf("View() panicked at width %d: %v", width, r)
				}
			}()
			effective := width
			if effective < 24 {
				effective = 24
			}
			m := NewConfirmationModel("run-1", "forget_everything",
				"Erase every memory and past conversation stored for a-very-long-account-name@example-corp.com "+
					`including "Re: Re: Re: quarterly numbers and the follow up nobody asked for"?`, "")
			m.SetWidth(width)
			view := stripANSI(m.View())
			for _, line := range strings.Split(view, "\n") {
				if w := len([]rune(line)); w > effective {
					t.Errorf("width %d (effective %d): line is %d cols: %q", width, effective, w, line)
				}
			}
		})
	}
}

func TestConfirmationViewDoesNotPanicWhenResolved(t *testing.T) {
	for _, state := range []ConfirmState{ConfirmationApproved, ConfirmationDenied, ConfirmationTimedOut} {
		m := NewConfirmationModel("run-1", "write_file", "x", "")
		switch state {
		case ConfirmationApproved:
			m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y")})
		case ConfirmationDenied:
			m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("n")})
		case ConfirmationTimedOut:
			m, _ = m.ResolveTimeout(m.ExpiryMsg())
		}
		_ = m.View() // must not panic
	}
}

// A warning users learn is false on the safe calls is the warning they dismiss
// without reading on the dangerous one. `pwd` is tiered Destructive because
// run_shell_command's NAME does not bound it — not because pwd is destructive.
func TestDestructiveWarningDistinguishesUnboundedFromIrreversible(t *testing.T) {
	shell := destructiveWarning("run_shell_command", false)
	if strings.Contains(shell, "may not be reversible") {
		t.Errorf("shell warning still claims irreversibility: %q", shell)
	}
	if !strings.Contains(shell, "check the command above") {
		t.Errorf("shell warning must point at the command on screen: %q", shell)
	}

	if got := destructiveWarning("wait_for_condition", false); got != shell {
		t.Errorf("both shell tools must share the wording, got %q", got)
	}

	// A genuinely irreversible action keeps the strong claim.
	del := destructiveWarning("forget_everything", false)
	if !strings.Contains(del, "may not be reversible") {
		t.Errorf("forget_everything lost its warning: %q", del)
	}
}

// The modal renders the wording the tier chose, not a hardcoded sentence.
func TestConfirmationViewUsesTheUnboundedWording(t *testing.T) {
	m := NewConfirmationModel(
		"run-1",
		"run_shell_command",
		`Run 'run_shell_command' with command="pwd"?`,
		"",
	)

	view := m.View()
	if strings.Contains(view, "may not be reversible") {
		t.Errorf("a pwd confirmation still reads as irreversible:\n%s", view)
	}
	if !strings.Contains(view, "DESTRUCTIVE") {
		t.Errorf("the cautious badge should remain:\n%s", view)
	}
}

func TestEngineeringConsentIsWriteNotDestruction(t *testing.T) {
	for _, action := range []string{"share_engineering_context", "append_engineering_context", "approve_engineering_code"} {
		if got := ClassifyActionRisk(action); got != RiskWrite {
			t.Errorf("%s = %v, want write", action, got)
		}
		view := stripANSI(NewConfirmationModel("run-1", action, "Share selected context with Codex", "").View())
		if strings.Contains(view, "DESTRUCTIVE") || !strings.Contains(view, "Codex") {
			t.Errorf("misleading confirmation: %s", view)
		}
	}
}

// --- #4446: proportionate labels, one command, y/a/n, timeout ---------------

// The agent read the command; its label replaces the tool-name guess. Running
// the tests is RUNS CODE, never DESTRUCTIVE, and carries no warning paragraph.
func TestAgentRiskReplacesTheToolNameGuess(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "python -m pytest -q tests/", "").
		WithRisk("execute")
	view := stripANSI(m.View())
	if !strings.Contains(view, "RUNS CODE") {
		t.Errorf("a test run must be labelled RUNS CODE:\n%s", view)
	}
	for _, forbidden := range []string{"DESTRUCTIVE", "may not be reversible", "check the command above"} {
		if strings.Contains(view, forbidden) {
			t.Errorf("a test run must not carry %q:\n%s", forbidden, view)
		}
	}

	rm := stripANSI(NewConfirmationModel("run-1", "run_shell_command", "rm -rf build", "").
		WithRisk("destructive").View())
	if !strings.Contains(rm, "DESTRUCTIVE") || !strings.Contains(rm, "may not be reversible") {
		t.Errorf("a delete keeps the strong label and warning:\n%s", rm)
	}
}

// An unknown risk word never softens the label.
func TestUnknownRiskKeepsTheCautiousTier(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "x", "").WithRisk("harmless")
	if m.tier != RiskDestructive {
		t.Errorf("tier = %v, want the cautious default", m.tier)
	}
}

// The command appears once: the title asks in words, the body is the command.
func TestTheCommandIsShownOnce(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command",
		"python -m pytest -q tests/ 2>&1\nin ~/AppData/…/newuser/proj", "").
		WithRisk("execute").WithLiveChannel("cid", "pytest")
	view := stripANSI(m.View())
	if n := strings.Count(view, "python -m pytest"); n != 1 {
		t.Errorf("the command appears %d times, want once:\n%s", n, view)
	}
	if strings.Contains(view, "run_shell_command") {
		t.Errorf("the tool name is the machine's handle, not the question:\n%s", view)
	}
	if !strings.Contains(view, "Run this command?") {
		t.Errorf("missing the plain-language title:\n%s", view)
	}
}

// The keys are the last line, so a clipped modal is still answerable, and the
// mode hint sits above them with a blank row between, so the keys stand apart.
func TestKeysAreTheLastLineAndTheModeHintIsAbove(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "pytest", "").
		WithLiveChannel("cid", "pytest")
	m.SetModeHint("mode: ask · shift+tab to change")
	lines := strings.Split(strings.TrimRight(stripANSI(m.View()), "\n "), "\n")
	last := strings.TrimSpace(lines[len(lines)-1])
	if !strings.HasPrefix(last, "y once · a always: pytest") {
		t.Errorf("last line = %q, want the keys", last)
	}
	if gap := strings.TrimSpace(lines[len(lines)-2]); gap != "" {
		t.Errorf("line above the keys = %q, want a blank spacer", gap)
	}
	if prev := lines[len(lines)-3]; !strings.Contains(prev, "shift+tab to change") {
		t.Errorf("two lines above the keys = %q, want the mode hint", prev)
	}
}

// The keys are what the user must act on, so they are never drawn in the dim
// hint style, and nothing on the prompt is drawn in the error red.
func TestTheKeysAreProminentAndNothingIsRed(t *testing.T) {
	if confirmationKeyStyle.GetForeground() == confirmationHintStyle.GetForeground() {
		t.Error("the keys share the dim hint colour")
	}
	if !confirmationKeyStyle.GetBold() {
		t.Error("the keys must be bold")
	}
	for name, style := range map[string]lipgloss.Style{
		"title": confirmationTitleStyle, "body": confirmationBodyStyle,
		"denied": confirmationNoStyle, "key": confirmationKeyStyle,
	} {
		if style.GetForeground() == theme.Danger {
			t.Errorf("the %s text is red, which reads as an error", name)
		}
	}
}

// Saying no is the user's choice, and the modal says so in those words.
func TestADeniedPromptSaysDeclinedByYou(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "docker ps", "").WithLiveChannel("cid", "")
	m = pressKey(m, "n")
	view := strings.Join(strings.Fields(stripANSI(m.View())), " ")
	if !strings.Contains(view, "declined by you") {
		t.Errorf("the outcome must say the user declined it:\n%s", view)
	}
}

// Timing out is not the user saying no, and the modal must not say it was.
func TestATimedOutPromptSaysTimedOutNotDenied(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "pytest", "").WithLiveChannel("cid", "")
	m, cmd := m.ResolveTimeout(m.ExpiryMsg())
	msg := cmd().(ConfirmationDecidedMsg)
	if !msg.TimedOut || msg.Approved {
		t.Fatalf("decision = %+v, want a timed-out non-approval", msg)
	}
	view := strings.Join(strings.Fields(stripANSI(m.View())), " ")
	if !strings.Contains(view, "not that you said no") {
		t.Errorf("the timeout must be told apart from a refusal:\n%s", view)
	}
}

// Python code is as unbounded as a shell command: a groupby must not be told it
// "may not be reversible", and the warning must point at the code on screen.
func TestDestructiveWarningForCodeRunnersPointsAtTheCode(t *testing.T) {
	for _, tool := range []string{"run_python", "execute_python_file"} {
		if got := ClassifyActionRisk(tool); got != RiskDestructive {
			t.Errorf("ClassifyActionRisk(%q) = %v, want destructive", tool, got)
		}
		w := destructiveWarning(tool, false)
		if strings.Contains(w, "may not be reversible") || !strings.Contains(w, "check the code above") {
			t.Errorf("%s warning = %q", tool, w)
		}
	}
	if got := destructiveWarning("wait_for_condition", false); got != destructiveWarning("run_shell_command", false) {
		t.Errorf("wait_for_condition polls with a shell command, got %q", got)
	}
	for _, tool := range []string{"install_cli", "sign_in_cli"} {
		if got := ClassifyActionRisk(tool); got != RiskWrite {
			t.Errorf("ClassifyActionRisk(%q) = %v, want write", tool, got)
		}
	}
}

// The long-turn check-in is a plain question, never a generic tool prompt, and
// a check-in in a shape this build does not know is still shown as sent.
func TestTheLongTurnCheckInReadsAsAQuestion(t *testing.T) {
	m := NewConfirmationModel("r", "continue_long_turn", `{"steps":200,"model":"DeepSeek-V4.1-Flash"}`, "")
	m.SetWidth(80)
	view := ansi.Strip(m.View())
	for _, want := range []string{"Keep going?", "200 steps so far on DeepSeek-V4.1-Flash"} {
		if !strings.Contains(view, want) {
			t.Errorf("the check-in lost %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, "Allow continue_long_turn") || strings.Contains(view, `"steps"`) {
		t.Errorf("the check-in reads as a raw tool prompt:\n%s", view)
	}
	for _, odd := range []string{"", "steps=200", `{"model":"x"}`, "not json"} {
		if got := longTurnSummary(odd); got != odd {
			t.Errorf("longTurnSummary(%q) = %q; an unknown shape must pass through", odd, got)
		}
	}
	if got := longTurnSummary(`{"steps":400}`); got != "400 steps so far" {
		t.Errorf("a check-in without a model = %q", got)
	}
}

// Every prompt carries its own number, so one run's earlier timer cannot
// resolve a later prompt on the same run.
func TestATimerOnlyResolvesThePromptItWasArmedFor(t *testing.T) {
	a := NewConfirmationModel("run-1", "run_shell_command", "ls", "").WithLiveChannel("cid-A", "")
	b := NewConfirmationModel("run-1", "run_shell_command", "pytest", "").WithLiveChannel("cid-B", "")
	if a.Seq() == 0 || a.Seq() == b.Seq() {
		t.Fatalf("prompt numbers must be non-zero and distinct: a=%d b=%d", a.Seq(), b.Seq())
	}

	updated, cmd := b.ResolveTimeout(a.ExpiryMsg())
	if cmd != nil || !updated.Pending() {
		t.Fatal("A's timer resolved B")
	}
	if cmd := b.TimeoutCmd(); cmd == nil {
		t.Fatal("B has no timer of its own")
	}
	updated, cmd = b.ResolveTimeout(b.ExpiryMsg())
	if cmd == nil || updated.State() != ConfirmationTimedOut {
		t.Fatal("B's own timer did not time B out")
	}
	if msg := cmd().(ConfirmationDecidedMsg); msg.Seq != b.Seq() || msg.ConfirmID != "cid-B" {
		t.Errorf("decision = %+v, want it to name B", msg)
	}
}

// --- a prompt that must be read whole --------------------------------------

func longMail(lines int) string {
	rows := make([]string, 0, lines)
	for i := 1; i <= lines; i++ {
		rows = append(rows, "line-"+strconv.Itoa(i)+"-end")
	}
	return "To: a@b.co\n\n" + strings.Join(rows, "\n")
}

func pressKey(m ConfirmationModel, key string) ConfirmationModel {
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(key)}
	switch key {
	case "down":
		msg = tea.KeyMsg{Type: tea.KeyDown}
	case "up":
		msg = tea.KeyMsg{Type: tea.KeyUp}
	case "pgdown":
		msg = tea.KeyMsg{Type: tea.KeyPgDown}
	}
	updated, _ := m.Update(msg)
	return updated
}

func TestSkillRewriteRequiresReadingTheEntireReplacement(t *testing.T) {
	summary := "Replace the entire section from " + strings.Repeat("old instruction ", 100) +
		" to " + strings.Repeat("new instruction ", 100) + "final-step"
	m := NewConfirmationModel("r", "review_skill_suggestion", summary, "")
	m.SetWidth(60)
	m.SetMaxRows(12)
	m = pressKey(m, "y")
	if !m.Pending() || !m.unread() {
		t.Fatal("approved a skill rewrite with unread instructions")
	}
	for i := 0; i < 100 && m.unread(); i++ {
		m = pressKey(m, "pgdown")
	}
	if !strings.Contains(m.View(), "final-step") || pressKey(m, "y").Pending() {
		t.Fatal("could not read and approve the complete replacement")
	}
}

func TestConnectorQuestionShowsTheLastActionBeforeApproval(t *testing.T) {
	question := strings.Repeat("Read the window\n", 19) + "20. Submit the report"
	m := NewConfirmationModel("r", "connector_question", question, "").WithLiveChannel("c", "")
	m.SetMaxRows(12)
	if strings.Contains(m.View(), "20. Submit") || !pressKey(m, "y").Pending() {
		t.Fatal("approved a connector request before its last action was visible")
	}
	if pressKey(m, "n").Pending() {
		t.Fatal("could not decline immediately")
	}
	for i := 0; i < 20 && m.unread(); i++ {
		m = pressKey(m, "pgdown")
	}
	if !strings.Contains(m.View(), "20. Submit") || pressKey(m, "y").Pending() {
		t.Fatal("could not approve after reading the last action")
	}
}

func TestNarrowConnectorQuestionKeepsSpacesAndWrapsAnUnbrokenValue(t *testing.T) {
	value := "A    B " + strings.Repeat("x", 600)
	m := NewConfirmationModel("r", "connector_question", value+"\n20. Save changes", "").WithLiveChannel("c", "")
	m.SetWidth(40)
	m.SetMaxRows(12)
	shown := func() string { return ansi.Strip(m.View()) }
	if !strings.Contains(shown(), "A    B") || strings.Contains(shown(), "20. Save") {
		t.Fatal("the first page must preserve the value without fitting the final action")
	}
	lines := m.textLines()
	if strings.Join(lines, "") != value+"20. Save changes" {
		t.Fatal("reflowing the approval changed the text")
	}
	for _, line := range lines {
		if lipgloss.Width(line) > m.innerWidth() {
			t.Fatal("the read counter treats a clipped value as one visible line")
		}
	}
	for i := 0; i < len(lines) && !strings.Contains(shown(), "20. Save"); i++ {
		if !pressKey(m, "y").Pending() {
			t.Fatal("approved before showing the last step")
		}
		m = pressKey(m, "pgdown")
	}
	if !strings.Contains(shown(), "20. Save") || pressKey(m, "y").Pending() {
		t.Fatal("a fully visible approval could not be accepted")
	}
}

func TestLongEmailCannotBeApprovedUntilAllOfItWasShown(t *testing.T) {
	m := NewConfirmationModel("r", "send_now", longMail(40), "").WithLiveChannel("c", "")
	m.SetMaxRows(10)
	shown := map[string]bool{}
	collect := func() {
		for _, line := range strings.Split(m.View(), "\n") {
			shown[strings.TrimSpace(line)] = true
		}
	}
	collect()
	if m = pressKey(m, "y"); !m.Pending() {
		t.Fatal("y approved a mail whose end was never on screen")
	}
	if strings.Contains(m.View(), "once") {
		t.Error("the prompt offers y before it works")
	}
	for guard := 0; m.unread() && guard < 100; guard++ {
		m = pressKey(m, "down")
		if h := lipgloss.Height(m.View()); h > 10 {
			t.Fatalf("view is %d rows, over the 10 it was given", h)
		}
		collect()
		if m.unread() {
			if m = pressKey(m, "y"); !m.Pending() {
				t.Fatal("y approved before the last line was shown")
			}
		}
	}
	for i := 1; i <= 40; i++ {
		if want := "line-" + strconv.Itoa(i) + "-end"; !shown[want] {
			t.Errorf("%s was never on screen", want)
		}
	}
	if !strings.Contains(m.View(), "once") {
		t.Error("y is not offered once everything was read")
	}
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v after reading it all, want Approved", m.State())
	}
}

func TestPagingShowsEveryLineWithNoGap(t *testing.T) {
	m := NewConfirmationModel("r", "forward_message", longMail(60), "")
	m.SetMaxRows(9)
	shown := strings.Builder{}
	shown.WriteString(m.View())
	for guard := 0; m.unread() && guard < 100; guard++ {
		m = pressKey(m, "pgdown")
		shown.WriteString(m.View())
	}
	for i := 1; i <= 60; i++ {
		if want := "line-" + strconv.Itoa(i) + "-end"; !strings.Contains(shown.String(), want) {
			t.Errorf("paging skipped %s", want)
		}
	}
}

func TestDenyWorksWhileUnread(t *testing.T) {
	m := NewConfirmationModel("r", "send_now", longMail(40), "")
	m.SetMaxRows(8)
	if m = pressKey(m, "n"); m.State() != ConfirmationDenied {
		t.Fatalf("state = %v, want Denied", m.State())
	}
}

func TestMailThatFitsApprovesAtOnce(t *testing.T) {
	m := NewConfirmationModel("r", "send_now", longMail(2), "")
	m.SetMaxRows(30)
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v, want Approved", m.State())
	}
}

func TestLongCommandScrollsSoAllOfItCanBeRead(t *testing.T) {
	m := NewConfirmationModel("r", "run_shell_command", longMail(45), "").WithLiveChannel("c", "")
	m.SetWidth(130)
	m.SetMaxRows(12)
	shown := strings.Builder{}
	for guard := 0; guard < 100; guard++ {
		view := m.View()
		if h := lipgloss.Height(view); h > 12 {
			t.Fatalf("view is %d rows, over the 12 it was given", h)
		}
		for _, want := range []string{"once", "deny"} {
			if !strings.Contains(view, want) {
				t.Fatalf("the %q key is off screen:\n%s", want, view)
			}
		}
		shown.WriteString(view)
		if strings.Contains(view, "line-45-end") {
			break
		}
		m = pressKey(m, "pgdown")
	}
	for i := 1; i <= 45; i++ {
		if want := "line-" + strconv.Itoa(i) + "-end"; !strings.Contains(shown.String(), want) {
			t.Errorf("%s could not be scrolled into view", want)
		}
	}
	if !strings.Contains(NewConfirmationModelRows(t, 12).View(), "lines 1-") {
		t.Error("the card does not say how much of the command is showing")
	}
}

// NewConfirmationModelRows is a 45-line command prompt given rows rows.
func NewConfirmationModelRows(t *testing.T, rows int) ConfirmationModel {
	t.Helper()
	m := NewConfirmationModel("r", "run_shell_command", longMail(45), "")
	m.SetWidth(130)
	m.SetMaxRows(rows)
	return m
}

func TestLongCommandCanBeAnsweredWithoutScrolling(t *testing.T) {
	m := NewConfirmationModelRows(t, 8)
	if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
		t.Fatalf("state = %v, want Approved", m.State())
	}
}

func TestLongDestructiveCommandKeepsItsWarningWhileScrolling(t *testing.T) {
	full := NewConfirmationModel("r", "delete_file", longMail(45), "")
	full.SetWidth(130)
	warning := destructiveWarning("delete_file", false)
	if !strings.Contains(full.View(), warning) {
		t.Skipf("delete_file shows no warning to keep: %q", warning)
	}
	full.SetMaxRows(12)
	if !strings.Contains(full.View(), warning) {
		t.Errorf("the warning is gone from the scrolling card:\n%s", full.View())
	}
}

func TestResizingMakesTheMailBeReadAgain(t *testing.T) {
	m := NewConfirmationModel("r", "send_now", longMail(40), "")
	m.SetMaxRows(8)
	for guard := 0; m.unread() && guard < 100; guard++ {
		m = pressKey(m, "down")
	}
	m.SetWidth(50)
	if !m.unread() {
		t.Fatal("rewrapped text counted as already read")
	}
}

func TestTerminalTooShortForAnyTextNeverApproves(t *testing.T) {
	m := NewConfirmationModel("r", "send_now", longMail(40), "")
	m.SetMaxRows(1)
	if m = pressKey(m, "y"); !m.Pending() {
		t.Fatal("y approved with no room to show any of the mail")
	}
	if !strings.Contains(m.View(), "deny") {
		t.Error("the deny key is off screen")
	}
}

func TestWindowFitsEverySize(t *testing.T) {
	for width := 24; width <= 100; width += 19 {
		for rows := 1; rows <= 20; rows++ {
			m := NewConfirmationModel("r", "reply_to_message", longMail(50), "")
			m.SetWidth(width)
			m.SetMaxRows(rows)
			if h := lipgloss.Height(m.View()); h > rows && rows >= 3 {
				t.Errorf("width %d rows %d: view is %d rows", width, rows, h)
			}
		}
	}
}

func TestTheFlagshipSkillsMailPromptsMustBeReadToTheEnd(t *testing.T) {
	for _, action := range []string{
		"send-email/send_now",
		"send-email/send_draft",
		"send-email/reply_to_message",
		"send-email/forward_message",
		"send-email/discard_draft",
		"send-email/update_draft",
	} {
		if strings.HasPrefix(ActionTitle(action), "Allow ") {
			t.Errorf("%s has no plain-language title", action)
		}
		if _, ok := confirmationRiskTiers[action]; !ok {
			t.Errorf("%s has no risk tier", action)
		}
		m := NewConfirmationModel("r", action, longMail(40), "").WithLiveChannel("c", "")
		m.SetMaxRows(10)
		if m = pressKey(m, "y"); !m.Pending() {
			t.Fatalf("%s: y approved a mail whose end was never on screen", action)
		}
		for guard := 0; m.unread() && guard < 100; guard++ {
			m = pressKey(m, "pgdown")
		}
		if m = pressKey(m, "y"); m.State() != ConfirmationApproved {
			t.Fatalf("%s: state = %v after reading it all, want Approved", action, m.State())
		}
	}
}

func TestCalendarApprovalNamesTheAccountUnderTheTitle(t *testing.T) {
	summary := `{
  "calendar_account": "jane.work@example.com",
  "end": "2030-01-10T11:00:00",
  "start": "2030-01-10T10:00:00",
  "title": "Planning"
}`
	m := NewConfirmationModel("r1", "calendar/create_calendar_event", summary, "")
	lines := strings.Split(ansi.Strip(m.View()), "\n")
	title := -1
	for i, l := range lines {
		if strings.Contains(l, ActionTitle("calendar/create_calendar_event")) {
			title = i
			break
		}
	}
	if title < 0 || title+1 >= len(lines) || !strings.Contains(lines[title+1], "Calendar: jane.work@example.com") {
		t.Fatalf("the account must sit right under the title, where clipping keeps it:\n%s", strings.Join(lines, "\n"))
	}
	for _, other := range []string{`{"command": "ls"}`, "Send this email to jane@example.com", ""} {
		if strings.Contains(ansi.Strip(NewConfirmationModel("r2", "x", other, "").View()), "Calendar:") {
			t.Errorf("no calendar line without a calendar_account: %q", other)
		}
	}
}

func TestAHighlightedDesktopGrantKeepsTheScopeAndDenialTogether(t *testing.T) {
	m := NewConfirmationModel("run", "pc_app", "x", "").WithLiveChannel("cid", "desktop app control in this chat")
	m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	hint := stripANSI(m.styledKeyHint())
	if !strings.Contains(hint, "always allow in this chat") || !strings.Contains(strings.Join(strings.Fields(hint), " "), "n/esc deny") || len([]rune(hint)) > 100 {
		t.Errorf("unexpected desktop hint %q", hint)
	}
}

// A highlighted answer says so in words, and Enter is what confirms it.
func TestAHighlightedChoiceIsMarkedAndNeedsEnter(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "x", "").
		WithLiveChannel("cid-1", "gh issue list")
	if strings.Contains(stripANSI(m.View()), "enter to confirm") {
		t.Fatal("nothing is highlighted on a fresh prompt")
	}
	if _, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter}); cmd != nil {
		t.Fatal("Enter answered a prompt with nothing highlighted")
	}

	m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	view := stripANSI(m.View())
	if !strings.Contains(view, "▸ a always: gh issue list (this session) — enter to confirm") {
		t.Errorf("the highlighted choice is not marked:\n%s", view)
	}

	m.ClearChoice()
	if m.Chosen() || strings.Contains(stripANSI(m.View()), "enter to confirm") {
		t.Error("ClearChoice left the highlight up")
	}
}

// Tab walks every answer on offer, in the order shown, and wraps.
func TestTabWalksTheChoices(t *testing.T) {
	tab := tea.KeyMsg{Type: tea.KeyTab}
	enter := tea.KeyMsg{Type: tea.KeyEnter}

	scoped := NewConfirmationModel("r", "run_shell_command", "x", "").WithLiveChannel("c", "pwd")
	folder := NewConfirmationModel("r", "file_write", "x", "").WithLiveChannel("c", "new files in /out").WithChangesScope("changes to files in /out")
	unscoped := NewConfirmationModel("r", "run_shell_command", "x", "")
	for _, tc := range []struct {
		name string
		m    ConfirmationModel
		want []ConfirmState
	}{
		{"scoped", scoped, []ConfirmState{ConfirmationApproved, ConfirmationAlways, ConfirmationDenied, ConfirmationApproved}},
		{"folder", folder, []ConfirmState{ConfirmationApproved, ConfirmationAlways, ConfirmationDenied, ConfirmationAlwaysChanges, ConfirmationApproved}},
		{"unscoped", unscoped, []ConfirmState{ConfirmationApproved, ConfirmationDenied, ConfirmationApproved}},
	} {
		m := tc.m
		for i, want := range tc.want {
			m, _ = m.Update(tab)
			decided, cmd := m.Update(enter)
			if cmd == nil || decided.State() != want {
				t.Errorf("%s: tab %d then Enter -> %v, want %v", tc.name, i+1, decided.State(), want)
			}
		}
	}
}

func TestFolderGrantIsNeverConfirmedWhenItsLabelIsHidden(t *testing.T) {
	m := NewConfirmationModel("r", "file_write", "new file /out/a.txt", "").
		WithLiveChannel("c", "new files in /out").WithChangesScope("changes to files in /out")
	m, _ = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("c")})
	if !m.Chosen() {
		t.Fatal("c did not select a visible grant")
	}
	m.SetWidth(32)
	m.SetMaxRows(5)
	if m.OffersGrant("c") || strings.Contains(stripANSI(m.View()), "c always") {
		t.Errorf("screen too small to show the grant:\n%s", m.View())
	}
	if _, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter}); cmd != nil {
		t.Fatal("after a resize Enter confirmed a hidden folder grant")
	}
	_, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if msg := cmd().(ConfirmationDecidedMsg); msg.Approved || msg.Always || msg.AlwaysChanges {
		t.Fatal("Esc must deny even when a folder grant was highlighted")
	}
}

// A re-run of a declined call says so on the card (#9855). The terminal gets
// the same permission card as the Agent UI, and its reader used to be told
// "you declined X earlier" by the question card; the card must not be quieter
// than what it replaced.
func TestRerunQuestionIsShownOnTheCard(t *testing.T) {
	question := "You declined `git fetch origin` earlier in this request.\n\n" +
		"git fetch origin main\n\n" +
		"I stopped instead of running it. Allow it once?"
	m := NewConfirmationModel("run-1", "run_shell_command", "git fetch origin main", "").
		WithLiveChannel("cid-1", "").
		WithRerunQuestion(question)

	view := stripANSI(m.View())
	for _, want := range []string{"You declined `git fetch origin` earlier", "I stopped instead of running it."} {
		if !strings.Contains(view, want) {
			t.Errorf("card does not say %q:\n%s", want, view)
		}
	}
	// The command is the card's own line already; repeating it in the question
	// would show it twice.
	if strings.Count(view, "git fetch origin main") != 1 {
		t.Errorf("command shown %d times, want once:\n%s", strings.Count(view, "git fetch origin main"), view)
	}
	// What was declined and what is asked stay two paragraphs, as the agent
	// wrote them: run together they read as one long sentence. The card pads
	// every line to its width, so the blank line is whitespace, not empty.
	lines := strings.Split(view, "\n")
	first := -1
	for i, l := range lines {
		if strings.Contains(l, "earlier in this request.") {
			first = i
		}
	}
	if first == -1 || first+1 >= len(lines) || strings.TrimSpace(lines[first+1]) != "" {
		t.Errorf("the two paragraphs are not separated by a blank line:\n%s", view)
	}
}

// A call too long for the screen scrolls, and must still open with why it is unusual.
func TestAScrollingCardStillSaysWhatTheUserDeclined(t *testing.T) {
	long := strings.Repeat("echo one more line\n", 60)
	m := NewConfirmationModel("run-1", "run_shell_command", long, "").
		WithLiveChannel("cid-1", "").
		WithRerunQuestion("You declined `git fetch origin` earlier in this request.\n\n" + long + "\n\nAllow it once?")
	m.SetMaxRows(20)
	if !m.scrolls() {
		t.Fatal("the card should scroll")
	}
	if view := stripANSI(m.View()); !strings.Contains(view, "You declined `git fetch origin` earlier") {
		t.Errorf("the scrolling card hides that this was declined:\n%s", view)
	}

	calendar := NewConfirmationModel("run-2", "create_event", `{"calendar_account":"jane.work@example.com","notes":"`+strings.Repeat("a long note ", 200)+`"}`, "").
		WithLiveChannel("cid-2", "")
	calendar.SetMaxRows(20)
	if view := stripANSI(calendar.View()); !strings.Contains(view, "Calendar: jane.work@example.com") {
		t.Errorf("the scrolling card hides whose calendar it changes:\n%s", view)
	}
}

// A re-run is allowed once or not at all. The agent sends no scope for it, and
// the card must not offer "always" even if a scope arrived by mistake.
func TestRerunNeverOffersAlways(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "git fetch origin main", "").
		WithLiveChannel("cid-1", "git fetch").
		WithRerunQuestion("You declined `git fetch origin` earlier. Allow it once?")

	view := stripANSI(m.View())
	if strings.Contains(view, "always") {
		t.Errorf("always offered on a re-run:\n%s", view)
	}
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("a")})
	if cmd != nil || !updated.Pending() {
		t.Error("'a' must be inert on a re-run")
	}
}

// An ordinary prompt is untouched: no question, nothing to say.
func TestAnOrdinaryPromptHasNoRerunLine(t *testing.T) {
	m := NewConfirmationModel("run-1", "run_shell_command", "ls", "").
		WithLiveChannel("cid-1", "ls")

	view := stripANSI(m.View())
	if strings.Contains(view, "declined") || strings.Contains(view, "Allow it once?") {
		t.Errorf("an ordinary prompt speaks of a re-run:\n%s", view)
	}
}

func TestComputerConnectorActionTitles(t *testing.T) {
	for action, title := range map[string]string{
		"mcp_gaia-computer_pc_batch": "Run these desktop steps?",
		"mcp_gaia-computer_pc_set":   "Allow this desktop change?",
		"mcp_other_pc_batch":         "Use this connector tool?",
	} {
		if got := ActionTitle(action); got != title {
			t.Errorf("%s: got %q, want %q", action, got, title)
		}
	}
}
