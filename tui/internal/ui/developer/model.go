// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package developer

import (
	"fmt"
	"strings"

	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/theme"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
)

// ClosedMsg reports the user left the screen.
type ClosedMsg struct{}

// Launch is what this launch of the terminal UI was started with. These are
// flags, not saved settings: the screen shows them and how to turn each on.
type Launch struct {
	// Diagnostics is --dev: the session log and an agent that logs at DEBUG.
	Diagnostics bool
	// TracePath is where --trace records every event, or "".
	TracePath string
	// ControlAPI is --control or --dev: a script can drive this session.
	ControlAPI bool
	// DeveloperMode is developer mode as asked for when this launch started,
	// which is what the agent it started was built with.
	DeveloperMode bool
}

var launch Launch

// SetLaunch records the launch's developer flags; the command line calls it once.
func SetLaunch(l Launch) { launch = l }

// Session is the chat the screen was opened from.
type Session struct {
	// ModelID is the model this chat runs on, "" before the agent has said.
	ModelID string
	// Native is true when the agent is gaiacpp, which has no developer mode.
	Native bool
}

// Store reads and saves the switch; tests replace it.
type Store struct {
	Read  func() preflight.DeveloperModeConfig
	Write func(bool) (string, error)
}

func defaultStore() Store {
	return Store{Read: preflight.ReadDeveloperMode, Write: preflight.WriteDeveloperMode}
}

// Model is the Developer screen.
type Model struct {
	store   Store
	session Session
	launch  Launch

	cfg    preflight.DeveloperModeConfig
	note   string
	failed bool

	width, height int
}

// New builds the screen for session at the given size.
func New(session Session, width, height int) Model {
	return newWith(defaultStore(), session, width, height)
}

func newWith(store Store, session Session, width, height int) Model {
	m := Model{store: store, session: session, launch: launch, width: width, height: height}
	m.cfg = store.Read()
	if m.cfg.Err != nil {
		m.note, m.failed = m.cfg.Err.Error(), true
	}
	return m
}

func (m Model) Init() tea.Cmd { return nil }

// Enabled reports developer mode as the screen last read or saved it.
func (m Model) Enabled() bool { return m.cfg.Enabled }

func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch v := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = v.Width, v.Height
	case tea.KeyMsg:
		switch v.String() {
		case "ctrl+c":
			return m, tea.Quit
		case "esc", "q":
			return m, func() tea.Msg { return ClosedMsg{} }
		case " ", "enter":
			return m.toggle(), nil
		}
	}
	return m, nil
}

func (m Model) toggle() Model {
	if m.cfg.Locked {
		m.note, m.failed = fmt.Sprintf(
			"%s decides developer mode for this launch. Start GAIA without it (and without --developer-mode) to use the switch.",
			preflight.DeveloperModeEnv), true
		return m
	}
	next := !m.cfg.Enabled
	path, err := m.store.Write(next)
	if err != nil {
		m.note, m.failed = "Could not save developer mode: "+err.Error(), true
		return m
	}
	m.cfg.Enabled, m.cfg.Path, m.cfg.Err = next, path, nil
	m.failed = false
	m.note = fmt.Sprintf("Saved in %s. Restart GAIA to apply it to this session; `gaia-cli --resume` reopens it.", path)
	return m
}

// state is the one line under the switch: off, loaded, or what holds it back.
// The agent loads developer mode once, as it starts, so the launch's value and
// not the saved one says what this session has.
func (m Model) state() (string, bool) {
	loaded := m.launch.DeveloperMode
	switch {
	case !m.cfg.Enabled && loaded:
		return "Off from the next launch. This session keeps it until GAIA is restarted.", false
	case !m.cfg.Enabled:
		return "Off.", false
	case m.session.Native:
		return "On, but not running: gaiacpp can't work on GAIA's code. Switch with /agent gaiapy.", true
	case m.session.ModelID != "" && !IsDeveloperModel(m.session.ModelID):
		return fmt.Sprintf("On, but not running: this chat is on %s. Developer mode needs %s; switch with /model %s.",
			m.session.ModelID, RequiredModelLabel, RecommendedModel), true
	case !loaded:
		return "On from the next launch: restart GAIA to load it.", false
	}
	return "On. It runs in sessions started on " + RequiredModelLabel + ".", false
}

