// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package sessions is the /sessions panel: past and open sessions with their
// title, age and status, sessions waiting on the user first, each session
// another one started listed under it, pinned sessions and groups ahead of the
// rest. Picking, renaming, filing or stopping one asks the host to do it; this
// package never launches or signals anything itself.
package sessions

import (
	"fmt"
	"sort"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/charmbracelet/bubbles/cursor"
	"github.com/charmbracelet/bubbles/textinput"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/theme"
)

// SelectedMsg asks the host to reopen Session.
type SelectedMsg struct{ Session sessionstore.Session }

// ClosedMsg reports the user left the panel without picking anything.
type ClosedMsg struct{}

// StopAndSwitchMsg is the user agreeing to stop the running turn to reopen
// Session.
type StopAndSwitchMsg struct{ Session sessionstore.Session }

// RenameMsg asks the host to give session ID the title Title.
type RenameMsg struct{ ID, Title string }

// GroupMsg asks the host to file session ID under Group; an empty Group takes
// it out of the one it is in.
type GroupMsg struct{ ID, Group string }

// PinMsg asks the host to pin session ID to the top of the list, or unpin it.
type PinMsg struct {
	ID     string
	Pinned bool
}

// StopChildMsg asks the host to stop the running turn of session ID, one the
// session on screen started.
type StopChildMsg struct{ ID string }

// StopAndOpenChildMsg is the user agreeing to stop Session, which the session
// on screen started and is still working, to open it.
type StopAndOpenChildMsg struct{ Session sessionstore.Session }

// RefreshEvery is how often the open panel rereads the listing.
const RefreshEvery = time.Second

// tickMsg is due RefreshEvery after a load; panel names the panel it is for.
type tickMsg struct{ panel int64 }

var panels atomic.Int64

type loadedMsg struct {
	gen     int
	listing sessionstore.Listing
	err     error
}

// Model lists the sessions in one history directory.
type Model struct {
	dir      string
	current  string
	allKinds bool
	held     sessionstore.Held
	now      func() time.Time

	// listing.Sessions is in tree order; depth is each row's nesting and
	// section the heading it is listed under.
	listing  sessionstore.Listing
	depth    []int
	section  []sessionstore.Section
	loadErr  string
	loading  bool
	gen      int
	selected int
	// id tells this panel's refresh ticks from an earlier panel's; ticking is
	// true while one is due.
	id      int64
	ticking bool
	// stopFor is the session waiting on the stop-and-switch question.
	stopFor *sessionstore.Session
	// stopChild is the working child waiting on the stop-and-open question;
	// opening is one being stopped so it can be opened.
	stopChild *sessionstore.Session
	opening   *sessionstore.Session
	// renaming is the id of the session whose title is being typed; grouping
	// the one whose group name is.
	renaming string
	grouping string
	input    textinput.Model
	// notice is the answer to the last key that could not do what it asks.
	notice string

	width, height int
}

// AskStopTurn asks, in place of the list, whether to stop the turn still
// running in the chat to reopen s.
func (m Model) AskStopTurn(s sessionstore.Session) Model {
	m.stopFor = &s
	return m
}

// Asking reports whether the stop-and-switch question is on screen.
func (m Model) Asking() bool { return m.stopFor != nil }

// AskStopChild asks, in place of the list, whether to stop s — still working
// for the session on screen — to open it.
func (m Model) AskStopChild(s sessionstore.Session) Model {
	m.stopChild = &s
	return m
}

// AwaitStop shows that s is being stopped and opens once it has.
func (m Model) AwaitStop(s sessionstore.Session) Model {
	m.stopChild = nil
	m.opening = &s
	return m
}

// Opening is the id of the session being stopped to be opened; empty when the
// user is not waiting on one.
func (m Model) Opening() string {
	if m.opening == nil {
		return ""
	}
	return m.opening.ID
}

// Say puts one line above the key hints and returns to the list.
func (m Model) Say(text string) Model {
	m.stopChild, m.opening = nil, nil
	m.notice = text
	return m
}

