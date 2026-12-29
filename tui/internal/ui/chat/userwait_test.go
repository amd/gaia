package chat

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/components"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/muesli/termenv"
)

func TestTurnDurationRunsThroughTheFinalEvent(t *testing.T) {
	for _, tail := range []time.Duration{0, 3 * time.Second} {
		t.Run(tail.String(), func(t *testing.T) {
			m, now := frameChat(t, 100, 24)
			startTurn(m, *now, "Read my inbox")
			at(t, m, now, 5*time.Second, say("All caught up."))
			// Older agents measure elapsed when the answer is ready, before saving it.
			at(t, m, now, tail, event.CanonicalFinalEvent{
				Type: "final", Answer: "All caught up.", Usage: []byte(`{"elapsed":5}`),
			})
			want := 5*time.Second + tail
			last := m.messages[len(m.messages)-1]
			if last.Duration != want || m.recapLine(&last) != humanDuration(want) {
				t.Errorf("answer took %v, recap %q, want %v", last.Duration, m.recapLine(&last), want)
			}
		})
	}
}

// An answer's timing leaves out the time a permission prompt sat waiting on the
// user, so their pause is not reported as the agent being slow.
func TestTurnElapsedExcludesTimeWaitingOnTheUser(t *testing.T) {
	m := newTestChat(t)
	start := time.Now()
	m.queryStart = start

	cm := components.NewConfirmationModel("run", "write_file", "Write?", "")
	m.confirmation = &cm
	m.trackUserWait(start.Add(2 * time.Second))
	if got := m.turnElapsed(start.Add(60 * time.Second)); got != 2*time.Second {
		t.Fatalf("while the prompt is open, want 2s, got %v", got)
	}

	m.confirmation = nil
	m.trackUserWait(start.Add(100 * time.Second))
	if got := m.turnElapsed(start.Add(105 * time.Second)); got != 7*time.Second {
		t.Fatalf("after approval, want 7s, got %v", got)
	}
}

// The wait ends when the user answers, not when the answered prompt is cleared.
func TestAnAnsweredPromptStopsTheWaitClock(t *testing.T) {
	m := newTestChat(t)
	start := time.Now()
	m.queryStart = start
	cm := components.NewConfirmationModel("run", "write_file", "Write?", "")
	m.confirmation = &cm
	m.trackUserWait(start)
	answered, _ := cm.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y")})
	m.confirmation = &answered
	m.trackUserWait(start.Add(10 * time.Second))
	if got := m.turnElapsed(start.Add(15 * time.Second)); got != 5*time.Second {
		t.Fatalf("want 5s of agent time after the answer, got %v", got)
	}
}

// A prompt clipped to fit a short terminal says how much of it is off-screen,
// so a long edit cannot pass for the whole edit.
func TestAClippedPromptSaysHowManyLinesItHid(t *testing.T) {
	view := strings.Join([]string{"title", "a", "b", "c", "d", "e", "keys" + strings.Repeat(" ", 72)}, "\n")
	got := strings.Split(clipConfirmation(view, 4), "\n")
	if len(got) != 4 || got[0] != "title" || got[1] != "a" || !strings.HasPrefix(got[3], "keys") {
		t.Fatalf("want head, notice, keys; got %q", got)
	}
	if !strings.Contains(got[2], "4 more lines hidden") {
		t.Errorf("the clip does not say what it hid: %q", got[2])
	}
}

// The ledger's active time matches the answer's footnote, not the wall clock.
func TestTheSessionLedgerExcludesTheUsersWait(t *testing.T) {
	m := newTestChat(t)
	m.queryStart = time.Now().Add(-time.Minute)
	m.userWait = 50 * time.Second
	m.cost = sessionCost{}
	m.streaming = true
	m, _, _ = m.handleCanonicalEvent(event.CanonicalFinalEvent{Type: event.CanonicalTypeFinal, Answer: "done"})
	if len(m.cost.turns) != 1 {
		t.Fatalf("want one ledger entry, got %d", len(m.cost.turns))
	}
	if d := m.cost.turns[0].duration; d > 20*time.Second {
		t.Errorf("ledger billed %v; the 50s wait should not be in it", d)
	}
}

