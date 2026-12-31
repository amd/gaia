// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package skillpanel

import (
	"fmt"
	"slices"
	"strings"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/amd/gaia/tui/internal/ui/theme"
)

var (
	titleStyle = lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright)
	boldStyle  = lipgloss.NewStyle().Bold(true).Foreground(theme.Text)
	textStyle  = lipgloss.NewStyle().Foreground(theme.Text)
	dimStyle   = lipgloss.NewStyle().Foreground(theme.Dim)
	warnStyle  = lipgloss.NewStyle().Foreground(theme.Warning)
	okStyle    = lipgloss.NewStyle().Foreground(theme.Success)
	keyStyle   = lipgloss.NewStyle().Bold(true).Foreground(theme.OnFill).Background(theme.AccentFillBG).Padding(0, 1)
)

// clean makes text from a skill or a program one safe line.
func clean(s string) string {
	return strings.Join(strings.Fields(textutil.SanitizeTerminal(s)), " ")
}

func cleanAll(names []string) string {
	out := make([]string, 0, len(names))
	for _, n := range names {
		out = append(out, clean(n))
	}
	return strings.Join(out, ", ")
}

var statusWords = map[string]string{
	"off":               "Off",
	"scripts_off":       "Its scripts are off",
	"waiting_for_skill": "Waits for another skill",
	"needs_setup":       "Needs setup",
	"setup_failed":      "Setup didn't finish",
	"not_checked":       "Not tested yet",
	"working":           "Works",
	"signed_out":        "Signed out",
	"not_working":       "Doesn't work",
}

func statusWord(status string) string {
	if w, ok := statusWords[status]; ok {
		return w
	}
	return clean(status)
}

// LevelWord is a skill's level in words.
func LevelWord(level string) string {
	switch level {
	case client.SkillOff:
		return "Off"
	case client.SkillReadOnly:
		return "Read-only"
	case client.SkillReadWrite:
		return "Read-write"
	case "":
		return "No level"
	}
	return clean(level)
}

// LevelSaid is one line on what a new level means.
func LevelSaid(name, level string) string {
	name = clean(name)
	switch level {
	case client.SkillOff:
		return name + " is off in every chat."
	case client.SkillReadOnly:
		return name + " is Read-only in every chat: it can look things up but not change anything."
	case client.SkillReadWrite:
		return name + " is Read-write in every chat: it can change things, and GAIA asks before each change."
	}
	return name + " is now " + LevelWord(level) + "."
}

func statusStyle(status string) lipgloss.Style {
	switch status {
	case "working":
		return okStyle
	case "off", "not_checked":
		return dimStyle
	}
	return warnStyle
}

// sheet is a page: its scrolling body and the keys, which never scroll away.
type sheet struct {
	title string
	body  []string
	// from and to are the lines the cursor is on, for a page that has one.
	from, to int
	keys     string
}

func (m Model) textWidth() int { return max(16, m.width-4) }

// wrap lays text out with first before its first line and rest before the others.
func (m Model) wrap(style lipgloss.Style, first, rest, text string) []string {
	room := max(8, m.textWidth()-ansi.StringWidth(rest))
	var out []string
	for i, l := range strings.Split(ansi.Wrap(text, room, ""), "\n") {
		lead := rest
		if i == 0 {
			lead = first
		}
		out = append(out, style.Render(lead+strings.TrimRight(l, " ")))
	}
	return out
}

func (m Model) plain(style lipgloss.Style, text string) []string { return m.wrap(style, "", "", text) }

type hint struct{ key, does string }

// hints is the row of keys; one that does nothing now is left out.
func (m Model) hints(all ...hint) string {
	var rows []string
	row := ""
	for _, h := range all {
		if h.does == "" {
			continue
		}
		part := keyStyle.Render(h.key) + " " + textStyle.Render(h.does)
		switch {
		case row == "":
			row = part
		case ansi.StringWidth(row)+2+ansi.StringWidth(part) <= m.textWidth():
			row += "  " + part
		default:
			rows, row = append(rows, row), part
		}
	}
	rows = append(rows, row)
	for i := range rows {
		rows[i] = ansi.Truncate(rows[i], m.textWidth(), "…")
	}
	return strings.Join(rows, "\n")
}