// Notice is the line Say or a refused key left on screen.
func (m Model) Notice() string { return m.notice }

// Renaming reports whether a title is being typed.
func (m Model) Renaming() bool { return m.renaming != "" }

// Grouping reports whether a group name is being typed.
func (m Model) Grouping() bool { return m.grouping != "" }

// New lists the sessions in dir. current is the id of the session on screen
// (marked, and never offered as somewhere to go); allKinds also lists eval
// and scheduled runs. held tells an open session from a finished one.
func New(dir, current string, allKinds bool, held sessionstore.Held, width, height int) Model {
	return Model{
		dir: dir, current: current, allKinds: allKinds, held: held,
		now: time.Now, loading: true, width: width, height: height,
		id: panels.Add(1),
	}
}

// WithClock fixes the time ages are measured from; tests use it for stable frames.
func (m Model) WithClock(now func() time.Time) Model {
	m.now = now
	return m
}

func (m Model) Init() tea.Cmd { return m.load() }

func (m Model) load() tea.Cmd {
	dir, all, held, gen := m.dir, m.allKinds, m.held, m.gen
	return func() tea.Msg {
		l, err := sessionstore.List(dir, sessionstore.ListOptions{AllKinds: all, Held: held})
		return loadedMsg{gen: gen, listing: l, err: err}
	}
}

func (m Model) reload() (Model, tea.Cmd) {
	m.gen++
	m.loading = true
	return m, m.load()
}

// refresh rereads the listing behind the rows on screen.
func (m Model) refresh() (Model, tea.Cmd) {
	m.gen++
	return m, m.load()
}

func (m Model) tick() tea.Cmd {
	id := m.id
	return tea.Tick(RefreshEvery, func(time.Time) tea.Msg { return tickMsg{panel: id} })
}

func (m Model) selectedSession() (sessionstore.Session, bool) {
	if m.selected < 0 || m.selected >= len(m.listing.Sessions) {
		return sessionstore.Session{}, false
	}
	return m.listing.Sessions[m.selected], true
}

// setListing shows l in tree order, keeping the selection on the session it
// was on.
func (m Model) setListing(l sessionstore.Listing) Model {
	keep, had := m.selectedSession()
	rows := sessionstore.Tree(l.Sessions)
	m.listing = sessionstore.Listing{Problems: l.Problems, Sessions: make([]sessionstore.Session, len(rows))}
	m.depth = make([]int, len(rows))
	m.section = make([]sessionstore.Section, len(rows))
	found := false
	for i, r := range rows {
		m.listing.Sessions[i], m.depth[i], m.section[i] = r.Session, r.Depth, r.Section
		if had && r.ID == keep.ID {
			m.selected, found = i, true
		}
	}
	if !found {
		m.selected = max(0, min(m.selected, len(rows)-1))
	}
	return m
}

// runningChildren counts the sessions the one on screen started that are
// still working, leaving out except.
func (m Model) runningChildren(except string) int {
	n := 0
	for _, s := range m.listing.Sessions {
		if m.current != "" && s.Parent == m.current && s.ID != except && s.Working() {
			n++
		}
	}
	return n
}

