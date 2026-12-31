// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package skillpanel is the chat's full-screen view of added skills: the list,
// the review of a package before it is added, and a skill's setup and level.
package skillpanel

import (
	"context"
	"errors"
	"strings"
	"sync/atomic"
	"time"

	"github.com/charmbracelet/bubbles/textinput"
	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/browser"
	"github.com/amd/gaia/tui/internal/client"
)

// ClosedMsg reports the user left the view. Say and Failed are a line for the chat.
type ClosedMsg struct{ Say, Failed string }

// ChangedMsg reports the added skills changed, so the chat lists them again.
type ChangedMsg struct{}

// SignedInMsg reports the sign-in a chat step was waiting for is done.
type SignedInMsg struct{ Skill string }

type page int

const (
	pageList page = iota
	pageReview
	pageShow
	pageSetup
	pageRaise
	pageEntry
	pageRemove
)

const (
	callTimeout = 90 * time.Second
	addTimeout  = 5 * time.Minute
	// watchFor is how many reads a test without a step of its own is given.
	watchFor = 60
	// maxMissed is how many polls in a row may fail before following stops.
	maxMissed = 5
)

// pollEvery is how often a running review or setup step is read again. A var so
// tests need not wait it out.
var pollEvery = time.Second

var openLink = browser.Open

// Model is the view. The chat keeps it after esc, so a review or a setup under
// way is where the user left it.
type Model struct {
	id            uint64
	mgr           client.SkillManager
	width, height int
	// others are the skills this chat can run, added or not.
	others []string

	stack       []page
	row, scroll int
	busy        string
	err         string
	note        string

	skills []client.AddedSkill
	listed bool

	// The package under review.
	typed    string
	source   client.SkillSource
	preview  *client.SkillPreview
	checks   map[string]client.SkillCheck
	filesOff bool
	missed   int

	// The skill on screen.
	name     string
	access   *client.SkillAccess
	activity []client.SkillActivityLine
	setup    *client.SkillSetup
	looked   bool
	moved    bool
	polling  bool
	// watch counts the reads left to see a test end that no step shows; since is
	// when the skill was last tested before it.
	watch int
	since string
	// forCard is set while a chat step waits for this skill's sign-in. begun is
	// set once the view has started it, and asked once the daemon has.
	forCard, begun, asked bool

	input  textinput.Model
	entry  client.SkillStep
	secret bool
}

var lastID atomic.Uint64

// New is the view with nothing on it; an Open method picks what it shows.
func New(mgr client.SkillManager, width, height int) Model {
	return Model{id: lastID.Add(1), mgr: mgr, width: width, height: height, checks: map[string]client.SkillCheck{}}
}

func (m Model) Init() tea.Cmd { return nil }

// from marks a message this view sent itself.
type from struct{ panel uint64 }

func (f from) owner() uint64 { return f.panel }

// Owns reports a message only this view reads, which it needs while closed too.
func Owns(msg tea.Msg) bool {
	_, mine := msg.(interface{ owner() uint64 })
	return mine
}

type (
	listMsg struct {
		from
		skills []client.AddedSkill
		err    error
	}
	previewMsg struct {
		from
		source  client.SkillSource
		preview client.SkillPreview
		err     error
	}
	checkMsg struct {
		from
		id    string
		check client.SkillCheck
		err   error
	}
	addedMsg struct {
		from
		result client.SkillAddResult
		err    error
	}
	accessMsg struct {
		from
		name   string
		access client.SkillAccess
		set    bool
		err    error
	}
	activityMsg struct {
		from
		name  string
		lines []client.SkillActivityLine
		err   error
	}
	setupMsg struct {
		from
		name   string
		action string
		setup  client.SkillSetup
		err    error
	}
	removedMsg struct {
		from
		name string
		err  error
	}
	filesOnMsg struct {
		from
		err error
	}
	waitingMsg struct {
		from
		setup client.SkillSetup
		step  client.SkillStep
		found bool
		err   error
	}
	pollCheckMsg struct {
		from
		id string
	}
	pollSetupMsg struct {
		from
		name string
	}
	openedMsg struct {
		from
		err error
	}
)

func call[T any](limit time.Duration, do func(context.Context) T) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), limit)
		defer cancel()
		return do(ctx)
	}
}

func (m Model) listCmd() tea.Cmd {
	mgr, me := m.mgr, from{m.id}
	return call(callTimeout, func(ctx context.Context) listMsg {
		skills, err := mgr.AddedSkills(ctx)
		return listMsg{from: me, skills: skills, err: err}
	})
}