func (m Model) sheet() sheet {
	switch m.page() {
	case pageReview:
		return m.reviewSheet()
	case pageShow:
		return m.showSheet()
	case pageSetup:
		return m.setupSheet()
	case pageRaise:
		return m.raiseSheet()
	case pageEntry:
		return m.entrySheet()
	case pageRemove:
		return m.removeSheet()
	}
	return m.listSheet()
}

// foot is what stays under the body: what is going on, then the keys.
func (m Model) foot(s sheet) []string {
	var out []string
	switch {
	case m.busy != "":
		out = m.plain(dimStyle, m.busy)
	case m.err != "":
		out = m.plain(warnStyle, clean(m.err))
	case m.note != "":
		out = m.plain(okStyle, m.note)
	}
	// A long error gives way to the keys and some of the page.
	if limit := max(1, m.height/3); len(out) > limit {
		out = append(out[:limit-1], ansi.Truncate(out[limit-1], m.textWidth()-1, "")+"…")
	}
	if len(out) > 0 {
		out = append([]string{""}, out...)
	}
	return append(append(out, ""), strings.Split(s.keys, "\n")...)
}

func (m Model) room() int { return m.roomFor(m.sheet()) }

// roomFor is how many body rows fit: the window less its padding, the title and
// the blank under it, the position line and the foot.
func (m Model) roomFor(s sheet) int { return max(1, m.height-2-2-1-len(m.foot(s))) }

// fit keeps the scroll inside the body, and the cursor's lines on screen.
func (m Model) fit() Model {
	s := m.sheet()
	room := m.roomFor(s)
	if s.to > s.from {
		if s.to-s.from <= room {
			m.scroll = min(max(m.scroll, s.to-room), s.from)
		} else {
			m.scroll = min(max(m.scroll, s.from), s.to-room)
		}
	}
	m.scroll = max(0, min(m.scroll, len(s.body)-room))
	return m
}

// readToEnd reports whether what enter approves has been on screen to its end.
func (m Model) readToEnd() bool {
	s := m.sheet()
	end := s.to
	if s.to == s.from {
		end = len(s.body)
	}
	return m.scroll+m.roomFor(s) >= end
}

func (m Model) View() string {
	s := m.sheet()
	room := m.roomFor(s)
	lines := []string{titleStyle.Render(ansi.Truncate(s.title, m.textWidth(), "…")), ""}
	end := min(len(s.body), m.scroll+room)
	lines = append(lines, s.body[min(m.scroll, end):end]...)
	where := ""
	if len(s.body) > room {
		where = fmt.Sprintf("lines %d-%d of %d", m.scroll+1, end, len(s.body))
		if end < len(s.body) {
			where += " · pgdn for more"
		}
	}
	lines = append(lines, dimStyle.Render(ansi.Truncate(where, m.textWidth(), "…")))
	lines = append(lines, m.foot(s)...)
	if limit := max(1, m.height-2); len(lines) > limit {
		// A window this short keeps the title and the keys.
		tail := strings.Split(s.keys, "\n")
		keep := max(0, limit-len(tail))
		lines = append(append([]string{}, lines[:keep]...), tail...)
		lines = lines[:min(len(lines), limit)]
	}
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(lines, "\n"))
}

// -- the list ------------------------------------------------------------------

