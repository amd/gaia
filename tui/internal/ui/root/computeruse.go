// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// A first launch that picks its model at the gate goes straight to chat and
// never passes setup's Ready screen, so the optional computer-use step that
// screen carries is shown here instead: once per home, between gate and chat.
// The step itself, its words and who may turn it on are modelsetup's.

// Vars so tests need no config.json and no credential store.
var (
	computerUseStep      = preflight.ComputerUseStep
	computerUseOfferSeen = preflight.ComputerUseOfferSeen
	offerComputerUse     = modelsetup.OfferComputerUse
	// markComputerUseOfferSeen saves that the step was shown.
	markComputerUseOfferSeen = func() error {
		_, err := preflight.MarkComputerUseOfferSeen()
		return err
	}
)

// offerComputerUseOnce opens the step when this first launch picked its model
// at the gate and no launch of this home has shown it. Where a person cannot
// turn it on here, chat's first frame says why and the launch goes on.
func (m FlagshipModel) offerComputerUseOnce() (FlagshipModel, tea.Cmd) {
	if m.computerUseAsked || m.chat != nil || m.pending == nil || m.pending.ID != catalog.FlagshipID ||
		m.startupKind != chat.StartupPicked {
		return m, nil
	}
	m.computerUseAsked = true
	step := computerUseStep()
	if step == nil {
		return m, nil
	}
	seen, err := computerUseOfferSeen()
	if err != nil {
		m.say("Skipped the computer-use option: " + err.Error() + ". /computer-use shows it.")
		return m, nil
	}
	if seen {
		return m, nil
	}
	motion := modelsetup.Motion{}
	if m.pfOpts.Motion != nil {
		motion = *m.pfOpts.Motion
	}
	model := m.startupModel
	m.computerUseCheck = step
	return m, func() tea.Msg {
		panel, note := offerComputerUse(*step, model, motion)
		return checkedComputerUse{step, panel, note}
	}
}

type checkedComputerUse struct {
	step  *modelsetup.ComputerUseStep
	panel *modelsetup.Model
	note  string
}

func (m FlagshipModel) finishComputerUseCheck(result checkedComputerUse) (tea.Model, tea.Cmd) {
	if m.computerUseCheck == nil || m.computerUseCheck != result.step || !m.gateIsFor(catalog.FlagshipID) {
		return m, nil
	}
	m.computerUseCheck = nil
	if result.panel == nil {
		if result.note != "" {
			m.say(result.note)
		}
		return m.proceedFromGate()
	}
	if err := markComputerUseOfferSeen(); err != nil {
		m.say("GAIA couldn't save that you've seen the computer-use option, so it will show again next start: " +
			err.Error() + ". Check that ~/.gaia/config.json is writable.")
	}
	panel := *result.panel
	if m.width > 0 && m.height > 0 {
		panel, _ = panel.Update(tea.WindowSizeMsg{Width: m.width, Height: m.height})
	}
	m.computerUse = &panel
	return m, nil
}

// updateComputerUse routes a message while the step is on screen. The gate is
// still open behind it and keeps everything this does not take.
func (m FlagshipModel) updateComputerUse(msg tea.Msg) (tea.Model, tea.Cmd, bool) {
	switch msg := msg.(type) {
	case modelsetup.FinishedMsg:
		m.computerUse = nil
		next, cmd := m.proceedFromGate()
		return next, cmd, true
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
	case tea.KeyMsg:
		if msg.String() == "ctrl+c" {
			return m, nil, false
		}
	case tea.MouseMsg, preflight.ProceedMsg:
		// The gate already proceeded; nothing behind the step takes a click.
		return m, nil, true
	default:
		return m, nil, false
	}
	panel, cmd := m.computerUse.Update(msg)
	m.computerUse = &panel
	return m, cmd, true
}