func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch v := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = v.Width, v.Height
	case loadedMsg:
		if v.gen != m.gen {
			return m, nil
		}
		m.loading = false
		m = m.setListing(v.listing)
		m.loadErr = ""
		if v.err != nil {
			m.loadErr = "Could not list sessions: " + v.err.Error()
		}
		if !m.ticking {
			m.ticking = true
			return m, m.tick()
		}
	case tickMsg:
		if v.panel != m.id {
			return m, nil
		}
		m.ticking = false
		return m.refresh()
	case tea.KeyMsg:
		switch {
		case m.stopFor != nil:
			return m.answerStop(v)
		case m.stopChild != nil:
			return m.answerStopChild(v)
		case m.opening != nil:
			return m.answerOpening(v)
		case m.renaming != "":
			return m.typeTitle(v)
		case m.grouping != "":
			return m.typeGroup(v)
		}
		m.notice = ""
		n := len(m.listing.Sessions)
		switch v.String() {
		case "ctrl+c":
			return m, tea.Quit
		case "esc", "q":
			return m, func() tea.Msg { return ClosedMsg{} }
		case "up", "k":
			if n > 0 {
				m.selected = (m.selected - 1 + n) % n
			}
		case "down", "j", "tab":
			if n > 0 {
				m.selected = (m.selected + 1) % n
			}
		case "a":
			m.allKinds = !m.allKinds
			m.selected = 0
			return m.reload()
		case "r":
			return m.reload()
		case "n":
			if s, ok := m.selectedSession(); ok && !m.loading {
				return m.startRename(s), nil
			}
		case "p":
			if s, ok := m.selectedSession(); ok && !m.loading {
				if s.Parent != "" {
					m.notice = filedWithParent
					return m, nil
				}
				return m, func() tea.Msg { return PinMsg{ID: s.ID, Pinned: !s.Pinned} }
			}
		case "g":
			if s, ok := m.selectedSession(); ok && !m.loading {
				if s.Parent != "" {
					m.notice = filedWithParent
					return m, nil
				}
				m.grouping, m.input = s.ID, lineInput(s.Group)
			}
		case "x":
			if s, ok := m.selectedSession(); ok && !m.loading {
				return m.stopSelected(s)
			}
		case "enter":
			if m.loading || m.selected >= n {
				return m, nil
			}
			s := m.listing.Sessions[m.selected]
			return m, func() tea.Msg { return SelectedMsg{Session: s} }
		}
	}
	return m, nil
}

const filedWithParent = "A started session is filed with the session that started it. Pin or group that one instead."

func lineInput(value string) textinput.Model {
	in := textinput.New()
	in.Prompt = ""
	in.CharLimit = 200
	in.Cursor.SetMode(cursor.CursorStatic)
	in.SetValue(value)
	in.CursorEnd()
	in.Focus()
	return in
}

func (m Model) startRename(s sessionstore.Session) Model {
	m.renaming, m.input = s.ID, lineInput(s.Title)
	return m
}

// typeGroup is the group-name input: Enter saves, an empty name takes the
// session out of its group, Esc leaves it where it was.
func (m Model) typeGroup(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "esc":
		m.grouping, m.notice = "", ""
		return m, nil
	case "enter":
		group := strings.Join(strings.Fields(m.input.Value()), " ")
		if n := utf8.RuneCountInString(group); n > sessionstore.MaxGroupName {
			m.notice = fmt.Sprintf("A group name can be at most %d characters, and this one is %d. Shorten it, or press Esc to cancel.",
				sessionstore.MaxGroupName, n)
			return m, nil
		}
		id := m.grouping
		m.grouping, m.notice = "", ""
		return m, func() tea.Msg { return GroupMsg{ID: id, Group: group} }
	}
	m.notice = ""
	var cmd tea.Cmd
	m.input, cmd = m.input.Update(k)
	return m, cmd
}

// typeTitle is the title input: Enter saves, Esc leaves the title as it was.
func (m Model) typeTitle(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "esc":
		m.renaming, m.notice = "", ""
		return m, nil
	case "enter":
		title := strings.Join(strings.Fields(m.input.Value()), " ")
		if title == "" {
			m.notice = "A session needs a title. Type one, or press Esc to keep the old one."
			return m, nil
		}
		id := m.renaming
		m.renaming, m.notice = "", ""
		return m, func() tea.Msg { return RenameMsg{ID: id, Title: title} }
	}
	m.notice = ""
	var cmd tea.Cmd
	m.input, cmd = m.input.Update(k)
	return m, cmd
}

// stopSelected stops s when it is working for the session on screen, and
// otherwise says why it was left alone.
func (m Model) stopSelected(s sessionstore.Session) (tea.Model, tea.Cmd) {
	switch {
	case m.current == "" || s.Parent != m.current:
		m.notice = "Only a session started from this one can be stopped from here."
	case !s.Working():
		m.notice = "That session is not working, so there is nothing to stop."
	default:
		return m, func() tea.Msg { return StopChildMsg{ID: s.ID} }
	}
	return m, nil
}