func (m Model) listSheet() sheet {
	s := sheet{title: "Skills"}
	at := 0
	add := func(name, status, level, detail string, style lipgloss.Style) {
		lead, first := "  ", len(s.body)
		if m.row == at {
			lead = "› "
		}
		wide := max(12, min(28, m.textWidth()-34))
		name = ansi.Truncate(name, wide, "…")
		row := boldStyle.Render(lead+name) + strings.Repeat(" ", max(1, wide+2-ansi.StringWidth(name))) +
			style.Render(status) + dimStyle.Render(" · "+level)
		s.body = append(s.body, ansi.Truncate(row, m.textWidth(), "…"))
		if detail != "" {
			s.body = append(s.body, m.wrap(dimStyle, "    ", "    ", detail)...)
		}
		if m.row == at {
			s.from, s.to = first, len(s.body)
		}
		at++
	}
	if m.preview != nil {
		status := "Waiting for you"
		if m.offer().checking {
			status = "Being checked"
		}
		add(ansi.TruncateLeft(clean(m.typed), max(0, ansi.StringWidth(clean(m.typed))-26), "…"), status, "not added yet", "", warnStyle)
	}
	for _, sk := range m.skills {
		add(clean(sk.Name), statusWord(sk.Status), LevelWord(sk.Level), clean(sk.Detail), statusStyle(sk.Status))
	}
	if at == 0 {
		if m.listed {
			s.body = append(s.body, m.plain(textStyle, "You haven't added any skills. A skill from your organization "+
				"comes as a zip or a folder: /skills add <path>, and GAIA checks it before anything is added.")...)
		} else {
			s.body = append(s.body, dimStyle.Render("Reading your skills…"))
		}
	}
	others := slices.DeleteFunc(slices.Clone(m.others), func(name string) bool {
		return slices.ContainsFunc(m.skills, func(sk client.AddedSkill) bool { return sk.Name == name })
	})
	if len(others) > 0 {
		s.body = append(s.body, "")
		s.body = append(s.body, m.plain(dimStyle, "Also in this chat (type /<name> to run one): "+cleanAll(others))...)
	} else if m.others == nil {
		s.body = append(s.body, "")
		s.body = append(s.body, m.plain(dimStyle, "The agent hasn't reported its other skills yet.")...)
	}
	pick, set := "", ""
	if at > 0 {
		pick = "open"
		if m.preview == nil || m.row > 0 {
			set = "setup"
		}
	}
	s.keys = m.hints(hint{"enter", pick}, hint{"s", set}, hint{"esc", "back to the chat"})
	return s
}

// -- the review ----------------------------------------------------------------

func running(s *client.SkillSafety) bool { return s != nil && s.Why == "running" }

// safetyOf is the newest word on one skill of the package, and whether its
// review is still running.
func (m Model) safetyOf(sk client.SkillPreviewEntry) (client.SkillSafety, bool) {
	if c, ok := m.checks[sk.CheckID]; ok && sk.CheckID != "" {
		return c.Safety, !c.Done
	}
	if sk.Safety == nil {
		return client.SkillSafety{Result: "review", Detail: "it was not checked"}, false
	}
	return *sk.Safety, running(sk.Safety)
}

// offer is what the review's one button does; an empty label is no button.
type offer struct {
	label                   string
	code, replace, checking bool
}

func (m Model) offer() offer {
	var o offer
	if m.preview == nil {
		return o
	}
	ready, held := 0, 0
	for _, sk := range m.preview.Skills {
		if sk.Error != "" {
			continue
		}
		safety, checking := m.safetyOf(sk)
		switch {
		case checking:
			o.checking = true
		case safety.Result == "blocked":
			continue
		case safety.Result == "passed" || !sk.HasCode:
			ready++
		default:
			held++
		}
		o.replace = o.replace || sk.Installed && !sk.Update
	}
	verb := "Add"
	if o.replace {
		verb = "Replace"
	}
	// The daemon turns on the code of a skill that passed, and of no other.
	o.code = ready > 0 || o.checking
	switch {
	case o.checking:
		o.label = verb + " now; scripts stay off until it passes"
	case held > 0 && ready > 0:
		o.label = verb + " them, without the scripts GAIA isn't sure about"
	case held > 0:
		o.label = verb + " without its scripts"
	case ready > 0:
		o.label = verb + " and set up"
	}
	return o
}

