// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package sessions

import (
	"encoding/json"
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"github.com/muesli/termenv"

	"github.com/amd/gaia/tui/internal/sessionstore"
)

// go test ./internal/ui/sessions -update rewrites testdata/frames/*.txt.
var update = flag.Bool("update", false, "rewrite golden frames under testdata/frames")

var epoch = time.Date(2026, 10, 15, 14, 0, 0, 0, time.UTC)

type idx struct {
	id, title, kind, status string
	ago                     time.Duration
	pid, turns              int
	// parent makes the row a session another one started; born orders
	// siblings (how long ago it was created).
	parent string
	born   time.Duration
	group  string
	pinned bool
}

func seed(t *testing.T, rows ...idx) string {
	t.Helper()
	dir := t.TempDir()
	for _, r := range rows {
		kind := r.kind
		if kind == "" {
			kind = sessionstore.KindChat
		}
		updated := float64(epoch.Add(-r.ago).UnixNano()) / 1e9
		fields := map[string]any{
			"version": 1, "id": r.id, "title": r.title, "kind": kind, "status": r.status,
			"created_at": updated, "updated_at": updated, "pid": r.pid, "turns": r.turns,
		}
		// Rows with no parent keep the layout written before child sessions.
		if r.parent != "" {
			fields["parent"], fields["title_custom"] = r.parent, true
			fields["created_at"] = float64(epoch.Add(-r.born).UnixNano()) / 1e9
		}
		// Rows that are not filed keep the layout written before groups and pins.
		if r.group != "" || r.pinned {
			fields["group"], fields["pinned"] = r.group, r.pinned
		}
		raw, _ := json.Marshal(fields)
		if err := os.WriteFile(filepath.Join(dir, r.id+".json"), raw, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

// liveTUI and liveOther are the pids the open sessions were written by.
const (
	liveTUI   = 100
	liveOther = 200
)

// openIDs are the sessions an agent holds in these frames.
var openIDs = map[string]bool{"aaaa0002": true, "aaaa0003": true, "aaaa0007": true}

func held(lock string) (bool, error) {
	return openIDs[strings.TrimSuffix(filepath.Base(lock), ".lock")], nil
}

func standard(t *testing.T) string {
	return seed(t,
		idx{id: "aaaa0001", title: "Summarise the Q3 board pack into five bullets", status: "done", ago: 3 * time.Hour, turns: 4},
		idx{id: "aaaa0002", title: "Clean up ~/Downloads and archive old installers", status: "waiting", ago: 12 * time.Minute, pid: liveOther, turns: 2},
		idx{id: "aaaa0003", title: "Draft the release notes for v0.25.0", status: "running", ago: 30 * time.Second, pid: liveTUI, turns: 1},
		idx{id: "aaaa0004", title: "Find every contract that renews in November", status: "waiting", ago: 2 * 24 * time.Hour, pid: 999, turns: 3},
		idx{id: "aaaa0005", title: "Triage my inbox", status: "failed", ago: 26 * time.Hour, turns: 1},
		idx{id: "aaaa0006", title: "Nightly eval: rag_quality", kind: "eval", status: "done", ago: time.Hour, turns: 9},
		idx{id: "aaaa0007", title: "Morning briefing", kind: "scheduled", status: "waiting", ago: 5 * time.Minute, pid: liveOther, turns: 1},
	)
}

func panel(t *testing.T, dir, current string, all bool, w, h int) Model {
	t.Helper()
	m := New(dir, current, all, held, w, h).WithClock(func() time.Time { return epoch })
	return send(t, m, m.Init()())
}

func send(t *testing.T, m Model, msg tea.Msg) Model {
	t.Helper()
	next, _ := m.Update(msg)
	return next.(Model)
}

func key(s string) tea.KeyMsg {
	switch s {
	case "down":
		return tea.KeyMsg{Type: tea.KeyDown}
	case "enter":
		return tea.KeyMsg{Type: tea.KeyEnter}
	case "esc":
		return tea.KeyMsg{Type: tea.KeyEsc}
	}
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)}
}

func plain(view string) string {
	rows := strings.Split(ansi.Strip(view), "\n")
	for i, r := range rows {
		rows[i] = strings.TrimRight(r, " ")
	}
	return strings.Join(rows, "\n") + "\n"
}

func golden(t *testing.T, name, got string) {
	t.Helper()
	path := filepath.Join("testdata", "frames", name+".txt")
	if *update {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(got), 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("no golden frame %s (run with -update): %v\n%s", path, err, got)
	}
	if w := strings.ReplaceAll(string(want), "\r\n", "\n"); w != got {
		t.Errorf("frame %s changed.\n--- want\n%s\n--- got\n%s", name, w, got)
	}
}

func withProfile(t *testing.T, p termenv.Profile) {
	t.Helper()
	prev := lipgloss.ColorProfile()
	lipgloss.SetColorProfile(p)
	t.Cleanup(func() { lipgloss.SetColorProfile(prev) })
}

func TestFrameSessionList(t *testing.T) {
	m := panel(t, standard(t), "aaaa0003", false, 100, 24)
	golden(t, "list-100", plain(m.View()))
}

func TestFrameSessionListAt40Columns(t *testing.T) {
	m := panel(t, standard(t), "aaaa0003", false, 40, 30)
	got := plain(m.View())
	for i, row := range strings.Split(got, "\n") {
		if w := ansi.StringWidth(row); w > 40 {
			t.Errorf("row %d is %d columns wide: %q", i, w, row)
		}
	}
	golden(t, "list-40", got)
}

func TestFrameSessionListAllKinds(t *testing.T) {
	m := panel(t, standard(t), "aaaa0003", true, 100, 24)
	golden(t, "list-all-kinds", plain(m.View()))
}

func TestFrameEmpty(t *testing.T) {
	golden(t, "empty", plain(panel(t, seed(t), "", false, 80, 20).View()))
}

func TestADamagedIndexIsShownNotSkipped(t *testing.T) {
	dir := seed(t, idx{id: "aaaa0001", title: "Kept", status: "done", turns: 1})
	if err := os.WriteFile(filepath.Join(dir, "bbbb0001.json"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	got := strings.Join(strings.Fields(plain(panel(t, dir, "", false, 400, 20).View())), " ")
	for _, want := range []string{"Kept", "bbbb0001.json is not valid JSON", "delete it"} {
		if !strings.Contains(got, want) {
			t.Errorf("panel lacks %q:\n%s", want, got)
		}
	}
}

// Under NO_COLOR every status still reads in words, and nothing but text is drawn.
func TestFrameSessionListNoColor(t *testing.T) {
	withProfile(t, termenv.Ascii)
	m := panel(t, standard(t), "aaaa0003", false, 100, 24)
	raw := m.View()
	if strings.Contains(raw, "\x1b") {
		t.Fatalf("NO_COLOR frame carries escape codes: %q", raw)
	}
	golden(t, "list-no-color", plain(raw))
	for _, want := range []string{"waiting on you", "running", "done", "failed", "stopped mid-turn"} {
		if !strings.Contains(raw, want) {
			t.Errorf("NO_COLOR frame lacks %q", want)
		}
	}
}

func TestColourOnlyRepeatsTheWords(t *testing.T) {
	withProfile(t, termenv.TrueColor)
	coloured := panel(t, standard(t), "aaaa0003", false, 100, 24).View()
	if !strings.Contains(coloured, "\x1b[") {
		t.Fatal("expected colour in a TrueColor frame")
	}
	lipgloss.SetColorProfile(termenv.Ascii)
	bare := panel(t, standard(t), "aaaa0003", false, 100, 24).View()
	if plain(coloured) != plain(bare) {
		t.Fatalf("colour changed the text:\n%s\n---\n%s", plain(coloured), plain(bare))
	}
}

func TestWaitingOnYouIsListedFirst(t *testing.T) {
	m := panel(t, standard(t), "", false, 100, 24)
	first := m.listing.Sessions[0]
	if first.Status != sessionstore.StatusWaiting || first.ID != "aaaa0002" {
		t.Fatalf("first row = %+v", first)
	}
}

func TestEnterReopensTheSelectedSession(t *testing.T) {
	m := panel(t, standard(t), "", false, 100, 24)
	m = send(t, m, key("down"))
	_, cmd := m.Update(key("enter"))
	got, ok := cmd().(SelectedMsg)
	if !ok || got.Session.ID != m.listing.Sessions[1].ID {
		t.Fatalf("enter sent %#v", cmd())
	}
}

func TestEscClosesWithoutPicking(t *testing.T) {
	m := panel(t, standard(t), "", false, 100, 24)
	_, cmd := m.Update(key("esc"))
	if _, ok := cmd().(ClosedMsg); !ok {
		t.Fatalf("esc sent %#v", cmd())
	}
}

func TestAShowsEveryKindAndBack(t *testing.T) {
	m := panel(t, standard(t), "", false, 100, 24)
	hidden := len(m.listing.Sessions)
	next, cmd := m.Update(key("a"))
	m = send(t, next.(Model), cmd())
	if len(m.listing.Sessions) != hidden+2 {
		t.Fatalf("all kinds listed %d, want %d", len(m.listing.Sessions), hidden+2)
	}
	next, cmd = m.Update(key("a"))
	m = send(t, next.(Model), cmd())
	if len(m.listing.Sessions) != hidden {
		t.Fatalf("back to chats listed %d", len(m.listing.Sessions))
	}
}

func TestEnterDoesNothingWhileLoading(t *testing.T) {
	m := New(standard(t), "", false, held, 100, 24)
	if _, cmd := m.Update(key("enter")); cmd != nil {
		t.Fatal("enter while loading picked something")
	}
}

func TestAStaleLoadIsDropped(t *testing.T) {
	m := panel(t, standard(t), "", false, 100, 24)
	stale := loadedMsg{gen: m.gen - 1}
	if got := send(t, m, stale); len(got.listing.Sessions) != len(m.listing.Sessions) {
		t.Fatal("a superseded load replaced the list")
	}
}

// Stopping a turn throws work away, so only an explicit s or y does it: an
// enter pressed twice, or an arrow key, must leave the question up.
func TestOnlyAnExplicitKeyStopsTheTurn(t *testing.T) {
	s := sessionstore.Session{ID: "abcdef01", Title: "Plan the offsite"}
	for _, k := range []tea.KeyMsg{
		{Type: tea.KeyEnter}, {Type: tea.KeyDown}, {Type: tea.KeyRunes, Runes: []rune("a")},
	} {
		m := New(t.TempDir(), "", false, nil, 80, 24).AskStopTurn(s)
		next, cmd := m.Update(k)
		if cmd != nil || !next.(Model).Asking() {
			t.Fatalf("%q answered the stop question", k.String())
		}
	}
	for k, want := range map[string]bool{"s": true, "y": true, "k": false, "n": false, "esc": false} {
		m := New(t.TempDir(), "", false, nil, 80, 24).AskStopTurn(s)
		msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(k)}
		if k == "esc" {
			msg = tea.KeyMsg{Type: tea.KeyEsc}
		}
		next, cmd := m.Update(msg)
		if cmd == nil || next.(Model).Asking() {
			t.Fatalf("%q left the question unanswered", k)
		}
		_, stopped := cmd().(StopAndSwitchMsg)
		if stopped != want {
			t.Fatalf("%q: stop = %v, want %v", k, stopped, want)
		}
	}
	view := New(t.TempDir(), "", false, nil, 80, 24).AskStopTurn(s).View()
	if !strings.Contains(ansi.Strip(view), `A turn is still running. Stop it and switch to "Plan the offsite"?`) {
		t.Fatalf("question not drawn:\n%s", view)
	}
}

// family is a chat (bbbb0001, on screen) with one child in each state, a
// child whose parent is gone, and an unrelated session.
func family(t *testing.T) string {
	return seed(t,
		idx{id: "bbbb0001", title: "Compare the CSV parsers and check the tests", status: "running", ago: 20 * time.Second, pid: liveTUI, turns: 2},
		idx{id: "bbbb0002", title: "Compare CSV parsers", status: "running", ago: 5 * time.Second, pid: 301, parent: "bbbb0001", born: 4 * time.Minute},
		idx{id: "bbbb0003", title: "Check quoted-field tests", status: "waiting", ago: 40 * time.Second, pid: 302, parent: "bbbb0001", born: 3 * time.Minute},
		idx{id: "bbbb0004", title: "List the vendored licences", status: "done", ago: 2 * time.Minute, turns: 1, parent: "bbbb0001", born: 2 * time.Minute},
		idx{id: "bbbb0005", title: "Benchmark the fast path", status: "failed", ago: time.Minute, turns: 1, parent: "bbbb0001", born: time.Minute},
		idx{id: "bbbb0006", title: "Summarise the changelog", status: "done", ago: 5 * time.Hour, turns: 1, parent: "cccc9999", born: 5 * time.Hour},
		idx{id: "bbbb0007", title: "Plan the offsite", status: "done", ago: 26 * time.Hour, turns: 3},
	)
}

func familyHeld(lock string) (bool, error) {
	switch strings.TrimSuffix(filepath.Base(lock), ".lock") {
	case "bbbb0001", "bbbb0002", "bbbb0003":
		return true, nil
	}
	return false, nil
}

func familyPanel(t *testing.T, dir, current string, w, h int) Model {
	t.Helper()
	m := New(dir, current, false, familyHeld, w, h).WithClock(func() time.Time { return epoch })
	return send(t, m, m.Init()())
}

// pick moves the selection to session id.
func pick(t *testing.T, m Model, id string) Model {
	t.Helper()
	for i, s := range m.listing.Sessions {
		if s.ID == id {
			m.selected = i
			return m
		}
	}
	t.Fatalf("no session %s in the list", id)
	return m
}

func listedIDs(m Model) string {
	var out []string
	for _, s := range m.listing.Sessions {
		out = append(out, s.ID)
	}
	return strings.Join(out, ",")
}

func TestFrameSessionListWithChildren(t *testing.T) {
	m := familyPanel(t, family(t), "bbbb0001", 100, 24)
	if got, want := listedIDs(m), "bbbb0001,bbbb0002,bbbb0003,bbbb0004,bbbb0005,bbbb0006,bbbb0007"; got != want {
		t.Fatalf("order %s, want %s", got, want)
	}
	golden(t, "children-100", plain(m.View()))
}

func TestFrameSessionListWithChildrenAt40Columns(t *testing.T) {
	got := plain(familyPanel(t, family(t), "bbbb0001", 40, 40).View())
	for i, row := range strings.Split(got, "\n") {
		if w := ansi.StringWidth(row); w > 40 {
			t.Errorf("row %d is %d columns wide: %q", i, w, row)
		}
	}
	golden(t, "children-40", got)
}

func TestFrameRenamingASession(t *testing.T) {
	m := pick(t, familyPanel(t, family(t), "bbbb0001", 100, 24), "bbbb0003")
	m = send(t, m, key("n"))
	golden(t, "children-rename", plain(m.View()))
}

func TestNRenamesTheSelectedSession(t *testing.T) {
	m := pick(t, familyPanel(t, family(t), "bbbb0001", 100, 24), "bbbb0007")
	m = send(t, m, key("n"))
	if !m.Renaming() || m.input.Value() != "Plan the offsite" {
		t.Fatalf("renaming %v, input %q; want the current title to edit", m.Renaming(), m.input.Value())
	}
	// Keys that mean something in the list are text here.
	for _, r := range " in May q" {
		m = send(t, m, key(string(r)))
	}
	next, cmd := m.Update(key("enter"))
	if cmd == nil || next.(Model).Renaming() {
		t.Fatal("enter did not save the title")
	}
	if got := cmd().(RenameMsg); got != (RenameMsg{ID: "bbbb0007", Title: "Plan the offsite in May q"}) {
		t.Fatalf("enter sent %+v", got)
	}
}

func TestEscLeavesTheTitleAlone(t *testing.T) {
	m := pick(t, familyPanel(t, family(t), "bbbb0001", 100, 24), "bbbb0007")
	m = send(t, m, key("n"))
	m = send(t, m, key("X"))
	next, cmd := m.Update(key("esc"))
	if cmd != nil || next.(Model).Renaming() {
		t.Fatalf("esc: cmd %v renaming %v; want the list back and nothing sent", cmd != nil, next.(Model).Renaming())
	}
}

func TestAnEmptyTitleIsRefused(t *testing.T) {
	m := pick(t, familyPanel(t, family(t), "bbbb0001", 100, 24), "bbbb0007")
	m = send(t, m, key("n"))
	m.input.SetValue("   ")
	next, cmd := m.Update(key("enter"))
	got := next.(Model)
	if cmd != nil || !got.Renaming() {
		t.Fatal("an empty title was sent")
	}
	if !strings.Contains(got.Notice(), "needs a title") || !strings.Contains(plain(got.View()), "A session needs a title") {
		t.Fatalf("no reason on screen: %q", got.Notice())
	}
}

func TestXStopsOnlyAWorkingChildOfThisChat(t *testing.T) {
	dir := family(t)
	for _, tc := range []struct {
		name, current, id, stop, notice string
	}{
		{"a running child", "bbbb0001", "bbbb0002", "bbbb0002", ""},
		{"a child waiting on the user", "bbbb0001", "bbbb0003", "bbbb0003", ""},
		{"a finished child", "bbbb0001", "bbbb0004", "", "not working"},
		{"a failed child", "bbbb0001", "bbbb0005", "", "not working"},
		{"another chat's child", "bbbb0001", "bbbb0006", "", "Only a session started from this one"},
		{"an unrelated session", "bbbb0001", "bbbb0007", "", "Only a session started from this one"},
		{"this session", "bbbb0001", "bbbb0001", "", "Only a session started from this one"},
		{"a child seen from another chat", "bbbb0007", "bbbb0002", "", "Only a session started from this one"},
		{"no chat open", "", "bbbb0007", "", "Only a session started from this one"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := pick(t, familyPanel(t, dir, tc.current, 100, 24), tc.id)
			next, cmd := m.Update(key("x"))
			if tc.stop == "" {
				if cmd != nil || !strings.Contains(next.(Model).Notice(), tc.notice) {
					t.Fatalf("cmd %v, notice %q; want %q and nothing sent", cmd != nil, next.(Model).Notice(), tc.notice)
				}
				return
			}
			if cmd == nil {
				t.Fatalf("x did nothing: %q", next.(Model).Notice())
			}
			if got := cmd().(StopChildMsg); got.ID != tc.stop {
				t.Fatalf("x sent %+v", got)
			}
		})
	}
}

func TestTheNextKeyClearsANotice(t *testing.T) {
	m := pick(t, familyPanel(t, family(t), "bbbb0001", 100, 24), "bbbb0007")
	m = send(t, m, key("x"))
	if m.Notice() == "" {
		t.Fatal("test setup: no notice")
	}
	if m = send(t, m, key("down")); m.Notice() != "" {
		t.Fatalf("notice stayed: %q", m.Notice())
	}
}

// rewrite replaces one index file, as the agent does on a status change.
func rewrite(t *testing.T, dir string, r idx) {
	t.Helper()
	src := seed(t, r)
	raw, err := os.ReadFile(filepath.Join(src, r.id+".json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, r.id+".json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestTheListRefreshesOnATimerAndKeepsTheSelection(t *testing.T) {
	dir := family(t)
	m := New(dir, "bbbb0001", false, familyHeld, 100, 24).WithClock(func() time.Time { return epoch })
	next, cmd := m.Update(m.Init()())
	m = next.(Model)
	if cmd == nil {
		t.Fatal("the first load scheduled no refresh")
	}
	m = pick(t, m, "bbbb0007")

	// A new child arrives and one gets a new title while the panel is open.
	rewrite(t, dir, idx{id: "bbbb0008", title: "Draft the summary", status: "running", pid: 303, parent: "bbbb0001", born: time.Second})
	rewrite(t, dir, idx{id: "bbbb0004", title: "Vendored licences", status: "done", ago: 2 * time.Minute, turns: 1, parent: "bbbb0001", born: 2 * time.Minute})

	next, load := m.Update(tickMsg{panel: m.id})
	m = next.(Model)
	if load == nil || m.loading {
		t.Fatalf("tick: load %v, loading %v; want a quiet reload", load != nil, m.loading)
	}
	if !strings.Contains(plain(m.View()), "Plan the offsite") {
		t.Fatal("the list blanked while it refreshed")
	}
	next, again := m.Update(load())
	m = next.(Model)
	if again == nil {
		t.Fatal("the refresh did not schedule the next one")
	}
	if got, _ := m.selectedSession(); got.ID != "bbbb0007" {
		t.Fatalf("selection moved to %s", got.ID)
	}
	if view := plain(m.View()); !strings.Contains(view, "Vendored licences") {
		t.Fatalf("the new title is not on screen:\n%s", view)
	}
	// bbbb0008 holds no lock here, so it reads as stopped mid-turn; it is listed all the same.
	if !strings.Contains(listedIDs(m), "bbbb0005,bbbb0008,bbbb0006") {
		t.Fatalf("order %s", listedIDs(m))
	}
}

func TestOnlyOneRefreshIsEverDue(t *testing.T) {
	m := familyPanel(t, family(t), "bbbb0001", 100, 24)
	// A manual refresh while the timer is pending must not start a second timer.
	next, load := m.Update(key("r"))
	if _, cmd := next.(Model).Update(load()); cmd != nil {
		t.Fatal("r started a second refresh timer")
	}
	if _, cmd := m.Update(tickMsg{panel: m.id + 1}); cmd != nil {
		t.Fatal("another panel's tick refreshed this one")
	}
}

// A refresh the timer started must not replace a newer one the user asked for.
func TestATimerLoadSupersededByAManualOneIsDropped(t *testing.T) {
	dir := family(t)
	m := familyPanel(t, dir, "bbbb0001", 100, 24)
	next, timerLoad := m.Update(tickMsg{panel: m.id})
	old := timerLoad()
	rewrite(t, dir, idx{id: "bbbb0007", title: "Plan the offsite in May", status: "done", ago: 26 * time.Hour, turns: 3})
	next, manual := next.(Model).Update(key("r"))
	m = send(t, next.(Model), manual())
	m = send(t, m, old)
	if !strings.Contains(plain(m.View()), "Plan the offsite in May") {
		t.Fatal("the older load overwrote the newer one")
	}
}

func TestTheSelectionClampsWhenItsSessionGoes(t *testing.T) {
	dir := family(t)
	m := pick(t, familyPanel(t, dir, "bbbb0001", 100, 24), "bbbb0007")
	if err := os.Remove(filepath.Join(dir, "bbbb0007.json")); err != nil {
		t.Fatal(err)
	}
	next, load := m.Update(tickMsg{panel: m.id})
	m = send(t, next.(Model), load())
	if got, ok := m.selectedSession(); !ok || got.ID != "bbbb0006" {
		t.Fatalf("selection = %+v, %v; want the last row", got.ID, ok)
	}
}

func TestStopAndOpenAChildQuestion(t *testing.T) {
	child := sessionstore.Session{ID: "bbbb0002", Title: "Compare CSV parsers", Parent: "bbbb0001"}
	base := familyPanel(t, family(t), "bbbb0001", 100, 24)
	golden(t, "child-stop-question", plain(base.AskStopChild(child).View()))

	for _, k := range []string{"enter", "down", "a"} {
		next, cmd := base.AskStopChild(child).Update(key(k))
		if cmd != nil || next.(Model).stopChild == nil {
			t.Fatalf("%q answered the question", k)
		}
	}
	next, cmd := base.AskStopChild(child).Update(key("s"))
	if cmd == nil || next.(Model).stopChild != nil {
		t.Fatal("s did not answer")
	}
	if got := cmd().(StopAndOpenChildMsg); got.Session.ID != "bbbb0002" {
		t.Fatalf("s sent %+v", got)
	}
	for _, k := range []string{"k", "esc"} {
		next, cmd := base.AskStopChild(child).Update(key(k))
		if cmd != nil || next.(Model).stopChild != nil {
			t.Fatalf("%q: want the list back with nothing stopped", k)
		}
		if !strings.Contains(plain(next.(Model).View()), "Compare CSV parsers") {
			t.Fatalf("%q did not return to the list", k)
		}
	}
}

func TestWaitingForAChildToStop(t *testing.T) {
	child := sessionstore.Session{ID: "bbbb0002", Title: "Compare CSV parsers", Parent: "bbbb0001"}
	m := familyPanel(t, family(t), "bbbb0001", 100, 24).AskStopChild(child).AwaitStop(child)
	if m.Opening() != "bbbb0002" || !strings.Contains(plain(m.View()), `Stopping "Compare CSV parsers"`) {
		t.Fatalf("opening %q:\n%s", m.Opening(), plain(m.View()))
	}
	if m = send(t, m, key("enter")); m.Opening() == "" {
		t.Fatal("enter stopped the wait")
	}
	m = send(t, m, key("esc"))
	if m.Opening() != "" || !strings.Contains(m.Notice(), "Stopped waiting") {
		t.Fatalf("esc: opening %q notice %q", m.Opening(), m.Notice())
	}
}

// Switching chats closes this chat's agent, which ends the sessions it runs.
func TestTheStopQuestionCountsThisChatsWorkingSessions(t *testing.T) {
	other := sessionstore.Session{ID: "bbbb0007", Title: "Plan the offsite"}
	view := plain(familyPanel(t, family(t), "bbbb0001", 100, 24).AskStopTurn(other).View())
	if !strings.Contains(view, "Switching also stops the 2 sessions this one started that are still working.") {
		t.Fatalf("no mention of the working sessions:\n%s", view)
	}
	alone := plain(panel(t, standard(t), "aaaa0003", false, 100, 24).AskStopTurn(other).View())
	if strings.Contains(alone, "Switching also stops") {
		t.Fatalf("a chat with no sessions of its own mentions them:\n%s", alone)
	}
}

// filed is a list with two pinned sessions (one also in a group), two groups
// (one named in Arabic, one whose session started another) and two sessions
// that are not filed.
func filed(t *testing.T) string {
	return seed(t,
		idx{id: "cccc0001", title: "Summarise the Q3 board pack into five bullets", status: "done", ago: 3 * time.Hour, turns: 4, group: "Work"},
		idx{id: "cccc0002", title: "Draft the release notes for v0.25.0", status: "running", ago: 30 * time.Second, pid: liveTUI, turns: 1, group: "Work"},
		idx{id: "cccc0003", title: "Compare CSV parsers", status: "done", ago: 2 * time.Minute, turns: 1, parent: "cccc0002", born: 4 * time.Minute, group: "Ignored", pinned: true},
		idx{id: "cccc0004", title: "Plan the offsite", status: "done", ago: 26 * time.Hour, turns: 3, pinned: true},
		idx{id: "cccc0005", title: "Find every contract that renews in November", status: "done", ago: 2 * 24 * time.Hour, turns: 3, pinned: true, group: "Work"},
		idx{id: "cccc0006", title: "ترتيب رحلة الصيف إلى عمّان", status: "done", ago: 5 * time.Hour, turns: 2, group: "رحلات العائلة"},
		idx{id: "cccc0007", title: "Triage my inbox", status: "failed", ago: 26 * time.Hour, turns: 1},
		idx{id: "cccc0008", title: "Clean up ~/Downloads and archive old installers", status: "done", ago: 12 * time.Minute, turns: 2},
		idx{id: "cccc0009", title: "Nightly eval: rag_quality", kind: "eval", status: "done", ago: time.Hour, turns: 9, group: "Work"},
	)
}

func filedHeld(lock string) (bool, error) {
	return strings.TrimSuffix(filepath.Base(lock), ".lock") == "cccc0002", nil
}

func filedPanel(t *testing.T, dir string, all bool, w, h int) Model {
	t.Helper()
	m := New(dir, "cccc0002", all, filedHeld, w, h).WithClock(func() time.Time { return epoch })
	return send(t, m, m.Init()())
}

const filedOrder = "cccc0004,cccc0005,cccc0002,cccc0003,cccc0001,cccc0006,cccc0008,cccc0007"

func fits(t *testing.T, frame string, width int) {
	t.Helper()
	for i, row := range strings.Split(frame, "\n") {
		if w := ansi.StringWidth(row); w > width {
			t.Errorf("row %d is %d columns wide: %q", i, w, row)
		}
		if strings.Contains(row, "…") && strings.Contains(row, "↑/↓") {
			t.Errorf("the key hints are cut at %d columns: %q", width, row)
		}
	}
}

func TestFramePinnedAndGroupedSessionsAt80Columns(t *testing.T) {
	m := filedPanel(t, filed(t), false, 80, 30)
	if got := listedIDs(m); got != filedOrder {
		t.Fatalf("order %s, want %s", got, filedOrder)
	}
	got := plain(m.View())
	fits(t, got, 80)
	for _, want := range []string{"p pin", "g group", "n rename", "x stop", "esc"} {
		if !strings.Contains(got, want) {
			t.Errorf("the key hints at 80 columns lack %q", want)
		}
	}
	golden(t, "filed-80", got)
}

func TestFramePinnedAndGroupedSessionsAt120Columns(t *testing.T) {
	got := plain(filedPanel(t, filed(t), false, 120, 30).View())
	fits(t, got, 120)
	golden(t, "filed-120", got)
}

func TestFrameNamingAGroup(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0001")
	m = send(t, m, key("g"))
	golden(t, "filed-group-prompt", plain(m.View()))
}

// Every width keeps a whole hint line, and it names the filing keys wherever
// there is room for them.
func TestTheKeyHintsAlwaysFit(t *testing.T) {
	dir := filed(t)
	for _, width := range []int{24, 40, 60, 80, 100, 120, 200} {
		got := plain(filedPanel(t, dir, false, width, 40).View())
		fits(t, got, width)
		if named := strings.Contains(got, "p pin · g group"); named != (width >= 60) {
			t.Errorf("at %d columns the hints name the filing keys: %v", width, named)
		}
	}
}

func TestEveryKindIsFiledTheSameWay(t *testing.T) {
	m := filedPanel(t, filed(t), true, 100, 30)
	want := "cccc0004,cccc0005,cccc0002,cccc0003,cccc0009,cccc0001,cccc0006,cccc0008,cccc0007"
	if got := listedIDs(m); got != want {
		t.Fatalf("order %s, want %s", got, want)
	}
	if view := plain(m.View()); strings.Count(view, "\n  Work\n") != 1 {
		t.Fatalf("Work is not headed exactly once:\n%s", view)
	}
}

func TestAListWithNothingFiledHasNoHeadings(t *testing.T) {
	dir := seed(t,
		idx{id: "dddd0001", title: "Summarise the changelog", status: "done", ago: 5 * time.Hour, turns: 2},
		idx{id: "dddd0002", title: "Compare CSV parsers", status: "done", ago: time.Minute, turns: 1, parent: "dddd0001", born: 4 * time.Minute},
		idx{id: "dddd0003", title: "Plan the offsite", status: "failed", ago: 24 * time.Hour, turns: 1},
	)
	view := plain(panel(t, dir, "", false, 100, 24).View())
	for _, heading := range []string{"Needs you", "Pinned", "Other sessions"} {
		if strings.Contains(view, heading) {
			t.Errorf("an unfiled list shows %q:\n%s", heading, view)
		}
	}
}

// Headings are not rows: the arrows walk the sessions and nothing else.
func TestTheSelectionSkipsHeadings(t *testing.T) {
	m := filedPanel(t, filed(t), false, 100, 30)
	var walked []string
	for range m.listing.Sessions {
		s, _ := m.selectedSession()
		walked = append(walked, s.ID)
		m = send(t, m, key("down"))
	}
	if got := strings.Join(walked, ","); got != filedOrder {
		t.Fatalf("walked %s, want %s", got, filedOrder)
	}
	if s, _ := m.selectedSession(); s.ID != "cccc0004" {
		t.Fatalf("the selection did not wrap: %s", s.ID)
	}
	_, cmd := pick(t, m, "cccc0006").Update(key("enter"))
	if got := cmd().(SelectedMsg); got.Session.ID != "cccc0006" {
		t.Fatalf("enter opened %s", got.Session.ID)
	}
}

func TestPPinsAndUnpinsTheSelectedSession(t *testing.T) {
	dir := filed(t)
	for id, want := range map[string]PinMsg{
		"cccc0007": {ID: "cccc0007", Pinned: true},
		"cccc0001": {ID: "cccc0001", Pinned: true},
		"cccc0004": {ID: "cccc0004", Pinned: false},
	} {
		_, cmd := pick(t, filedPanel(t, dir, false, 100, 30), id).Update(key("p"))
		if cmd == nil {
			t.Fatalf("p on %s did nothing", id)
		}
		if got := cmd().(PinMsg); got != want {
			t.Errorf("p on %s sent %+v, want %+v", id, got, want)
		}
	}
}

func typeGroup(t *testing.T, m Model, text string) Model {
	t.Helper()
	m.input.SetValue(text)
	return m
}

func TestGFilesTheSelectedSessionUnderAGroup(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0001")
	m = send(t, m, key("g"))
	if !m.Grouping() || m.input.Value() != "Work" {
		t.Fatalf("grouping %v, input %q; want the current group to edit", m.Grouping(), m.input.Value())
	}
	// Keys that mean something in the list are text here.
	for _, r := range " p g q " {
		m = send(t, m, key(string(r)))
	}
	next, cmd := m.Update(key("enter"))
	if cmd == nil || next.(Model).Grouping() {
		t.Fatal("enter did not save the group")
	}
	if got := cmd().(GroupMsg); got != (GroupMsg{ID: "cccc0001", Group: "Work p g q"}) {
		t.Fatalf("enter sent %+v", got)
	}
}

func TestAnUnfiledSessionStartsWithAnEmptyGroup(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0007")
	m = send(t, m, key("g"))
	if m.input.Value() != "" {
		t.Fatalf("input %q", m.input.Value())
	}
	_, cmd := typeGroup(t, m, "  رحلات   العائلة ").Update(key("enter"))
	if got := cmd().(GroupMsg); got != (GroupMsg{ID: "cccc0007", Group: "رحلات العائلة"}) {
		t.Fatalf("enter sent %+v", got)
	}
}

func TestAnEmptyGroupNameTakesTheSessionOutOfItsGroup(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0001")
	m = send(t, m, key("g"))
	next, cmd := typeGroup(t, m, "   ").Update(key("enter"))
	if cmd == nil || next.(Model).Grouping() {
		t.Fatal("an empty name was not sent")
	}
	if got := cmd().(GroupMsg); got != (GroupMsg{ID: "cccc0001", Group: ""}) {
		t.Fatalf("enter sent %+v", got)
	}
}

func TestEscLeavesTheGroupAlone(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0001")
	m = send(t, m, key("g"))
	m = send(t, m, key("X"))
	next, cmd := m.Update(key("esc"))
	if cmd != nil || next.(Model).Grouping() {
		t.Fatalf("esc: cmd %v grouping %v; want the list back and nothing sent", cmd != nil, next.(Model).Grouping())
	}
}

func TestAGroupNameOver40CharactersIsRefused(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 30), "cccc0001")
	m = send(t, m, key("g"))
	next, cmd := typeGroup(t, m, strings.Repeat("ع", 41)).Update(key("enter"))
	got := next.(Model)
	if cmd != nil || !got.Grouping() {
		t.Fatal("a 41-character group name was sent")
	}
	if !strings.Contains(got.Notice(), "at most 40 characters, and this one is 41") ||
		!strings.Contains(plain(got.View()), "at most 40 characters") {
		t.Fatalf("no reason on screen: %q", got.Notice())
	}
	// Characters, not bytes: 40 Arabic letters are 80 bytes and still fit.
	forty := strings.Repeat("ع", 40)
	_, cmd = typeGroup(t, got, forty).Update(key("enter"))
	if cmd == nil {
		t.Fatal("a 40-character group name was refused")
	}
	if sent := cmd().(GroupMsg); sent != (GroupMsg{ID: "cccc0001", Group: forty}) {
		t.Fatalf("enter sent %+v", sent)
	}
}

func TestAStartedSessionIsNotFiledOnItsOwn(t *testing.T) {
	dir := family(t)
	// bbbb0006's parent is gone, so it is listed top-level; it is still a started session.
	for _, id := range []string{"bbbb0002", "bbbb0004", "bbbb0006"} {
		for _, k := range []string{"p", "g"} {
			m := pick(t, familyPanel(t, dir, "bbbb0001", 100, 24), id)
			next, cmd := m.Update(key(k))
			got := next.(Model)
			if cmd != nil || got.Grouping() {
				t.Fatalf("%s on %s: sent %v, grouping %v; want nothing", k, id, cmd != nil, got.Grouping())
			}
			if !strings.Contains(got.Notice(), "filed with the session that started it") ||
				!strings.Contains(plain(got.View()), "filed with the session that started it") {
				t.Fatalf("%s on %s: notice %q", k, id, got.Notice())
			}
		}
	}
}

func TestTheSelectionFollowsASessionIntoAnotherSection(t *testing.T) {
	dir := filed(t)
	m := pick(t, filedPanel(t, dir, false, 100, 30), "cccc0007")
	rewrite(t, dir, idx{id: "cccc0007", title: "Triage my inbox", status: "failed", ago: 26 * time.Hour, turns: 1, pinned: true})
	next, load := m.Update(tickMsg{panel: m.id})
	m = send(t, next.(Model), load())
	if got := listedIDs(m); !strings.HasPrefix(got, "cccc0004,cccc0007,cccc0005,") {
		t.Fatalf("order %s; want cccc0007 among the pinned", got)
	}
	if got, _ := m.selectedSession(); got.ID != "cccc0007" {
		t.Fatalf("selection moved to %s", got.ID)
	}

	rewrite(t, dir, idx{id: "cccc0007", title: "Triage my inbox", status: "failed", ago: 26 * time.Hour, turns: 1, group: "Admin"})
	next, load = m.Update(tickMsg{panel: m.id})
	m = send(t, next.(Model), load())
	if got := listedIDs(m); !strings.HasPrefix(got, "cccc0004,cccc0005,cccc0007,cccc0002,") {
		t.Fatalf("order %s; want Admin ahead of Work", got)
	}
	if got, _ := m.selectedSession(); got.ID != "cccc0007" {
		t.Fatalf("selection moved to %s", got.ID)
	}
}

// A short window that opens mid-section still names the section on screen.
func TestAScrolledListStillNamesTheSectionOnScreen(t *testing.T) {
	m := pick(t, filedPanel(t, filed(t), false, 100, 13), "cccc0001")
	view := plain(m.View())
	fits(t, view, 100)
	if rows := strings.Count(view, "\n"); rows > 13 {
		t.Fatalf("the panel is %d rows in a 13-row window:\n%s", rows, view)
	}
	if !strings.Contains(view, "› ✓ done              Summarise the Q3 board pack") {
		t.Fatalf("the selected row is off screen:\n%s", view)
	}
	list := strings.SplitN(view, "\n", 5)[4]
	if !strings.HasPrefix(list, "  Work\n") {
		t.Fatalf("the first row shown has no heading above it:\n%s", view)
	}
}

func TestASessionWaitingOnYouComesFirstWhereverItIsFiled(t *testing.T) {
	dir := seed(t,
		idx{id: "eeee0001", title: "Pinned and quiet", status: "done", ago: time.Hour, turns: 1, pinned: true},
		idx{id: "eeee0002", title: "Grouped, its side task waits", status: "done", ago: 2 * time.Hour, turns: 1, group: "Work"},
		idx{id: "eeee0003", title: "Side task", status: "waiting", ago: time.Minute, pid: 301, turns: 1, parent: "eeee0002", born: 3 * time.Minute},
		idx{id: "eeee0004", title: "Plain", status: "done", ago: 3 * time.Hour, turns: 1},
	)
	m := New(dir, "", false, func(lock string) (bool, error) {
		return strings.TrimSuffix(filepath.Base(lock), ".lock") == "eeee0003", nil
	}, 100, 24).WithClock(func() time.Time { return epoch })
	m = send(t, m, m.Init()())

	if got, want := listedIDs(m), "eeee0002,eeee0003,eeee0001,eeee0004"; got != want {
		t.Fatalf("order %s, want %s", got, want)
	}
	view := plain(m.View())
	needs, pinned := strings.Index(view, "\n  Needs you\n"), strings.Index(view, "\n  Pinned\n")
	if needs < 0 || pinned < 0 || needs > pinned {
		t.Fatalf("Needs you is not headed above Pinned:\n%s", view)
	}
}