// answerStopChild takes the reply to the stop-and-open question. Keeping the
// session running goes back to the list.
func (m Model) answerStopChild(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "s", "y":
		s := *m.stopChild
		m.stopChild = nil
		return m, func() tea.Msg { return StopAndOpenChildMsg{Session: s} }
	case "k", "n", "esc", "q":
		m.stopChild = nil
	}
	return m, nil
}

// answerOpening lets the user stop waiting for a session to stop.
func (m Model) answerOpening(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "esc", "q":
		return m.Say(fmt.Sprintf("Stopped waiting for %q. It was still asked to stop.", titleOf(*m.opening))), nil
	}
	return m, nil
}

func titleOf(s sessionstore.Session) string {
	if s.Title == "" {
		return "untitled session"
	}
	return s.Title
}

// answerStop takes the reply to the stop-and-switch question. Keeping the
// turn goes back to the chat, where it is still running.
func (m Model) answerStop(k tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch k.String() {
	case "ctrl+c":
		return m, tea.Quit
	case "s", "y":
		s := *m.stopFor
		m.stopFor = nil
		return m, func() tea.Msg { return StopAndSwitchMsg{Session: s} }
	case "k", "n", "esc", "q":
		m.stopFor = nil
		return m, func() tea.Msg { return ClosedMsg{} }
	}
	return m, nil
}

// statusLabel is the words for a status. Colour only repeats what they say,
// so NO_COLOR loses nothing.
func statusLabel(s sessionstore.Session) (glyph, label string, color lipgloss.TerminalColor) {
	switch s.Status {
	case sessionstore.StatusWaiting:
		return "!", "waiting on you", theme.Warning
	case sessionstore.StatusRunning:
		return "●", "running", theme.Info
	case sessionstore.StatusFailed:
		if s.Interrupted {
			return "✗", "stopped mid-turn", theme.Danger
		}
		return "✗", "failed", theme.Danger
	}
	return "✓", "done", theme.Dim
}

// statusWidth fits the longest label, so titles line up.
const statusWidth = len("stopped mid-turn")

// wideRows is the width from which a session fits on one row.
const wideRows = 64

func (m Model) note(s sessionstore.Session) string {
	var parts []string
	switch {
	case s.ID == m.current:
		parts = append(parts, "this session")
	case s.Live && m.current != "" && s.Parent == m.current:
		// This chat's agent runs it; the status already says it is working.
	case s.Live:
		parts = append(parts, "open in another window")
	}
	if m.allKinds && s.Kind != sessionstore.KindChat {
		parts = append(parts, s.Kind)
	}
	// A pinned session is listed under Pinned, so its group is named here.
	if s.Parent == "" && s.Pinned && s.Group != "" {
		parts = append(parts, s.Group)
	}
	return strings.Join(parts, " · ")
}

func (m Model) rowLines(i int, s sessionstore.Session, w int) []string {
	glyph, label, color := statusLabel(s)
	status := lipgloss.NewStyle().Foreground(color)
	dim := lipgloss.NewStyle().Foreground(theme.Dim)
	marker := "  "
	if i == m.selected {
		marker = "› "
	}
	title := s.Title
	if title == "" {
		title = "(untitled)"
	}
	branch := ""
	if i < len(m.depth) && m.depth[i] > 0 {
		branch = strings.Repeat("  ", m.depth[i]-1) + "└ "
	}
	title = branch + title
	age := sessionstore.Age(m.now(), s.UpdatedAt)
	if note := m.note(s); note != "" {
		age = note + " · " + age
	}
	titleStyle := lipgloss.NewStyle()
	if i == m.selected {
		titleStyle = titleStyle.Bold(true).Foreground(theme.AccentBright)
		marker = titleStyle.Render(marker)
	}

	if w >= wideRows {
		head := status.Render(fmt.Sprintf("%s %-*s", glyph, statusWidth, label))
		room := w - 2 - (2 + statusWidth) - 2 - ansi.StringWidth(age) - 2
		t := ansi.Truncate(title, max(room, 8), "…")
		pad := max(1, w-2-(2+statusWidth)-2-ansi.StringWidth(t)-ansi.StringWidth(age))
		row := []string{marker + head + "  " + titleStyle.Render(t) + strings.Repeat(" ", pad) + dim.Render(age)}
		return append(row, m.inputLine(s, 2+2+statusWidth+2+ansi.StringWidth(branch), w)...)
	}
	in := strings.Repeat(" ", ansi.StringWidth(branch))
	row := []string{
		marker + titleStyle.Render(ansi.Truncate(title, max(w-2, 4), "…")),
		"  " + in + status.Render(glyph+" "+label) + dim.Render(ansi.Truncate(" · "+age, max(w-4-len(in)-len(label), 1), "…")),
	}
	return append(row, m.inputLine(s, 2+len(in), w)...)
}