// verdict is the review's one sentence.
func verdict(name string, safety client.SkillSafety, checking bool) (string, lipgloss.Style) {
	detail := strings.TrimSuffix(clean(safety.Detail), ".")
	if detail != "" {
		detail = ": " + detail
	}
	switch {
	case checking:
		reader, where := clean(safety.Model), ""
		if reader == "" {
			reader = "the chat's model"
		}
		if safety.Hosted {
			where = ", which runs outside this PC"
		}
		return "Checking " + name + ": its files are being read by " + reader + where + ". You can leave; the check goes on.", dimStyle
	case safety.Result == "passed":
		return "GAIA checked " + name + " and found nothing that looks unsafe.", okStyle
	case safety.Result == "blocked":
		return "GAIA won't add " + name + detail + ".", warnStyle
	}
	return "GAIA isn't sure about " + name + detail + ".", warnStyle
}

var untestedWords = map[string]string{
	"tools":         "It brings its own tools, which GAIA hasn't tested.",
	"native":        "It ships a compiled program, which GAIA hasn't tested.",
	"other_scripts": "It has scripts in a language GAIA hasn't tested.",
}

func (m Model) commandLines(commands []client.SkillCommandKind, unsorted int) []string {
	var out []string
	group := func(title string, reads bool) {
		first := true
		for _, c := range commands {
			if (c.Kind == "read") != reads {
				continue
			}
			if first {
				out = append(out, "", boldStyle.Render(title))
				first = false
			}
			label := clean(c.Label)
			if label == "" {
				label = clean(c.Command)
			}
			if c.Kind == "irreversible" {
				label += " (can't be undone)"
			}
			out = append(out, m.wrap(textStyle, "  · ", "    ", label)...)
		}
	}
	group("Can look up", true)
	group("Can change, once you allow it", false)
	if unsorted > 0 {
		noun := "commands"
		if unsorted == 1 {
			noun = "command"
		}
		out = append(out, m.wrap(dimStyle, "  ", "  ", fmt.Sprintf("%d %s GAIA couldn't sort; treated as changes.", unsorted, noun))...)
	}
	return out
}

func (m Model) reviewSheet() sheet {
	s := sheet{title: "Add a skill"}
	if m.filesOff {
		s.body = m.plain(textStyle, "Adding a skill from a file is turned off on this PC. If you trust whoever gave you "+
			"this file, turn it on. GAIA still checks the skill before it is added.")
		s.keys = m.hints(hint{"enter", "turn it on and go on"}, hint{"esc", "not now"})
		return s
	}
	if m.preview == nil {
		again := ""
		if m.busy == "" {
			s.body = m.plain(textStyle, clean(m.typed))
			again = "try again"
		}
		s.keys = m.hints(hint{"enter", again}, hint{"esc", "back"})
		return s
	}
	s.title = fmt.Sprintf("Add %d skills", len(m.preview.Skills))
	if len(m.preview.Skills) == 1 {
		s.title = "Add " + clean(m.preview.Skills[0].Name)
	}
	for i, sk := range m.preview.Skills {
		if i > 0 {
			s.body = append(s.body, "")
		}
		s.body = append(s.body, m.reviewLines(sk)...)
	}
	offer := m.offer()
	if offer.label != "" {
		s.body = append(s.body, "")
		s.body = append(s.body, m.plain(dimStyle, "It starts Read-only: it can look things up but not change anything.")...)
	}
	s.keys = m.hints(hint{"enter", offer.label}, hint{"esc", "not now"})
	return s
}

