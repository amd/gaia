// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"os"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// Workspace mode: the folder GAIA was started in, without asking.
//
// File edits there run unasked, and so do shell commands that start there,
// inside an OS sandbox (bubblewrap on Linux) that can write only that folder.
// Everything else asks, exactly as in ask mode. /workspace turns it on for the
// session; /workspace always also trusts the folder, so a later launch there
// starts in it (see preflight.ReadWorkspaceFolders).
//
// The mode is the agent's to offer: it lists it in the status ping's
// permission_modes. An agent that does not (an older build, the native one) is
// never sent the toggle, so the status bar can't claim a mode the agent is not
// in.

// workspaceMode is the mode's name in permission_modes.
const workspaceMode = "workspace"

// offersPermissionMode reports whether the agent listed mode in its status ping.
func (m ChatModel) offersPermissionMode(mode string) bool {
	for _, offered := range m.permissionModes {
		if offered == mode {
			return true
		}
	}
	return false
}

// canWorkspace reports whether this session can be put in workspace mode.
func (m ChatModel) canWorkspace() bool {
	if _, ok := m.client.(client.WorkspaceSetter); !ok || !livePermissionsAvailable(m.client) {
		return false
	}
	if r, ok := m.client.(client.WorkspaceReporter); ok {
		return r.SupportsWorkspace()
	}
	return m.offersPermissionMode(workspaceMode)
}

// workspaceCommandsAsk is why workspace mode's commands still ask on this PC,
// from the agent's status ping or, over the daemon, from the transport.
func (m ChatModel) workspaceCommandsAsk() string {
	if m.commandsAsk != "" {
		return m.commandsAsk
	}
	if r, ok := m.client.(client.WorkspaceReporter); ok {
		return r.WorkspaceCommandsAsk()
	}
	return ""
}

// startedTooBroad reports whether GAIA was started in a home folder or a drive
// root. Workspace mode never covers one (the agent won't sandbox it either),
// so Shift+Tab steps past the mode there and /workspace says why.
func startedTooBroad() bool {
	folder, err := os.Getwd()
	return err != nil || preflight.TooBroadForWorkspace(folder)
}

// commandsAskText words the agent's commands_ask code for the person.
func commandsAskText(code string) string {
	switch code {
	case "unsupported_os":
		return "GAIA has no sandbox for them on this operating system yet"
	case "not_installed":
		return "install bubblewrap (for example sudo apt install bubblewrap) to run them in the sandbox without asking"
	case "blocked":
		return "this PC doesn't allow the sandbox they would run in (unprivileged user namespaces may be off)"
	default:
		return code
	}
}

// workspaceUnavailable explains why workspace mode can't be turned on here.
func (m ChatModel) workspaceUnavailable() ChatModel {
	if _, ok := m.client.(client.WorkspaceSetter); !ok || !livePermissionsAvailable(m.client) {
		return m.statusNote("This agent connection cannot change permission mode — " +
			"it has no control channel. Prompts stay on.")
	}
	if r, ok := m.client.(client.WorkspaceReporter); ok {
		if why := r.WorkspaceUnavailableReason(); why != "" {
			return m.statusNote("Workspace mode isn't available: " + why + ".")
		}
	}
	return m.statusNote("Workspace mode isn't available with " + m.agentName +
		" yet: this agent doesn't offer it. Ask, accept edits and full access still work.")
}

// toWorkspace is /workspace: the mode, from whichever one is on now.
func (m ChatModel) toWorkspace() (tea.Model, tea.Cmd) {
	if m.workspace {
		return m.statusNote("Workspace mode is already on. /workspace off turns it off."), nil
	}
	if !m.canWorkspace() {
		return m.workspaceUnavailable(), nil
	}
	if folder, err := os.Getwd(); err == nil && preflight.TooBroadForWorkspace(folder) {
		return m.statusNote("Workspace mode covers the folder GAIA was started in, and " +
			folder + " is your home folder or a drive root, which holds everything you own. " +
			"Start GAIA in a project folder instead."), nil
	}
	cm := m
	if cm.fullAccess {
		updated, _ := cm.setFullAccess(false)
		cm = updated.(ChatModel)
		if cm.fullAccess {
			return cm, nil
		}
	}
	if cm.acceptEdits {
		updated, _ := cm.setAcceptEdits(false)
		cm = updated.(ChatModel)
		if cm.acceptEdits {
			return cm, nil
		}
	}
	if cm.auto {
		updated, _ := cm.setAuto(false)
		cm = updated.(ChatModel)
		if cm.auto {
			return cm, nil
		}
	}
	cm.wantsAuto = false
	next, _ := cm.setWorkspace(true)
	out := next.(ChatModel)
	out.refreshConfirmationModeHint()
	return out, nil
}

