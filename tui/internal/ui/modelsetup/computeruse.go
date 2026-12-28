// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package modelsetup

import (
	"errors"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/computeruse"
	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/amd/gaia/tui/internal/ui/components"
)

// The optional computer-use step of first-run setup: off unless the person
// picks a level and types the confirmation here. Who may raise the level is
// decided in internal/computeruse, the same rules `/computer-use` follows.

// ComputerUseStep is what the host knows that the step needs.
type ComputerUseStep struct {
	// Native reports whether gaiacpp is the agent that will answer.
	Native bool
	// Agent is the agent's name as the person reads it.
	Agent string
	// SetSwitch saves whether chat asks the agent for the computer-use tools.
	SetSwitch func(on bool) error
}

// computerUse is the step's state.
type computerUse struct {
	loaded bool
	// The offer is informational. Saving a higher level always checks again.
	loading       bool
	originChecked bool
	origin        string
	level         computeruse.Level
	cursor        int
	// asking is the level explained and awaiting the typed confirmation.
	asking computeruse.Level
	typed  string
	how    bool
	note   string
	failed bool
	// changed is set once the level or the switch was written.
	changed bool
}

const (
	titleComputerUse = "Computer use (optional)"
	computerUseLede  = "Lets GAIA change this PC for you, within the level you choose. Only you can turn it on."
)

// computerUseOfferKeyHint is the footer's hint for the key that opens the levels.
var computerUseOfferKeyHint = [2]string{"c", "computer use"}

// NewComputerUse is the step alone, for chatModel: the line setup's Ready
// screen shows, c for the levels, enter or esc to go on. It sends FinishedMsg.
func NewComputerUse(step ComputerUseStep, chatModel string, motion Motion) Model {
	m := New(nil, Options{Mode: ModeComputerUse, Motion: motion, ComputerUse: &step})
	m.scr, m.busy, m.ticking = scrComputerUseOffer, "", false
	m.sel.chat = chatModel
	return m.loadComputerUse()
}

// OfferComputerUse prepares the step on a Bubble Tea command. The caller
// displays this very model, so checking the process tree happens just once.
func OfferComputerUse(step ComputerUseStep, chatModel string, motion Motion) (*Model, string) {
	m := NewComputerUse(step, chatModel, motion)
	if m.cu.level != computeruse.Off {
		return nil, ""
	}
	line, open := m.computerUseOffer()
	if !open {
		return nil, line
	}
	return &m, ""
}

// offersComputerUse reports whether this mode has the step.
func (m Model) offersComputerUse() bool {
	return m.opts.Mode == ModeFirstRun || m.opts.Mode == ModeComputerUse
}

// computerUseHome is the screen the levels open from and return to.
func (m Model) computerUseHome() screen {
	if m.opts.Mode == ModeComputerUse {
		return scrComputerUseOffer
	}
	return scrReady
}

// computerUseOfferLines is the step's line as its home screen draws it.
func (m Model) computerUseOfferLines(width int) (lines []string, open bool) {
	line, open := m.computerUseOffer()
	if line == "" {
		return nil, false
	}
	style := dimStyle
	if m.cu.level != computeruse.Off {
		style = warnStyle
	}
	return components.IndentAll(wrapStyled(style, line, width), indentW), open
}

func (m Model) computerUseOfferKey(k string) (Model, tea.Cmd) {
	switch k {
	case "c":
		if _, open := m.computerUseOffer(); open {
			return m.openComputerUse(), nil
		}
	case "enter", "esc":
		changed := m.cu.changed
		return m, func() tea.Msg { return FinishedMsg{ComputerUseChanged: changed} }
	}
	return m, nil
}

func (m Model) computerUseOfferView(w int) (body, foot []string) {
	width := w - 2*indentW
	body = components.IndentAll(wrapStyled(dimStyle, computerUseLede, width), indentW)
	lines, open := m.computerUseOfferLines(width)
	body = append(append(body, ""), lines...)
	var keys [][2]string
	if open {
		keys = append(keys, computerUseOfferKeyHint)
	}
	return body, m.footer(w, append(keys, [2]string{"enter", "start chatting"}))
}

func (m Model) computerUseChatModel() string {
	if m.opts.Cloud || m.sel.cloud {
		return ""
	}
	return m.sel.chat
}

// computerUseBlocked is why a higher level cannot be chosen here, or "".
func (m Model) computerUseBlocked() string {
	step := m.opts.ComputerUse
	_, why := computeruse.Unavailable(m.computerUseChatModel(), step.Native)
	return computeruse.RaiseRefusal(why)
}