func (m Model) previewCmd() tea.Cmd {
	mgr, me, src := m.mgr, from{m.id}, m.source
	return call(addTimeout, func(ctx context.Context) previewMsg {
		p, err := mgr.PreviewSkills(ctx, src)
		return previewMsg{from: me, source: src, preview: p, err: err}
	})
}

func (m Model) accessCmd(name string) tea.Cmd {
	mgr, me := m.mgr, from{m.id}
	return call(callTimeout, func(ctx context.Context) accessMsg {
		a, err := mgr.SkillAccess(ctx, name)
		return accessMsg{from: me, name: name, access: a, err: err}
	})
}

func (m Model) levelCmd(level string, confirmed bool) tea.Cmd {
	mgr, me, name := m.mgr, from{m.id}, m.name
	return call(callTimeout, func(ctx context.Context) accessMsg {
		a, err := mgr.SetSkillLevel(ctx, name, level, confirmed)
		return accessMsg{from: me, name: name, access: a, set: true, err: err}
	})
}

func (m Model) activityCmd(name string) tea.Cmd {
	mgr, me := m.mgr, from{m.id}
	return call(callTimeout, func(ctx context.Context) activityMsg {
		lines, err := mgr.SkillActivity(ctx, name)
		return activityMsg{from: me, name: name, lines: lines, err: err}
	})
}

func (m Model) setupCmd(name string) tea.Cmd {
	mgr, me := m.mgr, from{m.id}
	return call(callTimeout, func(ctx context.Context) setupMsg {
		s, err := mgr.SkillSetup(ctx, name)
		return setupMsg{from: me, name: name, setup: s, err: err}
	})
}

func (m Model) actCmd(do client.SkillSetupAction) tea.Cmd {
	mgr, me, name := m.mgr, from{m.id}, m.name
	return call(callTimeout, func(ctx context.Context) setupMsg {
		s, err := mgr.ActOnSkillSetup(ctx, name, do)
		if err != nil && do.Token != "" {
			// No answer may carry the token back onto the screen.
			err = errors.New(strings.ReplaceAll(err.Error(), do.Token, "…"))
		}
		return setupMsg{from: me, name: name, action: do.Action, setup: s, err: err}
	})
}

// -- opening -------------------------------------------------------------------

func (m Model) at(pages ...page) Model {
	m.stack = pages
	m.row, m.scroll, m.busy, m.err, m.note = 0, 0, "", "", ""
	m.forCard, m.begun, m.asked = false, false, false
	return m
}

func (m Model) about(name string) Model {
	if m.name != name {
		m.name, m.access, m.activity, m.setup, m.looked = name, nil, nil, nil, false
	}
	m.moved, m.watch = false, 0
	return m
}

// Resize fits the view to the window.
func (m Model) Resize(width, height int) Model {
	m.width, m.height = width, height
	return m.fit()
}

// OpenList shows every added skill; others are every skill this chat can run.
func (m Model) OpenList(others []string) (Model, tea.Cmd) {
	m = m.at(pageList)
	m.others, m.listed = others, false
	return m, m.listCmd()
}

// OpenReview shows what a zip or folder on this PC holds. The same source opens
// where it was left.
func (m Model) OpenReview(typed string, src client.SkillSource) (Model, tea.Cmd) {
	same := m.source == src && m.preview != nil && m.missed < maxMissed
	m = m.at(pageReview)
	if same {
		return m, nil
	}
	m.typed, m.source, m.preview, m.filesOff, m.missed = typed, src, nil, false, 0
	m.checks = map[string]client.SkillCheck{}
	m.busy = "Reading " + clean(typed) + "…"
	return m, m.previewCmd()
}

// OpenShow shows one added skill: whether it works, its level and what it did.
func (m Model) OpenShow(name string) (Model, tea.Cmd) {
	return m.at(pageShow).enterShow(name)
}

func (m Model) enterShow(name string) (Model, tea.Cmd) {
	m = m.about(name)
	return m, tea.Batch(m.listCmd(), m.accessCmd(name), m.activityCmd(name))
}

// OpenSetup shows a skill's checklist. forCard is a chat step waiting for its
// sign-in, which is started at once.
func (m Model) OpenSetup(name string, forCard bool) (Model, tea.Cmd) {
	m = m.at(pageSetup).about(name)
	m.forCard = forCard
	return m, m.setupCmd(name)
}

// OpenRaise asks before a skill may change things.
func (m Model) OpenRaise(name string) (Model, tea.Cmd) {
	m = m.at(pageRaise).about(name)
	m.access = nil
	return m, m.accessCmd(name)
}

