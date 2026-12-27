// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"os"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// Permission modes, cycled with Shift+Tab the way Claude Code cycles its own:
//
//	ask → accept edits → workspace → full access → ask
//
// A new session starts in accept edits where preflight.ReadStartMode allows it.
// "ask" prompts for every gated tool. "accept edits" lets file edits inside the
// workspace run unasked; commands and code still ask. "workspace" adds shell
// commands that start in the workspace, run inside an OS sandbox that can
// write only the workspace; everything else still asks. It is offered only by
// an agent that lists it (the status ping's permission_modes), and skipped
// otherwise. "full access" is the existing /full-access mode, and entering it
// keeps that mode's rule that turning it ON is deliberate: until full access
// has been confirmed once this session (or the session launched with it),
// Shift+Tab explains it and drops back to ask instead of switching it on.
// Leaving a mode is never gated.
type permissionMode int

const (
	modeAsk permissionMode = iota
	modeAcceptEdits
	modeWorkspace
	modeFullAccess
)

func (p permissionMode) label() string {
	switch p {
	case modeAcceptEdits:
		return "accept edits"
	case modeWorkspace:
		return "workspace"
	case modeFullAccess:
		return "full access"
	default:
		return "ask"
	}
}

// permissionMode is the mode the agent is actually in, derived from the flags
// the transport confirmed — never tracked separately, so it cannot drift.
func (m ChatModel) permissionMode() permissionMode {
	switch {
	case m.fullAccess:
		return modeFullAccess
	case m.workspace:
		return modeWorkspace
	case m.acceptEdits:
		return modeAcceptEdits
	default:
		return modeAsk
	}
}

// permissionModeHint is the one line a prompt shows about the mode.
func (m ChatModel) permissionModeHint() string {
	return "mode: " + m.permissionMode().label() + " · shift+tab to change"
}

// permissionModeStatus is the status-bar item naming the mode. Full access has
// its own, louder indicators (the banner and "/full-access off").
func (m ChatModel) permissionModeStatus() string {
	switch m.permissionMode() {
	case modeAcceptEdits:
		return "⏵⏵ accept edits (shift+tab)"
	case modeWorkspace:
		return "⏵⏵ workspace (shift+tab)"
	case modeFullAccess:
		return ""
	default:
		return "ask mode (shift+tab)"
	}
}

// cyclePermissionMode is Shift+Tab.
func (m ChatModel) cyclePermissionMode() (tea.Model, tea.Cmd) {
	var next tea.Model
	switch m.permissionMode() {
	case modeAsk:
		switch {
		case m.canAcceptEdits():
			next, _ = m.setAcceptEdits(true)
		case m.canWorkspace() && !startedTooBroad():
			// A transport with no accept-edits step (the daemon) goes on to the
			// next one it has.
			next, _ = m.setWorkspace(true)
		case m.canFullAccess():
			next, _ = m.toFullAccess()
		default:
			// With no control channel at all this reports why nothing changed.
			next, _ = m.setAcceptEdits(true)
		}
	case modeAcceptEdits:
		updated, _ := m.setAcceptEdits(false)
		cm := updated.(ChatModel)
		if cm.acceptEdits {
			// Could not leave accept edits; setAcceptEdits already said why.
			next = cm
			break
		}
		if cm.canWorkspace() && !startedTooBroad() {
			next, _ = cm.setWorkspace(true)
			break
		}
		next, _ = cm.toFullAccess()
	case modeWorkspace:
		updated, _ := m.setWorkspace(false)
		cm := updated.(ChatModel)
		if cm.workspace {
			// Could not leave workspace; setWorkspace already said why.
			next = cm
			break
		}
		next, _ = cm.toFullAccess()
	default:
		updated, _ := m.setFullAccess(false)
		next = updated
		// Out of full access always lands on ask, whatever was on before it.
		if cm := updated.(ChatModel); !cm.fullAccess && cm.acceptEdits {
			next, _ = cm.setAcceptEdits(false)
		}
		if cm := next.(ChatModel); !cm.fullAccess && cm.workspace {
			next, _ = cm.setWorkspace(false)
		}
	}
	cm := next.(ChatModel)
	cm.refreshConfirmationModeHint()
	return cm, nil
}

// toFullAccess is the full-access step of the cycle: on at once once unlocked
// this session, otherwise the existing explanation, leaving the mode on ask.
func (m ChatModel) toFullAccess() (tea.Model, tea.Cmd) {
	if !m.fullAccessUnlocked {
		return m.armFullAccess()
	}
	return m.setFullAccess(true)
}

// canAcceptEdits reports whether this connection can carry "accept edits".
func (m ChatModel) canAcceptEdits() bool {
	_, ok := m.client.(client.AcceptEditsSetter)
	return ok && livePermissionsAvailable(m.client)
}

// canFullAccess reports whether this connection can carry full access.
func (m ChatModel) canFullAccess() bool {
	_, ok := m.client.(client.FullAccessSetter)
	return ok && livePermissionsAvailable(m.client)
}

// refreshConfirmationModeHint keeps a prompt already on screen honest about the
// mode after a Shift+Tab.
func (m *ChatModel) refreshConfirmationModeHint() {
	if m.confirmation == nil {
		return
	}
	c := *m.confirmation
	c.SetModeHint(m.permissionModeHint())
	m.confirmation = &c
	m.updateViewport()
}