// computerUseOffer is the Ready screen's line on the step, and whether c opens it.
// Nothing is shown where computer use could not be turned on anyway, unless it is on.
func (m Model) computerUseOffer() (line string, open bool) {
	step := m.opts.ComputerUse
	if step == nil || !m.offersComputerUse() || !m.cu.loaded {
		return "", false
	}
	if m.cu.level != computeruse.Off {
		return "Computer use is on: " + computeruse.Text[m.cu.level].Name + ". Press c to change it or turn it off.", true
	}
	if _, why := computeruse.Unavailable(m.computerUseChatModel(), step.Native); why != "" || computeruse.Simulated() {
		return "", false
	}
	if !m.cu.originChecked {
		return "", false
	}
	if why := m.cu.origin; why != "" {
		return "Optional: computer use is off and can't be turned on here. " + why, false
	}
	return "Optional: GAIA can change this PC's settings for you (computer use). It is off. " +
		"Press c to choose a level, or enter to leave it off.", true
}

type computerUseLoaded struct {
	step  *ComputerUseStep
	state computerUse
}

// Once Ready, read the saved level and check the caller outside the UI loop.
func (m Model) startComputerUseCheck(cmd tea.Cmd) (Model, tea.Cmd) {
	if m.opts.ComputerUse == nil || m.cu.loading || m.scr != m.computerUseHome() || !m.offersComputerUse() {
		return m, cmd
	}
	// A compact model can finish setup before the user chooses a larger one.
	// Reading the level alone does not establish who started the terminal.
	if m.cu.loaded && (m.cu.originChecked || !m.needsComputerUseCheck()) {
		return m, cmd
	}
	m.cu.loading = true
	return m, tea.Batch(cmd, func() tea.Msg {
		return computerUseLoaded{step: m.opts.ComputerUse, state: m.loadComputerUse().cu}
	})
}

func (m Model) needsComputerUseCheck() bool {
	why, _ := computeruse.Unavailable(m.computerUseChatModel(), m.opts.ComputerUse.Native)
	return m.cu.level == computeruse.Off && why == computeruse.Available && !computeruse.Simulated()
}

// Called on a command, never during rendering. Store failures are treated as
// off here, just as in the check performed by the agent.
func (m Model) loadComputerUse() Model {
	m.cu = computerUse{loaded: true, level: computeruse.Off}
	if !computeruse.Supported() {
		return m
	}
	if level, err := computeruse.Saved().Load(); err == nil {
		m.cu.level = level
	}
	if m.needsComputerUseCheck() {
		m.cu.origin = computeruse.NotByAPerson()
		m.cu.originChecked = true
	}
	return m
}

func (m Model) openComputerUse() Model {
	m.scr = scrComputerUse
	m.cu.asking, m.cu.typed, m.cu.note, m.cu.failed, m.cu.how = "", "", "", false, false
	for i, l := range computeruse.Levels {
		if l == m.cu.level {
			m.cu.cursor = i
		}
	}
	return m
}

func (m Model) computerUseKey(msg tea.KeyMsg) (Model, tea.Cmd) {
	k := msg.String()
	if m.cu.asking != "" {
		switch msg.Type {
		case tea.KeyEsc:
			m.cu.note, m.cu.failed = "Left as it is: "+computeruse.Text[m.cu.level].Name+".", false
			m.cu.asking, m.cu.typed = "", ""
		case tea.KeyBackspace:
			if r := []rune(m.cu.typed); len(r) > 0 {
				m.cu.typed = string(r[:len(r)-1])
			}
		case tea.KeyEnter:
			return m.confirmComputerUse(), nil
		case tea.KeyRunes, tea.KeySpace:
			m.cu.typed += string(msg.Runes)
			m.cu.note = ""
		}
		return m, nil
	}
	switch k {
	case "up", "k":
		if m.cu.cursor > 0 {
			m.cu.cursor--
		}
	case "down", "j":
		if m.cu.cursor < len(computeruse.Levels)-1 {
			m.cu.cursor++
		}
	case "?":
		m.cu.how = !m.cu.how
	case "enter":
		return m.chooseComputerUse(computeruse.Levels[m.cu.cursor]), nil
	case "esc":
		m.scr = m.computerUseHome()
	}
	return m, nil
}