// OpenRemove asks before a skill is deleted from this PC.
func (m Model) OpenRemove(name string) (Model, tea.Cmd) {
	m = m.at(pageRemove).about(name)
	m.access = nil
	return m, m.accessCmd(name)
}

// OpenToken goes to the setup step waiting for a token, of name or of any skill.
func (m Model) OpenToken(name string) (Model, tea.Cmd) {
	m = m.at(pageSetup).about(name)
	m.busy = "Looking for the step that needs a token…"
	mgr, me := m.mgr, from{m.id}
	return m, call(callTimeout, func(ctx context.Context) waitingMsg {
		names := []string{name}
		if name == "" {
			skills, err := mgr.AddedSkills(ctx)
			if err != nil {
				return waitingMsg{from: me, err: err}
			}
			names = names[:0]
			for _, s := range skills {
				names = append(names, s.Name)
			}
		}
		for _, n := range names {
			s, err := mgr.SkillSetup(ctx, n)
			if err != nil {
				return waitingMsg{from: me, err: err}
			}
			for _, step := range s.Steps {
				if step.Kind == "token" && open(step) && step.Live == nil {
					return waitingMsg{from: me, setup: s, step: step, found: true}
				}
			}
		}
		return waitingMsg{from: me}
	})
}

// -- reading answers -----------------------------------------------------------

func (m Model) page() page {
	if len(m.stack) == 0 {
		return pageList
	}
	return m.stack[len(m.stack)-1]
}

func (m Model) push(p page) Model {
	m.stack = append(append([]page(nil), m.stack...), p)
	m.row, m.scroll, m.err, m.note = 0, 0, "", ""
	return m
}

func closeWith(msg ClosedMsg) tea.Cmd { return func() tea.Msg { return msg } }

func changed() tea.Msg { return ChangedMsg{} }

// back leaves the page, or the view from its first page.
func (m Model) back() (Model, tea.Cmd) {
	if len(m.stack) < 2 {
		return m, closeWith(ClosedMsg{})
	}
	m.stack = m.stack[:len(m.stack)-1]
	m.row, m.scroll, m.err, m.note = 0, 0, "", ""
	if p := m.page(); p == pageList || p == pageShow {
		return m, m.listCmd()
	}
	return m, nil
}

func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	if mine, ok := msg.(interface{ owner() uint64 }); ok && mine.owner() != m.id {
		return m, nil
	}
	next, cmd := m.update(msg)
	return next.fit(), cmd
}

func (m Model) update(msg tea.Msg) (Model, tea.Cmd) {
	switch v := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = v.Width, v.Height
	case tea.KeyMsg:
		return m.key(v)

	case listMsg:
		m.listed = true
		if v.err != nil {
			m.err = v.err.Error()
			return m, nil
		}
		m.skills = v.skills

	case previewMsg:
		return m.gotPreview(v)

	case pollCheckMsg:
		if !m.reviewing(v.id) {
			return m, nil
		}
		mgr, me := m.mgr, from{m.id}
		return m, call(callTimeout, func(ctx context.Context) checkMsg {
			c, err := mgr.SkillCheck(ctx, v.id)
			return checkMsg{from: me, id: v.id, check: c, err: err}
		})

	case checkMsg:
		return m.gotCheck(v)

	case addedMsg:
		return m.added(v)

	case filesOnMsg:
		m.busy = ""
		if v.err != nil {
			m.err = v.err.Error()
			return m, nil
		}
		m.filesOff, m.busy = false, "Reading "+clean(m.typed)+"…"
		return m, m.previewCmd()

	case accessMsg:
		return m.gotAccess(v)

	case removedMsg:
		if v.name != m.name {
			return m, nil
		}
		m.busy = ""
		if v.err != nil {
			m.err = v.err.Error()
			return m, nil
		}
		m.name, m.access, m.activity, m.setup = "", nil, nil, nil
		say := clean(v.name) + " was removed."
		if len(m.stack) == 1 {
			return m, tea.Batch(closeWith(ClosedMsg{Say: say}), changed)
		}
		next, list := m.OpenList(m.others)
		next.note = say
		return next, tea.Batch(list, changed)

	case activityMsg:
		if v.name != m.name {
			return m, nil
		}
		if v.err != nil {
			m.err = v.err.Error()
			return m, nil
		}
		m.activity = v.lines

	case setupMsg:
		return m.gotSetup(v)

	case pollSetupMsg:
		if v.name != m.name {
			m.polling = false
			return m, nil
		}
		return m, m.setupCmd(v.name)

	case waitingMsg:
		m.busy = ""
		switch {
		case v.err != nil:
			return m, closeWith(ClosedMsg{Failed: v.err.Error()})
		case !v.found:
			return m, closeWith(ClosedMsg{Failed: "No skill is waiting for a token. /skills lists your skills."})
		}
		m = m.about(v.setup.Name)
		m.setup, m.looked = &v.setup, true
		m.row = m.firstOpen()
		return m.enterText(v.step, true), nil

	case openedMsg:
		if v.err != nil {
			m.err = "The browser didn't open: " + v.err.Error()
		}
	}
	return m, nil
}