func (m Model) reviewLines(sk client.SkillPreviewEntry) []string {
	name := clean(sk.Name)
	if sk.Error != "" {
		return m.plain(warnStyle, name+" can't be added: "+clean(sk.Error))
	}
	safety, checking := m.safetyOf(sk)
	said, style := verdict(name, safety, checking)
	out := m.plain(style, said)
	if sk.Description != "" {
		out = append(out, m.plain(textStyle, clean(sk.Description))...)
	}
	switch {
	case sk.Installed && sk.Update && sk.InstalledVersion != "" && sk.Version != "" && sk.InstalledVersion != sk.Version:
		out = append(out, m.plain(dimStyle, "Updates yours from "+clean(sk.InstalledVersion)+" to "+clean(sk.Version)+".")...)
	case sk.Installed && sk.Update:
		out = append(out, m.plain(dimStyle, "Updates the one you have.")...)
	case sk.Installed:
		out = append(out, m.plain(warnStyle, "Replaces the one you have from "+clean(sk.InstalledFrom)+".")...)
	}
	for _, code := range sk.Untested {
		if w, ok := untestedWords[code]; ok {
			out = append(out, m.plain(dimStyle, w)...)
		}
	}
	for _, c := range safety.Concerns {
		out = append(out, m.wrap(warnStyle, "  ! ", "    ", at(c.File, c.Line)+clean(c.Why))...)
	}
	for _, n := range safety.ScriptedNotes {
		out = append(out, m.wrap(dimStyle, "  ! ", "    ", at(n.File, n.Line)+clean(n.Message))...)
	}
	return append(out, m.commandLines(safety.Commands, len(safety.Unsorted))...)
}

// at is the place a finding is about, before the finding.
func at(file string, line int) string {
	switch {
	case file == "":
		return ""
	case line > 0:
		return fmt.Sprintf("%s:%d: ", clean(file), line)
	}
	return clean(file) + ": "
}

// -- one skill -----------------------------------------------------------------

var outcomeWords = map[string]string{
	"failed": "failed", "not_approved": "you said no", "not_done": "not done",
}

// activityShown is how many of a skill's latest lines its page shows.
const activityShown = 5

func (m Model) showSheet() sheet {
	s := sheet{title: clean(m.name)}
	for _, sk := range m.skills {
		if sk.Name != m.name {
			continue
		}
		s.body = append(s.body, statusStyle(sk.Status).Render(statusWord(sk.Status)))
		if sk.Detail != "" {
			s.body = append(s.body, m.wrap(dimStyle, "  ", "  ", clean(sk.Detail))...)
		}
	}
	if m.access == nil {
		if m.err == "" {
			s.body = append(s.body, dimStyle.Render("Reading what it may do…"))
		}
		s.keys = m.hints(hint{"esc", "back"})
		return s
	}
	a := m.access
	s.body = append(s.body, textStyle.Render(LevelWord(a.Level)))
	if !a.CodeOn {
		s.body = append(s.body, m.plain(warnStyle, "Its scripts are off until its safety check passes.")...)
	}
	if a.Safety.Result != "passed" && a.Safety.Detail != "" {
		s.body = append(s.body, m.plain(warnStyle, "Safety check: "+clean(a.Safety.Detail))...)
	}
	if len(a.Overlaps) > 0 {
		used := "GAIA's own " + cleanAll(a.Overlaps) + " is used first."
		if a.UsedInstead {
			used = "Used instead of GAIA's own " + cleanAll(a.Overlaps) + "."
		}
		s.body = append(s.body, m.plain(dimStyle, used)...)
	}
	for i, g := range a.AlwaysRun {
		if i == 0 {
			s.body = append(s.body, "", boldStyle.Render("Runs without asking, in every chat"))
		}
		label := clean(g.Label)
		if g.AllChanges {
			label = "All its changes"
		}
		s.body = append(s.body, m.wrap(textStyle, "  · ", "    ", label)...)
	}
	s.body = append(s.body, m.commandLines(a.Commands, 0)...)
	for i, l := range m.activity[:min(activityShown, len(m.activity))] {
		if i == 0 {
			s.body = append(s.body, "", boldStyle.Render("Lately"))
		}
		line := clean(l.Text)
		if when := clean(l.At); len(when) >= 16 {
			line = strings.Replace(when[:16], "T", " ", 1) + "  " + line
		}
		if w := outcomeWords[l.Outcome]; w != "" {
			line += " (" + w + ")"
		}
		s.body = append(s.body, m.wrap(dimStyle, "  ", "    ", line)...)
	}
	unless := func(level string) string {
		if a.Level == level {
			return ""
		}
		return LevelWord(level)
	}
	s.keys = m.hints(hint{"s", "setup"}, hint{"o", unless(client.SkillOff)}, hint{"r", unless(client.SkillReadOnly)},
		hint{"w", unless(client.SkillReadWrite)}, hint{"x", "remove"}, hint{"esc", "back"})
	return s
}