// chooseComputerUse acts on a picked level: lower or off at once, higher only
// as far as the explanation and the wait for a typed confirmation.
func (m Model) chooseComputerUse(wanted computeruse.Level) Model {
	step := m.opts.ComputerUse
	m.cu.note, m.cu.failed = "", false
	// Another session might have turned access off since Ready. A stale
	// display is never authority to save a higher level without confirmation.
	store := computeruse.Saved()
	if level, err := store.Load(); err == nil {
		m.cu.level = level
	} else if wanted != computeruse.Off {
		m.cu.level = computeruse.Off
	}
	if m.cu.level.Allows(wanted) {
		if wanted == m.cu.level {
			m.cu.note = "Computer use is already " + computeruse.Text[wanted].Name + "."
			return m
		}
		var err error
		if wanted == computeruse.Off {
			err = computeruse.TurnOff(store, step.SetSwitch)
		} else {
			err = store.Save(wanted)
		}
		var switchErr *computeruse.SwitchError
		if err != nil && !errors.As(err, &switchErr) {
			m.cu.note, m.cu.failed = computeruse.SaveError(err)+" Computer use is still "+computeruse.Text[m.cu.level].Name+".", true
			return m
		}
		m.cu.level, m.cu.changed = wanted, true
		m.cu.note = "[✓] Computer use: " + computeruse.Text[wanted].Name + "."
		if err != nil {
			m.cu.note, m.cu.failed = m.cu.note+" But chat's setting could not be saved: "+err.Error()+".", true
		}
		return m
	}
	if why := m.computerUseBlocked(); why != "" {
		m.cu.note, m.cu.failed = why, true
		return m
	}
	m.cu.asking, m.cu.typed = wanted, ""
	return m
}

// confirmComputerUse turns the asked level on, if what was typed is the confirmation.
func (m Model) confirmComputerUse() Model {
	step := m.opts.ComputerUse
	wanted := m.cu.asking
	if strings.ToLower(strings.TrimSpace(m.cu.typed)) != computeruse.ConfirmWord {
		m.cu.typed = ""
		m.cu.note, m.cu.failed = "Type "+computeruse.ConfirmWord+" to turn it on, or press esc to leave it as it is.", false
		return m
	}
	m.cu.asking, m.cu.typed = "", ""
	// Asked again: what was true when the level was explained may not be now.
	if why := m.computerUseBlocked(); why != "" {
		m.cu.note, m.cu.failed = why, true
		return m
	}
	err := computeruse.TurnOn(computeruse.Saved(), wanted, step.SetSwitch)
	var switchErr *computeruse.SwitchError
	switch {
	case errors.As(err, &switchErr):
		m.cu.level, m.cu.changed = wanted, true
		m.cu.note, m.cu.failed = "The level is saved, but chat could not be set to use it: "+err.Error()+
			". In chat, /computer-use "+string(wanted)+" tries again.", true
		return m
	case err != nil:
		m.cu.note, m.cu.failed = computeruse.SaveError(err)+" Nothing was changed.", true
		return m
	}
	m.cu.level, m.cu.changed = wanted, true
	m.scr = m.computerUseHome()
	return m
}

func (m Model) computerUseView(w int) (body, foot []string) {
	width := w - 2*indentW
	body = append(body, components.IndentAll(wrapStyled(dimStyle, computerUseLede, width), indentW)...)
	body = append(body, "")
	for i, l := range computeruse.Levels {
		cursor, marker, style := "  ", "○", textStyle
		if l == m.cu.level {
			marker = "●"
		}
		if i == m.cu.cursor && m.cu.asking == "" {
			cursor, style = "> ", focusStyle
		}
		text := computeruse.Text[l]
		// Wrapping drops leading spaces, so the marker column is added after it.
		for n, line := range textutil.Wrap(text.Name+": "+text.What, width-4) {
			lead := cursor + marker + " "
			if n > 0 {
				lead = "    "
			}
			body = append(body, components.Pad(style.Render(lead+line)))
		}
	}
	if m.cu.asking != "" {
		body = append(body, "")
		for _, line := range computeruse.Explain(m.cu.asking, m.opts.ComputerUse.Agent) {
			body = append(body, components.IndentAll(wrapStyled(warnStyle, line, width), indentW)...)
		}
		body = append(body, "")
		body = append(body, components.IndentAll(wrapStyled(textStyle,
			"Type "+computeruse.ConfirmWord+" and press enter to turn it on.", width), indentW)...)
		body = append(body, components.Pad(textStyle.Render("> "+m.cu.typed+"▌")))
	}
	if m.cu.note != "" {
		style := okStyle
		if m.cu.failed {
			style = failStyle
		} else if !strings.HasPrefix(m.cu.note, "[") {
			style = dimStyle
		}
		body = append(body, "")
		body = append(body, components.IndentAll(wrapStyled(style, m.cu.note, width), indentW)...)
	}
	if m.cu.how {
		body = append(body, "")
		for _, line := range computeruse.HowLines {
			body = append(body, components.IndentAll(wrapStyled(dimStyle, line, width), indentW)...)
		}
	}
	if m.cu.asking != "" {
		return body, m.footer(w, [][2]string{{"enter", "turn it on"}, {"esc", "leave it as it is"}})
	}
	return body, m.footer(w, [][2]string{{"↑/↓", "move"}, {"enter", "choose"}, {"?", "how it works"}, {"esc", "back"}})
}