// setWorkspace turns workspace mode on or off and tells the agent. Like
// setAcceptEdits, the local flag only follows a transport that confirmed it.
func (m ChatModel) setWorkspace(enabled bool) (tea.Model, tea.Cmd) {
	if m.workspace == enabled {
		return m, nil
	}
	setter, ok := m.client.(client.WorkspaceSetter)
	if !ok || !livePermissionsAvailable(m.client) {
		return m.workspaceUnavailable(), nil
	}
	if err := setter.SetWorkspace(enabled); err != nil {
		return m.statusNote("Could not change permission mode: " + err.Error()), nil
	}
	m.workspace = enabled
	if !enabled {
		m.updateViewport()
		return m, nil
	}
	text := "[✓] Workspace on — file edits in this folder run without asking, and so do " +
		"commands that start here, in a sandbox that can change only this folder. " +
		"Anything outside it still asks. Shift+Tab to change, /workspace always to trust this folder."
	if ask := m.workspaceCommandsAsk(); ask != "" {
		text += "\n    Commands still ask: " + commandsAskText(ask) + "."
	}
	return m.statusNote(text), nil
}

// setWorkspaceTrust is /workspace always and /workspace never: whether a launch
// in this folder starts in workspace mode. Trusting also turns the mode on
// now; untrusting leaves this session alone, as /full-access never does.
func (m ChatModel) setWorkspaceTrust(trusted bool) (tea.Model, tea.Cmd) {
	folder, err := os.Getwd()
	if err != nil {
		return m.statusNote("Could not tell which folder this session runs in: " + err.Error()), nil
	}
	if trusted {
		if !m.canWorkspace() {
			return m.workspaceUnavailable(), nil
		}
		if preflight.TooBroadForWorkspace(folder) {
			return m.statusNote(folder + " is your home folder or a drive root, which holds " +
				"everything you own, so GAIA won't trust it as a workspace. Start GAIA in a " +
				"project folder instead."), nil
		}
	}
	path, err := preflight.SetWorkspaceTrust(folder, trusted)
	if err != nil {
		return m.statusNote("Could not save the setting: " + err.Error()), nil
	}
	if !trusted {
		note := "[✓] " + folder + " is no longer trusted: GAIA won't start in workspace mode " +
			"here (saved in " + path + ")."
		if m.workspace {
			note += "\n    It is still on for THIS session — /workspace off to stop it now."
		}
		return m.statusNote(note), nil
	}
	m = m.statusNote("[✓] Trusted " + folder + ": GAIA starts in workspace mode here from now on " +
		"(saved in " + path + "). /workspace never undoes it.")
	if m.workspace {
		return m, nil
	}
	return m.toWorkspace()
}

// reconcileLaunchWorkspace is the daemon's half of a launch in a trusted
// folder: its agent is only known once the startup probe lands, and one that
// has no workspace mode turns it straight back off, saying why, rather than
// leave the status bar claiming a mode the agent is not in.
func (m ChatModel) reconcileLaunchWorkspace() ChatModel {
	r, ok := m.client.(client.WorkspaceReporter)
	if !m.workspace || !ok || r.SupportsWorkspace() {
		return m
	}
	why := r.WorkspaceUnavailableReason()
	if setter, ok := m.client.(client.WorkspaceSetter); ok {
		// Turning it off is never refused.
		_ = setter.SetWorkspace(false)
	}
	m.workspace = false
	m = m.WithNotice("[!] Workspace mode is off: you trusted this folder, but " + why +
		". GAIA asks first, as in ask mode.")
	m.updateViewport()
	return m
}

// applyLaunchWorkspace reflects a launch in a trusted folder into the model, so
// the status bar names the mode from the first frame and says why it is on.
func (m ChatModel) applyLaunchWorkspace() ChatModel {
	type launchWorkspacer interface{ WorkspaceAtLaunch() bool }
	b, ok := m.client.(launchWorkspacer)
	if !ok || !b.WorkspaceAtLaunch() {
		return m
	}
	m.workspace = true
	m.messages = append(m.messages, Message{
		Role: RoleStatus,
		Content: "[✓] Workspace mode is on: you trusted this folder (/workspace always). " +
			"File edits here and commands that start here run without asking, commands in a sandbox.\n" +
			"    /workspace off for this session, or /workspace never to stop trusting the folder.",
		Startup: true,
	})
	return m
}