func (m Model) gotPreview(v previewMsg) (Model, tea.Cmd) {
	if v.source != m.source {
		return m, nil
	}
	m.busy = ""
	if v.err != nil {
		if m.filesOff = client.IsSkillFilesOff(v.err); !m.filesOff {
			m.err = v.err.Error()
		}
		return m, nil
	}
	m.preview, m.filesOff = &v.preview, false
	var polls []tea.Cmd
	for _, sk := range v.preview.Skills {
		if sk.CheckID != "" && running(sk.Safety) {
			polls = append(polls, m.pollCheck(sk.CheckID))
		}
	}
	return m, tea.Batch(polls...)
}

func (m Model) gotCheck(v checkMsg) (Model, tea.Cmd) {
	if !m.reviewing(v.id) {
		return m, nil
	}
	if v.err != nil {
		if m.missed++; m.missed < maxMissed {
			return m, m.pollCheck(v.id)
		}
		m.err = v.err.Error()
		return m, nil
	}
	m.missed = 0
	checks := map[string]client.SkillCheck{}
	for id, c := range m.checks {
		checks[id] = c
	}
	checks[v.id] = v.check
	m.checks = checks
	if !v.check.Done {
		return m, m.pollCheck(v.id)
	}
	return m, nil
}

func (m Model) pollCheck(id string) tea.Cmd {
	me := from{m.id}
	return tea.Tick(pollEvery, func(time.Time) tea.Msg { return pollCheckMsg{from: me, id: id} })
}

// reviewing reports whether id is still a check of the package on screen.
func (m Model) reviewing(id string) bool {
	if m.preview == nil {
		return false
	}
	for _, sk := range m.preview.Skills {
		if sk.CheckID == id {
			return true
		}
	}
	return false
}

func (m Model) added(v addedMsg) (Model, tea.Cmd) {
	m.busy = ""
	if v.err != nil {
		if m.filesOff = client.IsSkillFilesOff(v.err); !m.filesOff {
			m.err = v.err.Error()
		}
		return m, nil
	}
	var failed []string
	for _, sk := range m.preview.Skills {
		if why := v.result.Failed[sk.Name]; why != "" {
			failed = append(failed, clean(sk.Name)+" wasn't added: "+clean(why))
		}
	}
	if len(v.result.Added) == 0 {
		if m.err = strings.Join(failed, " "); m.err == "" {
			m.err = "Nothing was added."
		}
		return m, nil
	}
	m.preview, m.source = nil, client.SkillSource{}
	if len(v.result.Added) > 1 || len(failed) > 0 {
		var names []string
		for _, a := range v.result.Added {
			names = append(names, clean(a.Name))
		}
		next, list := m.OpenList(m.others)
		next.note = strings.TrimSpace("Added " + strings.Join(names, ", ") + ". Pick one to set it up. " + strings.Join(failed, " "))
		return next, tea.Batch(list, changed)
	}
	m = m.at(pageList, pageSetup)
	// Read afresh: a replaced skill's old checklist is not this one's.
	m.name = ""
	m = m.about(v.result.Added[0].Name)
	return m, tea.Batch(m.setupCmd(m.name), changed)
}

func (m Model) gotAccess(v accessMsg) (Model, tea.Cmd) {
	if v.name != m.name {
		return m, nil
	}
	m.busy = ""
	raising := m.page() == pageRaise
	if v.err != nil {
		if (raising || m.page() == pageRemove) && m.access == nil {
			return m, closeWith(ClosedMsg{Failed: v.err.Error()})
		}
		m.err = v.err.Error()
		return m, nil
	}
	m.access = &v.access
	if !v.set {
		if raising && v.access.Level == client.SkillReadWrite {
			return m, closeWith(ClosedMsg{Say: clean(v.name) + " can already change things."})
		}
		return m, nil
	}
	say := LevelSaid(v.name, v.access.Level)
	if raising && len(m.stack) == 1 {
		return m, tea.Batch(closeWith(ClosedMsg{Say: say}), changed)
	}
	cmd := m.listCmd()
	if raising {
		m, cmd = m.back()
	}
	m.note = say
	return m, tea.Batch(cmd, changed)
}

