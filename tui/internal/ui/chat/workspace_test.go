// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// workspaceClient is a transport that can also carry workspace mode.
type workspaceClient struct {
	permissionClient
	workspaceCalls  []bool
	launchWorkspace bool
}

func (c *workspaceClient) SetWorkspace(enabled bool) error {
	if c.err != nil {
		return c.err
	}
	c.workspaceCalls = append(c.workspaceCalls, enabled)
	return nil
}

func (c *workspaceClient) WorkspaceAtLaunch() bool { return c.launchWorkspace }

var allModes = []string{"ask", "accept_edits", "workspace", "full_access"}

func workspaceModel(t *testing.T, modes []string) (ChatModel, *workspaceClient) {
	t.Helper()
	c := &workspaceClient{}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	m.permissionModes = modes
	return m, c
}

func lastNote(m ChatModel) string {
	if len(m.messages) == 0 {
		return ""
	}
	return m.messages[len(m.messages)-1].Content
}

// The agent names the modes it offers on its startup ping.
func TestTheStatusPingCarriesThePermissionModes(t *testing.T) {
	m, _ := workspaceModel(t, nil)
	m = feed(t, m, event.CanonicalStatusEvent{
		Type: "status", ModelID: "Gemma-4-E4B-it-GGUF", ModelDisplay: "Gemma",
		PermissionModes: allModes, CommandsAsk: "not_installed",
	})
	if !m.offersPermissionMode("workspace") || m.commandsAsk != "not_installed" {
		t.Fatalf("modes %v, commands_ask %q — want both taken from the ping", m.permissionModes, m.commandsAsk)
	}
}

// Shift+Tab: ask → accept edits → workspace → full access → ask.
func TestShiftTabCyclesThroughWorkspaceWhenTheAgentOffersIt(t *testing.T) {
	m, c := workspaceModel(t, allModes)
	t.Chdir(t.TempDir())
	m.resize()
	m.fullAccessUnlocked = true

	m = shiftTab(t, m) // accept edits
	m = shiftTab(t, m)
	if m.permissionMode() != modeWorkspace || len(c.workspaceCalls) != 1 || !c.workspaceCalls[0] {
		t.Fatalf("second Shift+Tab: mode %v, workspace calls %v — want workspace sent to the agent",
			m.permissionMode(), c.workspaceCalls)
	}
	if c.acceptEditsCalls[len(c.acceptEditsCalls)-1] {
		t.Error("accept edits must be turned off on the way to workspace")
	}
	if frame := plainFrame(m); !strings.Contains(frame, "⏵⏵ workspace (shift+tab)") {
		t.Errorf("workspace is not on the status bar:\n%s", frame)
	}

	m = shiftTab(t, m)
	if m.permissionMode() != modeFullAccess {
		t.Fatalf("third Shift+Tab: mode %v, want full access", m.permissionMode())
	}
	if c.workspaceCalls[len(c.workspaceCalls)-1] {
		t.Error("workspace must be turned off on the way to full access")
	}

	m = shiftTab(t, m)
	if m.permissionMode() != modeAsk {
		t.Errorf("fourth Shift+Tab: mode %v, want ask", m.permissionMode())
	}
}

// An agent that does not list the mode is never sent it.
func TestShiftTabSkipsWorkspaceForAnAgentWithoutIt(t *testing.T) {
	m, c := workspaceModel(t, nil)
	m.resize()
	m.fullAccessUnlocked = true
	m = shiftTab(t, m) // accept edits
	m = shiftTab(t, m)
	if m.permissionMode() != modeFullAccess || len(c.workspaceCalls) != 0 {
		t.Errorf("mode %v, workspace calls %v — want full access and no workspace", m.permissionMode(), c.workspaceCalls)
	}

	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if len(c.workspaceCalls) != 0 || !strings.Contains(lastNote(m), "isn't available") {
		t.Errorf("/workspace must say the agent lacks it, got %q (calls %v)", lastNote(m), c.workspaceCalls)
	}
}

// Started in the home folder, the mode would cover nothing (the agent never
// fences a home folder), so Shift+Tab steps past it instead of claiming it.
func TestShiftTabSkipsWorkspaceInTheHomeFolder(t *testing.T) {
	m, c := workspaceModel(t, allModes)
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Chdir(home)
	m.resize()
	m.fullAccessUnlocked = true
	m = shiftTab(t, m) // accept edits
	m = shiftTab(t, m)
	if m.permissionMode() != modeFullAccess || len(c.workspaceCalls) != 0 {
		t.Errorf("mode %v, workspace calls %v — want full access and no workspace", m.permissionMode(), c.workspaceCalls)
	}

	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if len(c.workspaceCalls) != 0 || !strings.Contains(lastNote(m), "home folder") {
		t.Errorf("/workspace must refuse the home folder, got %q (calls %v)", lastNote(m), c.workspaceCalls)
	}
}