func (m Model) raiseSheet() sheet {
	name := clean(m.name)
	s := sheet{title: "Let " + name + " change things?"}
	if m.access == nil {
		s.keys = m.hints(hint{"esc", "back"})
		return s
	}
	s.body = m.plain(textStyle, "In every chat, "+name+" could change things as you. GAIA still asks before each change, "+
		"unless you told it to always run that one.")
	var changes []client.SkillCommandKind
	for _, c := range m.access.Commands {
		if c.Kind != "read" {
			changes = append(changes, c)
		}
	}
	s.body = append(s.body, m.commandLines(changes, 0)...)
	s.keys = m.hints(hint{"enter", "allow changes"}, hint{"esc", "keep it " + LevelWord(m.access.Level)})
	return s
}

func (m Model) removeSheet() sheet {
	name := clean(m.name)
	s := sheet{title: "Remove " + name + "?"}
	if m.access == nil {
		s.keys = m.hints(hint{"esc", "back"})
		return s
	}
	s.body = m.plain(textStyle, "This deletes "+name+" and its settings from this PC, for every chat. "+
		"To use it again, add it again and set it up.")
	s.keys = m.hints(hint{"enter", "remove it"}, hint{"esc", "keep it"})
	return s
}

// -- setup ---------------------------------------------------------------------

func stepMark(s client.SkillStep) (string, lipgloss.Style) {
	switch {
	case s.Live != nil:
		return "…", textStyle
	case s.State == "done":
		return "✓", okStyle
	case s.State == "skipped":
		return "-", dimStyle
	case s.State == "failed":
		return "✗", warnStyle
	}
	return "○", textStyle
}

func (m Model) liveLines(s client.SkillStep) []string {
	l := s.Live
	var out []string
	say := func(text string) { out = append(out, m.wrap(dimStyle, "    ", "    ", text)...) }
	if l.Note != "" {
		say(clean(l.Note))
	}
	switch l.Phase {
	case "installing":
		say("Installing. This can take a few minutes.")
	case "starting":
		say("Starting the sign-in…")
	case "checking":
		say("Checking…")
	case "waiting":
		if l.Code != "" {
			out = append(out, "    "+textStyle.Render("Enter this code: ")+boldStyle.Render(clean(l.Code)))
		}
		if l.Link != "" {
			out = append(out, m.wrap(textStyle, "    ", "    ", "At "+clean(l.Link))...)
		}
		if l.AskWhenDone {
			say("Finish in your browser, then come back and say you're done.")
		} else {
			say("Finish in your browser. GAIA goes on by itself.")
		}
	}
	return out
}

// openLines is what the step the cursor is on needs from the person.
func (m Model) openLines(s client.SkillStep) []string {
	var out []string
	say := func(text string) { out = append(out, m.wrap(dimStyle, "    ", "    ", text)...) }
	switch s.Kind {
	case "program", "runtime":
		if !open(s) {
			return nil
		}
		switch {
		case len(s.Commands) == 0:
			say("Install it yourself, then press i.")
		case s.CanRun && s.Approval != "":
			say("If you approve, GAIA runs exactly this on your PC:")
		default:
			say("GAIA can't run this for you. Run it yourself, then press i:")
		}
		for _, c := range s.Commands {
			for _, l := range strings.Split(textutil.SanitizeTerminal(c), "\n") {
				out = append(out, m.wrap(boldStyle, "      ", "      ", l)...)
			}
		}
	case "skill":
		if open(s) {
			say("This skill uses " + clean(s.Skill) + ". Add it with /skills add <its zip or folder>, then look again.")
		}
	case "token":
		if s.URL != "" {
			say("Get one at " + clean(s.URL))
		}
	case "sign_in":
		if s.ReadOnly {
			say("This sign-in can only read.")
		}
	}
	if len(s.SharedWith) > 0 {
		say("Shared with " + cleanAll(s.SharedWith) + ".")
	}
	return out
}