// setAcceptEdits turns "accept edits" on or off and tells the agent. Like
// setFullAccess, the local flag only follows a transport that confirmed it.
func (m ChatModel) setAcceptEdits(enabled bool) (tea.Model, tea.Cmd) {
	if m.acceptEdits == enabled {
		return m, nil
	}
	setter, ok := m.client.(client.AcceptEditsSetter)
	if !ok || !livePermissionsAvailable(m.client) {
		m.messages = append(m.messages, Message{
			Role: RoleError,
			Content: "This agent connection cannot change permission mode — " +
				"it has no control channel. Prompts stay on.",
		})
		m.updateViewport()
		return m, nil
	}
	if err := setter.SetAcceptEdits(enabled); err != nil {
		m.messages = append(m.messages, Message{
			Role:    RoleError,
			Content: "Could not change permission mode: " + err.Error(),
		})
		m.updateViewport()
		return m, nil
	}
	m.acceptEdits = enabled
	if enabled {
		m.messages = append(m.messages, Message{
			Role: RoleStatus,
			Content: "[✓] Accept edits on — file edits in this folder run without asking. " +
				"Commands, code and anything outside it still ask. Shift+Tab to change.",
		})
	}
	m.updateViewport()
	return m, nil
}

// StartInAcceptEdits puts a new session in accept edits where the connection
// can carry it. Said by the status bar, not the transcript.
func (m ChatModel) StartInAcceptEdits() ChatModel {
	if !m.CanStartInAcceptEdits() ||
		m.client.(client.AcceptEditsSetter).SetAcceptEdits(true) != nil {
		return m
	}
	m.acceptEdits = true
	return m
}

// CanStartInAcceptEdits reports whether nothing else chose a mode for this
// launch and the connection can carry accept edits.
func (m ChatModel) CanStartInAcceptEdits() bool {
	return m.permissionMode() == modeAsk && m.canAcceptEdits()
}

// trustProject is /trust: it remembers that the person trusts this project and
// gives the session the mode a trusted project starts in, without a restart.
func (m ChatModel) trustProject() (tea.Model, tea.Cmd) {
	return m.saveTrust(true)
}

func (m ChatModel) saveTrust(trusted bool) (tea.Model, tea.Cmd) {
	folder, err := os.Getwd()
	if err != nil {
		m.trustAsk = nil
		return m.statusNote("Could not tell which folder this session runs in: " + err.Error()), nil
	}
	project, err := preflight.SaveProjectTrust(folder, trusted, m.trustAsk)
	m.trustAsk = nil
	if errors.Is(err, preflight.ErrProjectChanged) {
		if next := preflight.ReadStartMode(folder).AskTrust; next != nil {
			m = m.AskingTrust(*next)
		}
		return m.statusNote("The project changed. GAIA did not save your answer. Saving files still asks first."), nil
	}
	if err != nil {
		return m.statusNote("Could not save your answer about this project: " + err.Error()), nil
	}
	if !trusted {
		return m.statusNote("Saving files asks first here, and GAIA won't load this project's instructions or skills. " +
			"To change that, type /trust."), nil
	}
	if project.AllowsEdits() {
		m = m.StartInAcceptEdits()
	}
	note := "[✓] Trusted " + project.Folder + ". " + components.ProjectGuidanceNote + " "
	if project.ToolServers {
		note += components.ToolServersNote + " "
	}
	switch mode := m.permissionMode(); mode {
	case modeAsk:
		note += "It still asks before saving files (Shift+Tab to change)."
	case modeAcceptEdits:
		note += "It saves files here without asking. Commands still ask."
	case modeWorkspace, modeFullAccess:
		note += "This session stays in " + mode.label() + " mode."
	}
	return m.statusNote(note + " gaia trust forget undoes it."), nil
}

// AskingTrust puts the question about project up before the first message. The
// session asks before saving until it is answered.
func (m ChatModel) AskingTrust(project preflight.UntrustedProject) ChatModel {
	m.trustAsk = &project
	return m
}

// handleTrustKey answers the start-up trust question. Only its own keys do
// anything, so a message typed too early can't end in an Enter that trusts.
func (m ChatModel) handleTrustKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	answer := strings.ToLower(msg.String())
	if msg.Paste || (answer != "y" && answer != "n" && answer != "esc") {
		return m, nil
	}
	if answer == "esc" {
		m.trustAsk = nil
		return m.statusNote("Saving files asks first in this session. To trust this project, type /trust."), nil
	}
	return m.saveTrust(answer == "y")
}

// WithModeOf carries the mode of the chat this one replaces, so restarting the
// agent never changes it. sameSession also carries that full access was
// confirmed; another chat explains it again.
func (m ChatModel) WithModeOf(old ChatModel, sameSession bool) ChatModel {
	m.fullAccessUnlocked = m.fullAccessUnlocked || (sameSession && old.fullAccessUnlocked)
	m.trustAsk = old.trustAsk
	switch old.permissionMode() {
	case modeAcceptEdits:
		return m.StartInAcceptEdits()
	case modeWorkspace:
		if s, ok := m.client.(client.WorkspaceSetter); ok && !m.workspace && s.SetWorkspace(true) == nil {
			m.workspace = true
		}
	case modeFullAccess:
		if m.canFullAccess() && !m.fullAccess && m.client.(client.FullAccessSetter).SetFullAccess(true) == nil {
			m.fullAccess = true
		}
	}
	return m
}

// InFullAccess and InWorkspace report the mode a replacement agent starts in.
func (m ChatModel) InFullAccess() bool { return m.fullAccess }
func (m ChatModel) InWorkspace() bool  { return m.workspace }