func onOff(on bool) string {
	if on {
		return "on "
	}
	return "off"
}

func (m Model) View() string {
	w := max(1, m.width-4)
	title := lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright)
	muted := lipgloss.NewStyle().Foreground(theme.Dim)
	warn := lipgloss.NewStyle().Foreground(theme.Warning)

	box := "[ ]"
	if m.cfg.Enabled {
		box = "[x]"
	}
	lines := []string{title.Render("Developer"), "", title.Render("› " + box + " Developer mode")}
	state, blocked := m.state()
	stateStyle := lipgloss.NewStyle()
	if blocked {
		stateStyle = warn
	}
	lines = append(lines, hang(stateStyle, "      ", "      ", state, w)...)
	if m.cfg.Locked {
		lines = append(lines, hang(muted, "      ", "      ", "Set by "+preflight.DeveloperModeEnv+" for this launch.", w)...)
	}
	lines = append(lines, "")
	for i, l := range []string{
		"Lets GAIA work on its own code: describe a bug or an improvement in chat, and GAIA investigates it in a separate copy of its source.",
		"Nothing is shared with a coding app until you approve exactly what is sent.",
		"Runs only when the chat model is " + RequiredModelLabel + ", with the gaiapy agent.",
		"Leave it off for everyday use: it adds tools and a longer prompt to every chat.",
	} {
		first := "  "
		if i == 0 {
			first = "ⓘ "
		}
		lines = append(lines, hang(muted, first, "  ", l, w)...)
	}
	trace := "off   start with --trace"
	if m.launch.TracePath != "" {
		trace = "on    " + m.launch.TracePath
	}
	lines = append(lines, "", title.Render("This launch"),
		"  Diagnostics log   "+onOff(m.launch.Diagnostics)+"   "+hintFor(m.launch.Diagnostics, "--dev", "~/.gaia/logs/gaia-tui.log"),
		"  Event trace       "+trace,
		"  Control API       "+onOff(m.launch.ControlAPI)+"   "+hintFor(m.launch.ControlAPI, "--control", "a script can drive this session"),
	)
	if m.note != "" {
		style := lipgloss.NewStyle().Foreground(theme.Success)
		if m.failed {
			style = warn
		}
		lines = append(lines, "")
		lines = append(lines, hang(style, "", "", m.note, w)...)
	}

	hint := "space turn developer mode on or off · esc close"
	if w < 50 {
		hint = "space on/off · esc"
	}
	var wrapped []string
	for _, line := range lines {
		wrapped = append(wrapped, strings.Split(ansi.Wrap(line, w, ""), "\n")...)
	}
	budget := max(1, m.height-4)
	if len(wrapped) > budget {
		// The switch and its state sit at the top; a short window loses the tail.
		wrapped = wrapped[:budget]
	}
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(append(wrapped, "", ansi.Truncate(hint, w, "…")), "\n"))
}

// hang wraps text to width w with first before its first line and rest before
// the others, so a wrapped line stays under the text it continues.
func hang(style lipgloss.Style, first, rest, text string, w int) []string {
	room := max(1, w-ansi.StringWidth(rest))
	var out []string
	for i, l := range strings.Split(ansi.Wrap(text, room, ""), "\n") {
		lead := rest
		if i == 0 {
			lead = first
		}
		out = append(out, style.Render(lead+l))
	}
	return out
}

func hintFor(on bool, flag, when string) string {
	if on {
		return when
	}
	return "start with " + flag
}