func TestWorkspaceCommandTurnsItOnAndOff(t *testing.T) {
	m, c := workspaceModel(t, allModes)
	t.Chdir(t.TempDir())

	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if !m.workspace || len(c.workspaceCalls) != 1 {
		t.Fatalf("/workspace: on=%v calls %v", m.workspace, c.workspaceCalls)
	}
	if !strings.Contains(lastNote(m), "Workspace on") {
		t.Errorf("turning it on must say what it covers: %q", lastNote(m))
	}

	updated, _ = m.submit("/workspace off")
	m = updated.(ChatModel)
	if m.workspace || c.workspaceCalls[len(c.workspaceCalls)-1] {
		t.Errorf("/workspace off: on=%v calls %v", m.workspace, c.workspaceCalls)
	}
}

// Without a sandbox on this PC, commands still ask, and turning it on says why.
func TestWorkspaceSaysWhyCommandsStillAsk(t *testing.T) {
	m, _ := workspaceModel(t, allModes)
	m.commandsAsk = "not_installed"
	t.Chdir(t.TempDir())
	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if !strings.Contains(lastNote(m), "Commands still ask: install bubblewrap") {
		t.Errorf("the note must say commands still ask and why: %q", lastNote(m))
	}
}

// Every code an agent may send is worded, never shown raw.
func TestEveryCommandsAskCodeIsWorded(t *testing.T) {
	for _, code := range []string{"unsupported_os", "not_installed", "blocked", "no_toolhost"} {
		if got := commandsAskText(code); got == code || got == "" {
			t.Errorf("commands_ask %q is shown raw: %q", code, got)
		}
	}
}

// /workspace from full access leaves full access first.
func TestWorkspaceFromFullAccessTurnsFullAccessOff(t *testing.T) {
	m, c := workspaceModel(t, allModes)
	m.fullAccess = true
	t.Chdir(t.TempDir())
	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if m.fullAccess || !m.workspace {
		t.Fatalf("full access %v, workspace %v — want workspace only", m.fullAccess, m.workspace)
	}
	if len(c.fullAccessCalls) == 0 || c.fullAccessCalls[len(c.fullAccessCalls)-1] {
		t.Errorf("full access must be turned off on the agent: %v", c.fullAccessCalls)
	}
}

// /workspace always trusts the folder, so the next launch there starts in the
// mode; /workspace never forgets it.
func TestWorkspaceAlwaysTrustsTheFolder(t *testing.T) {
	config := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", config)
	folder := t.TempDir()
	t.Chdir(folder)
	m, c := workspaceModel(t, allModes)

	updated, _ := m.submit("/workspace always")
	m = updated.(ChatModel)
	if !preflight.ReadWorkspaceFolders().WorkspaceTrusted(folder) {
		t.Fatal("/workspace always must save the folder as trusted")
	}
	if !m.workspace || len(c.workspaceCalls) != 1 {
		t.Errorf("/workspace always must turn the mode on now too: on=%v calls %v", m.workspace, c.workspaceCalls)
	}

	updated, _ = m.submit("/workspace never")
	m = updated.(ChatModel)
	if preflight.ReadWorkspaceFolders().WorkspaceTrusted(folder) {
		t.Error("/workspace never must forget the folder")
	}
	if !m.workspace || !strings.Contains(lastNote(m), "still on for THIS session") {
		t.Errorf("/workspace never leaves this session alone and says so: %q", lastNote(m))
	}
}

// A launch in a trusted folder shows the mode from the first frame.
func TestALaunchInATrustedFolderStartsInWorkspace(t *testing.T) {
	c := &workspaceClient{launchWorkspace: true}
	m := NewChatModel(c, "gaia", "")
	if !m.workspace || m.permissionMode() != modeWorkspace {
		t.Fatalf("workspace %v, mode %v — want workspace", m.workspace, m.permissionMode())
	}
	if !strings.Contains(lastNote(m), "you trusted this folder") {
		t.Errorf("the launch must say why the mode is on: %q", lastNote(m))
	}
}

// daemonWorkspaceClient is the daemon transport's shape: no status ping, so it
// says itself whether the agent has the mode (client.WorkspaceReporter).
type daemonWorkspaceClient struct {
	workspaceClient
	supports bool
	reason   string
	ask      string
}

func (c *daemonWorkspaceClient) SupportsWorkspace() bool { return c.supports }

func (c *daemonWorkspaceClient) WorkspaceUnavailableReason() string {
	if c.supports {
		return ""
	}
	return c.reason
}

func (c *daemonWorkspaceClient) WorkspaceCommandsAsk() string { return c.ask }