// inputLine is the line a new title or group name is typed on, under the row
// it is for.
func (m Model) inputLine(s sessionstore.Session, indent, w int) []string {
	var label string
	switch s.ID {
	case m.renaming:
		label = "New title: "
	case m.grouping:
		label = "Group: "
	default:
		return nil
	}
	in := m.input
	in.Width = max(4, w-indent-len(label)-1)
	return []string{strings.Repeat(" ", indent) + label + in.View()}
}

func (m Model) View() string {
	w := max(1, m.width-4)
	accent := lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright)
	dim := lipgloss.NewStyle().Foreground(theme.Dim)
	lines := []string{accent.Render("Sessions")}
	if m.allKinds {
		lines = append(lines, dim.Render("Every kind, eval and scheduled runs included."))
	} else {
		lines = append(lines, dim.Render("Your sessions only. Press a to include eval and scheduled runs."))
	}
	lines = append(lines, "")

	switch {
	case m.stopFor != nil:
		return m.stopView(w, accent, dim)
	case m.stopChild != nil:
		return question(w, accent, dim, "This session is still working", []string{
			fmt.Sprintf("%q is still working. Stop it and open it?", titleOf(*m.stopChild)),
			"",
			"s  stop and open",
			"k  keep it running",
		}, "s stop and open · k or esc keep it running")
	case m.opening != nil:
		return question(w, accent, dim, "Stopping the session", []string{
			fmt.Sprintf("Stopping %q. It opens here as soon as it has stopped.", titleOf(*m.opening)),
		}, "esc stop waiting")
	}

	n := len(m.listing.Sessions)
	switch {
	case m.loading:
		lines = append(lines, "Loading…")
	case m.loadErr != "":
		lines = append(lines, m.loadErr)
	case n == 0:
		lines = append(lines, "No sessions yet. Each conversation you have is kept here to reopen.")
	default:
		rows := make([][]string, n)
		heads := m.headings(w)
		for i, s := range m.listing.Sessions {
			rows[i] = m.rowLines(i, s, w)
			if heads != nil {
				rows[i] = append(heads[i], rows[i]...)
			}
		}
		// Keep the selection on screen: grow a window around it.
		avail := max(1, m.height-9-len(m.listing.Problems))
		if heads != nil {
			// The first row shown may need its section's heading put back.
			avail = max(1, avail-1)
		}
		start, end := m.selected, m.selected+1
		used := len(rows[m.selected])
		for start > 0 && used+len(rows[start-1]) <= avail {
			start--
			used += len(rows[start])
		}
		for end < n && used+len(rows[end]) <= avail {
			used += len(rows[end])
			end++
		}
		if heads != nil {
			rows[start] = append([]string{m.heading(start, w)}, m.rowLines(start, m.listing.Sessions[start], w)...)
		}
		for _, r := range rows[start:end] {
			lines = append(lines, r...)
		}
	}
	for _, p := range m.listing.Problems {
		lines = append(lines, "", lipgloss.NewStyle().Foreground(theme.Danger).Render(p))
	}

	if m.notice != "" {
		lines = append(lines, "", lipgloss.NewStyle().Foreground(theme.Warning).Render(m.notice))
	}

	hint := listHints[len(listHints)-1]
	for _, h := range listHints {
		if ansi.StringWidth(h) <= w {
			hint = h
			break
		}
	}
	switch {
	case m.renaming != "":
		hint = "enter save · esc cancel"
	case m.grouping != "":
		hint = "enter save · empty removes it from its group · esc cancel"
		if names := m.groupNames(); len(names) > 0 {
			// Its own line: the keys below must not be pushed off a narrow window.
			lines = append(lines, "", dim.Render("Your groups: "+strings.Join(names, ", ")))
		}
	}
	var wrapped []string
	for _, line := range lines {
		wrapped = append(wrapped, strings.Split(ansi.Wrap(line, w, ""), "\n")...)
	}
	wrapped = append(wrapped, "", dim.Render(ansi.Truncate(hint, w, "…")))
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(wrapped, "\n"))
}