// -- setup ---------------------------------------------------------------------

func open(s client.SkillStep) bool { return s.State != "done" && s.State != "skipped" }

// cardStep is the sign-in a waiting chat step needs: one that is not in order,
// else the last one that was.
func (m Model) cardStep() (int, bool) {
	found := -1
	for i, s := range m.setup.Steps {
		if s.Kind != "sign_in" && s.Kind != "token" || s.State == "skipped" {
			continue
		}
		if found < 0 || open(s) || !open(m.setup.Steps[found]) {
			found = i
		}
	}
	return found, found >= 0
}

func (m Model) gotSetup(v setupMsg) (Model, tea.Cmd) {
	if v.name != m.name {
		return m, nil
	}
	if v.action != "" {
		m.busy = ""
	}
	if v.err != nil {
		m.err = v.err.Error()
		if v.action == "" && m.polling {
			if m.missed++; m.missed < maxMissed {
				return m, m.pollSetup()
			}
			m.polling = false
		}
		return m, nil
	}
	m.missed = 0
	m.setup = &v.setup
	live, unfinished := false, false
	for _, s := range v.setup.Steps {
		live = live || s.Live != nil
		unfinished = unfinished || open(s)
	}
	if !m.moved {
		m.row = m.firstOpen()
	}

	var cmds []tea.Cmd
	if m.forCard {
		if v.action == "sign_in" || v.action == "token" {
			m.asked = true
		}
		at, ok := m.cardStep()
		if !ok {
			m.forCard = false
			m.err = clean(m.name) + " has no sign-in step. Sign in with its own command, then go back and carry on."
			return m, nil
		}
		step := m.setup.Steps[at]
		if !m.moved {
			m.row = at
		}
		switch {
		case step.Live != nil:
			m.begun, m.asked = true, true
		case m.asked && step.State == "done":
			m.forCard, m.polling = false, false
			signed := SignedInMsg{Skill: m.name}
			return m, func() tea.Msg { return signed }
		case !m.begun:
			m.begun, m.looked = true, true
			if step.Kind == "token" {
				return m.enterText(step, true), nil
			}
			cmds = append(cmds, m.actCmd(client.SkillSetupAction{Action: "sign_in", Step: step.ID}))
		}
	}
	if !m.looked {
		m.looked = true
		if unfinished && !live {
			m.busy = "Looking at what is already on this PC…"
			cmds = append(cmds, m.actCmd(client.SkillSetupAction{Action: "look"}))
		}
	}
	if v.action == "test" && !live {
		m.watch, m.since, m.note = watchFor, v.setup.Health.CheckedAt, "Testing…"
	} else if m.watch > 0 {
		if m.watch--; m.watch == 0 || v.setup.Health.CheckedAt != m.since {
			m.watch, m.note = 0, ""
		}
	}
	live = live || m.watch > 0
	switch {
	case live && (v.action == "" || !m.polling):
		m.polling = true
		cmds = append(cmds, m.pollSetup())
	case !live && v.action == "":
		m.polling = false
	}
	return m, tea.Batch(cmds...)
}

func (m Model) pollSetup() tea.Cmd {
	me, name := from{m.id}, m.name
	return tea.Tick(pollEvery, func(time.Time) tea.Msg { return pollSetupMsg{from: me, name: name} })
}

// firstOpen is the step to look at: one under way, else the first left to do.
func (m Model) firstOpen() int {
	for i, s := range m.setup.Steps {
		if s.Live != nil {
			return i
		}
	}
	for i, s := range m.setup.Steps {
		if open(s) {
			return i
		}
	}
	return max(0, len(m.setup.Steps)-1)
}

func (m Model) step() (client.SkillStep, bool) {
	if m.setup == nil || m.row < 0 || m.row >= len(m.setup.Steps) {
		return client.SkillStep{}, false
	}
	return m.setup.Steps[m.row], true
}

// enterText asks for one line: a token, or where a program is.
func (m Model) enterText(step client.SkillStep, secret bool) Model {
	row := m.row
	m = m.push(pageEntry)
	m.row, m.entry, m.secret = row, step, secret
	m.input = textinput.New()
	m.input.Prompt = "> "
	m.input.CharLimit = 8192
	if secret {
		// The control API returns the rendered frame, so a token is never in one.
		m.input.EchoMode = textinput.EchoPassword
		m.input.EchoCharacter = '•'
	}
	m.input.Focus()
	return m
}