func (m Model) setupSheet() sheet {
	s := sheet{title: strings.TrimSpace("Set up " + clean(m.name)), keys: m.hints(hint{"esc", "back"})}
	if m.setup == nil {
		if m.busy == "" && m.err == "" {
			s.body = []string{dimStyle.Render("Reading its setup…")}
		}
		return s
	}
	s.body = append(s.body, statusStyle(m.setup.Status).Render(statusWord(m.setup.Status)))
	if len(m.setup.Steps) == 0 {
		s.body = append(s.body, "", textStyle.Render("There is nothing to set up."))
		s.keys = m.hints(hint{"t", "test"}, hint{"esc", "back"})
		return s
	}
	s.body = append(s.body, "")
	for i, step := range m.setup.Steps {
		lead := "  "
		if i == m.row {
			lead, s.from = "› ", len(s.body)
		}
		mark, style := stepMark(step)
		s.body = append(s.body, m.wrap(style, lead+mark+" ", "    ", clean(step.Text))...)
		if step.Detail != "" {
			style := dimStyle
			if step.State == "failed" {
				style = warnStyle
			}
			s.body = append(s.body, m.wrap(style, "    ", "    ", clean(step.Detail))...)
		}
		switch {
		case step.Live != nil:
			s.body = append(s.body, m.liveLines(step)...)
		case i == m.row:
			s.body = append(s.body, m.openLines(step)...)
		}
		if i == m.row {
			s.to = len(s.body)
		}
	}
	if step, ok := m.step(); ok {
		s.keys = m.stepKeys(step)
	}
	return s
}

func (m Model) stepKeys(step client.SkillStep) string {
	link := ""
	if stepLink(step) != "" {
		link = "open the link"
	}
	if step.Live != nil {
		done := ""
		if step.Live.AskWhenDone {
			done = "I'm done"
		}
		return m.hints(hint{"enter", done}, hint{"o", link}, hint{"c", "stop"}, hint{"esc", "leave it running"})
	}
	does := map[string]string{
		"install": "run this", "sign_in": "sign in", "token": "enter the token", "test": "test it now", "look": "look again",
	}[primary(step)]
	if step.State == "done" {
		switch step.Kind {
		case "sign_in":
			does = "sign in again"
		case "token":
			does = "replace the token"
		}
	}
	mine, path, skip, test := "", "", "", "test"
	if open(step) {
		skip = "skip"
		if installs(step) {
			mine, path = "I installed it", "say where it is"
		}
	}
	if step.Kind == "test" {
		test = ""
	}
	return m.hints(hint{"enter", does}, hint{"o", link}, hint{"i", mine}, hint{"p", path}, hint{"s", skip}, hint{"t", test}, hint{"esc", "back"})
}

func (m Model) entrySheet() sheet {
	in := m.input
	in.Width = max(8, m.textWidth()-4)
	s := sheet{title: "Token for " + clean(m.name)}
	if !m.secret {
		s.title = "Where is " + clean(m.entry.Program) + "?"
		s.body = append(m.plain(textStyle, "Type the full path of the program."), "", in.View())
		s.keys = m.hints(hint{"enter", "use it"}, hint{"esc", "back"})
		return s
	}
	s.body = m.plain(textStyle, clean(m.entry.Text))
	if m.entry.URL != "" {
		s.body = append(s.body, m.plain(dimStyle, "Get one at "+clean(m.entry.URL))...)
	}
	s.body = append(s.body, "", in.View(), "")
	s.body = append(s.body, m.plain(dimStyle, "It goes straight into this PC's keychain. It is never shown, and never part of a chat.")...)
	s.keys = m.hints(hint{"enter", "save it"}, hint{"esc", "back"})
	return s
}