func TestOverTheDaemonTheAgentsContractDecides(t *testing.T) {
	c := &daemonWorkspaceClient{reason: "this 'gaia' agent speaks contract 2.34, and 2.35 added workspace mode"}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	t.Chdir(t.TempDir())

	updated, _ := m.submit("/workspace")
	m = updated.(ChatModel)
	if m.workspace || len(c.workspaceCalls) != 0 || !strings.Contains(lastNote(m), "contract 2.34") {
		t.Fatalf("an older daemon agent must be refused by name, got %q (calls %v)", lastNote(m), c.workspaceCalls)
	}

	c.supports = true
	c.ask = "not_installed"
	updated, _ = m.submit("/workspace")
	m = updated.(ChatModel)
	if !m.workspace || len(c.workspaceCalls) != 1 || !c.workspaceCalls[0] {
		t.Fatalf("workspace %v, calls %v — want it on", m.workspace, c.workspaceCalls)
	}
	if !strings.Contains(lastNote(m), "install bubblewrap") {
		t.Errorf("why commands still ask must come from the transport: %q", lastNote(m))
	}
}

// A trusted folder over the daemon: on from the first frame, and turned back
// off, saying why, once the probe shows the agent lacks the mode.
func TestALaunchOverTheDaemonTurnsOffForAnAgentWithoutIt(t *testing.T) {
	c := &daemonWorkspaceClient{reason: "this 'gaia' agent speaks contract 2.34"}
	c.launchWorkspace = true
	m := NewChatModel(c, "gaia", "")
	if !m.workspace {
		t.Fatal("a launch in a trusted folder starts in workspace mode")
	}
	updated, _ := m.Update(capabilitiesProbedMsg{})
	m = updated.(ChatModel)
	if m.workspace || m.permissionMode() != modeAsk {
		t.Fatalf("mode %v — an agent without workspace must leave the chat in ask", m.permissionMode())
	}
	if len(c.workspaceCalls) != 1 || c.workspaceCalls[0] {
		t.Errorf("the transport must be told it is off, calls %v", c.workspaceCalls)
	}
	if !strings.Contains(lastNote(m), "Workspace mode is off") || !strings.Contains(lastNote(m), "contract 2.34") {
		t.Errorf("the chat must say why: %q", lastNote(m))
	}

	// One that has it keeps it.
	c2 := &daemonWorkspaceClient{supports: true}
	c2.launchWorkspace = true
	m2 := NewChatModel(c2, "gaia", "")
	updated, _ = m2.Update(capabilitiesProbedMsg{})
	if m2 = updated.(ChatModel); !m2.workspace {
		t.Error("an agent with workspace mode keeps the launch's mode")
	}
}

type nativeWorkspaceClient struct{ workspaceClient }

func (*nativeWorkspaceClient) Native() bool { return true }

// gaiacpp has no workspace mode: /workspace names the Python agent instead.
func TestTheNativeAgentPointsAtThePythonOne(t *testing.T) {
	c := &nativeWorkspaceClient{}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	updated, _ := m.submit("/workspace always")
	m = updated.(ChatModel)
	if m.workspace || len(c.workspaceCalls) != 0 {
		t.Fatalf("gaiacpp must not be sent workspace mode, calls %v", c.workspaceCalls)
	}
	if !strings.Contains(lastNote(m), "the Python agent") {
		t.Errorf("the refusal must name the agent that has it: %q", lastNote(m))
	}
}

// daemonOnlyClient is the daemon transport's permission surface: full access
// and workspace, but no accept-edits step.
type daemonOnlyClient struct {
	nullClient
	fullAccessCalls []bool
	workspaceCalls  []bool
}

func (c *daemonOnlyClient) SetFullAccess(enabled bool) error {
	c.fullAccessCalls = append(c.fullAccessCalls, enabled)
	return nil
}

func (c *daemonOnlyClient) SetWorkspace(enabled bool) error {
	c.workspaceCalls = append(c.workspaceCalls, enabled)
	return nil
}

func (*daemonOnlyClient) SupportsWorkspace() bool            { return true }
func (*daemonOnlyClient) WorkspaceUnavailableReason() string { return "" }
func (*daemonOnlyClient) WorkspaceCommandsAsk() string       { return "" }

// Over the daemon there is no accept-edits step, so ask goes on to workspace.
func TestShiftTabOverTheDaemonReachesWorkspace(t *testing.T) {
	c := &daemonOnlyClient{}
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	t.Chdir(t.TempDir())
	m.resize()
	m.fullAccessUnlocked = true

	m = shiftTab(t, m)
	if m.permissionMode() != modeWorkspace || len(c.workspaceCalls) != 1 || !c.workspaceCalls[0] {
		t.Fatalf("first Shift+Tab: mode %v, workspace calls %v — want workspace", m.permissionMode(), c.workspaceCalls)
	}
	m = shiftTab(t, m)
	if m.permissionMode() != modeFullAccess {
		t.Fatalf("second Shift+Tab: mode %v, want full access", m.permissionMode())
	}
	m = shiftTab(t, m)
	if m.permissionMode() != modeAsk {
		t.Errorf("third Shift+Tab: mode %v, want ask", m.permissionMode())
	}
}