// The slash palette's filter line draws the same block cursor as the composer,
// so a driver reading `cursors` sees it; a "▏" glyph was invisible to it.
func TestPaletteQueryDrawsABlockCursor(t *testing.T) {
	prev := lipgloss.ColorProfile()
	lipgloss.SetColorProfile(termenv.TrueColor)
	t.Cleanup(func() { lipgloss.SetColorProfile(prev) })
	lines := paletteBodyLines("/mo", nil, 0, 40)
	if strings.Contains(lines[2], "▏") {
		t.Errorf("filter line still draws a ▏ glyph: %q", lines[2])
	}
	if cells := control.CursorCells(strings.Join(lines, "\n")); len(cells) != 1 {
		t.Fatalf("want exactly one cursor cell in the palette, got %d: %+v", len(cells), cells)
	}
}

// Through the chat view, on a short terminal: arrows reach the prompt, nothing
// clips it, and y does nothing until the mail's last line has been on screen.
func TestALongEmailInTheChatViewMustBeReadBeforeYApproves(t *testing.T) {
	m := newTestChat(t)
	m.width, m.height = 80, 16
	var body strings.Builder
	for i := 0; i < 60; i++ {
		fmt.Fprintf(&body, "line-%d\n", i)
	}
	body.WriteString("LAST-LINE")
	cm := components.NewConfirmationModel("r", "send_now", body.String(), "").WithLiveChannel("c", "")
	m.confirmation = &cm
	m.resize()
	m.updateViewport()

	press := func(msg tea.KeyMsg) {
		t.Helper()
		next, _ := m.Update(msg)
		m = next.(ChatModel)
	}
	// y the way a person presses it: the letter, then its hold running out.
	answer := func() {
		t.Helper()
		next, cmd := answerKey(t, m, "y")
		m = next.(ChatModel)
		if cmd != nil {
			next, _ = m.Update(cmd())
			m = next.(ChatModel)
		}
	}
	answer()
	if !m.confirmation.Pending() {
		t.Fatal("y approved a mail nobody could have read")
	}
	if strings.Contains(m.View(), "more lines hidden") {
		t.Error("the mail was clipped rather than scrolled")
	}
	for i := 0; i < 80 && !strings.Contains(m.View(), "LAST-LINE"); i++ {
		press(tea.KeyMsg{Type: tea.KeyDown})
	}
	if !strings.Contains(m.View(), "LAST-LINE") {
		t.Fatal("arrow keys never reached the end of the mail")
	}
	answer()
	if m.confirmation != nil && m.confirmation.Pending() {
		t.Fatal("y did not approve once everything was read")
	}
}

func TestDesktopActionTimingExcludesApprovalAcrossGroupedCalls(t *testing.T) {
	m := newTestChat(t)
	start := time.Now()
	m.queryStart = start
	at := func(seconds int) time.Time { return start.Add(time.Duration(seconds) * time.Second) }
	first := ActivityItem{Tool: "pc_app", At: m.workTime(at(1))}
	cm := components.NewConfirmationModel("run", "pc_app", "Allow desktop control?", "")
	m.confirmation = &cm
	m.trackUserWait(at(2))
	if got := m.workTime(at(40)); !got.Equal(at(2)) {
		t.Fatalf("action clock advanced during approval: %v", got)
	}
	m.confirmation = nil
	m.trackUserWait(at(62))
	first.End = m.workTime(at(64))
	second := ActivityItem{Tool: "pc_app", At: m.workTime(at(65)), End: m.workTime(at(67))}
	if got := timing(first, true); !strings.Contains(got, "3.0s") {
		t.Fatalf("expanded call included user wait: %q", got)
	}
	group := workEntry{items: []ActivityItem{first, second}}
	if got := entryElapsed(group); got != 6*time.Second || got > m.turnElapsed(at(67)) {
		t.Fatalf("group took %v, want 6 seconds of active time", got)
	}
}