// groupNames is every group in the listing, by name, so a new session can
// join one without retyping it differently.
func (m Model) groupNames() []string {
	seen := map[string]bool{}
	var names []string
	for _, s := range m.listing.Sessions {
		if s.Group != "" && s.Parent == "" && !seen[s.Group] {
			seen[s.Group] = true
			names = append(names, s.Group)
		}
	}
	sort.Strings(names)
	return names
}

// listHints are the key hints under the list, longest first; the first that
// fits is shown.
var listHints = []string{
	"↑/↓ · enter reopen · n rename · p pin · g group · x stop · a all kinds · r refresh · esc close",
	"↑/↓ · enter reopen · n rename · p pin · g group · x stop · a all · esc",
	"↑/↓ · enter · n name · p pin · g group · x stop · esc",
	"↑/↓ · enter · n name · x stop · esc",
	"↑/↓ · enter · esc",
}

// headings is the lines drawn above each row: a section's name above its
// first row, after a blank line unless it opens the list. Nil when nothing is
// pinned or grouped, and the list has no sections to name.
func (m Model) headings(w int) [][]string {
	filed := false
	for _, sec := range m.section {
		filed = filed || sec.Filed()
	}
	if !filed {
		return nil
	}
	out := make([][]string, len(m.section))
	for i, sec := range m.section {
		switch {
		case i == 0:
			out[i] = []string{m.heading(i, w)}
		case sec != m.section[i-1]:
			out[i] = []string{"", m.heading(i, w)}
		}
	}
	return out
}

// heading names the section row i is in.
func (m Model) heading(i, w int) string {
	name := "Other sessions"
	switch sec := m.section[i]; {
	case sec.NeedsYou:
		name = "Needs you"
	case sec.Pinned:
		name = "Pinned"
	case sec.Group != "":
		name = sec.Group
	}
	return lipgloss.NewStyle().Bold(true).Foreground(theme.Dim).Render(ansi.Truncate(name, w, "…"))
}

// question draws a prompt in place of the list.
func question(w int, accent, dim lipgloss.Style, heading string, body []string, hint string) string {
	wrapped := []string{accent.Render(heading), ""}
	for _, line := range body {
		wrapped = append(wrapped, strings.Split(ansi.Wrap(line, w, ""), "\n")...)
	}
	wrapped = append(wrapped, "", dim.Render(ansi.Truncate(hint, w, "…")))
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(wrapped, "\n"))
}

func (m Model) stopView(w int, accent, dim lipgloss.Style) string {
	t := m.stopFor.Title
	if t == "" {
		t = "untitled session"
	}
	body := []string{fmt.Sprintf("A turn is still running. Stop it and switch to %q?", t)}
	switch n := m.runningChildren(m.stopFor.ID); {
	case n == 1:
		body = append(body, "Switching also stops the session this one started that is still working.")
	case n > 1:
		body = append(body, fmt.Sprintf("Switching also stops the %d sessions this one started that are still working.", n))
	}
	body = append(body, "", "s  stop the turn and switch", "k  keep it running")
	return question(w, accent, dim, "A turn is still running", body, "s stop and switch · k or esc keep it running")
}
