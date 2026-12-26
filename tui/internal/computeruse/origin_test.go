// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"runtime"
	"strings"
	"testing"
)

func chainOf(processes ...Process) func() ([]Process, error) {
	return func() ([]Process, error) { return processes, nil }
}

func TestAPersonsOwnTerminalMayRaise(t *testing.T) {
	OwnTerminal(t)
	if why := StartedInsideGAIA(); why != "" {
		t.Fatalf("refused a person's own terminal: %s", why)
	}
	// A Python that is not GAIA is someone else's program.
	Ancestors = chainOf(Process{Name: "python.exe", Command: `python.exe build.py`}, Process{Name: "explorer.exe"})
	if why := StartedInsideGAIA(); why != "" {
		t.Fatalf("refused under an unrelated Python: %s", why)
	}
}

func TestTheAgentShellMarkerRefuses(t *testing.T) {
	OwnTerminal(t)
	AgentShell = func() bool { return true }
	why := StartedInsideGAIA()
	for _, want := range []string{AgentShellEnv, "Settings > Safety and privacy > Computer use", "your own terminal, outside GAIA"} {
		if !strings.Contains(why, want) {
			t.Errorf("refusal lacks %q: %s", want, why)
		}
	}
}

func TestTheMarkerIsReadFromTheEnvironment(t *testing.T) {
	for value, want := range map[string]bool{"": false, "0": false, "1": true, "true": true} {
		t.Setenv(AgentShellEnv, value)
		if got := AgentShell(); got != want {
			t.Errorf("%s=%q: AgentShell() = %v, want %v", AgentShellEnv, value, got, want)
		}
	}
}

func TestGAIAAmongTheProcessesThatStartedItRefusesAtAnyDepth(t *testing.T) {
	for _, ancestor := range []Process{
		{Name: "gaiacpp.exe"},
		{Name: "gaia-agent.exe"},
		{Name: "GAIA Agent UI.exe"},
		{Name: "gaia-ui.exe"},
		{Name: "gaia-cli.exe"},
		{Name: "gaia.exe"},
		{Name: "electron.exe", Command: `"C:\src\gaia\apps\webui\node_modules\electron\dist\electron.exe" .`},
		{Name: "electron", Command: `/home/me/gaia/src/gaia/apps/webui/node_modules/electron/dist/electron .`},
		{Name: "python.exe", Command: `python.exe -m gaia.ui.server --port 4200`},
		{Name: "Python3.12.exe", Command: `python3.12.exe -m gaia.daemon`},
		{Name: "pythonw.exe", Command: `pythonw.exe C:\venv\Scripts\gaia.exe chat --ui`},
		{Name: "node.exe", Command: `node.exe node_modules\@amd-gaia\agent\run.js`},
	} {
		OwnTerminal(t)
		Ancestors = chainOf(Process{Name: "cmd.exe"}, Process{Name: "pwsh.exe"}, ancestor, Process{Name: "explorer.exe"})
		why := StartedInsideGAIA()
		if !strings.Contains(why, ancestor.Name) || !strings.Contains(why, "outside GAIA") {
			t.Errorf("%s: not refused by name: %q", ancestor.Name, why)
		}
	}
}

// Every way a person starts the terminal app on Windows. None may be refused:
// a refusal here leaves them no way to turn computer use on in the terminal app.
func TestEveryWayAPersonStartsTheTerminalAppMayRaise(t *testing.T) {
	explorer := Process{Name: "explorer.exe"}
	for name, chain := range map[string][]Process{
		"the installer's shortcut, in Windows Terminal":    {{Name: "WindowsTerminal.exe"}, explorer},
		"the installer's shortcut, in the default console": {explorer},
		"the installer's Finish page":                      {{Name: "gaia-0.25.4-win-x64-setup.exe"}, explorer},
		"typed in PowerShell in Windows Terminal":          {{Name: "pwsh.exe"}, {Name: "WindowsTerminal.exe"}, explorer},
		"typed in Command Prompt":                          {{Name: "cmd.exe"}, {Name: "conhost.exe"}, explorer},
		"typed in Git Bash":                                {{Name: "bash.exe"}, {Name: "bash.exe"}, {Name: "mintty.exe"}, explorer},
		"VS Code's terminal":                               {{Name: "pwsh.exe"}, {Name: "Code.exe"}, {Name: "Code.exe"}, explorer},
		"another Electron app's terminal": {{Name: "pwsh.exe"},
			{Name: "electron.exe", Command: `"C:\apps\hyper\node_modules\electron\dist\electron.exe" .`}, explorer},
		"a shell a Python script opened": {{Name: "pwsh.exe"}, {Name: "python.exe", Command: `python.exe tools\shell.py`}, explorer},
		"an npm script":                  {{Name: "cmd.exe"}, {Name: "node.exe", Command: `node.exe C:\npm\npm-cli.js run chat`}, explorer},
		"uv run":                         {{Name: "uv.exe", Command: `uv run --no-project some-tool`}, {Name: "pwsh.exe"}, explorer},
		"over SSH":                       {{Name: "pwsh.exe"}, {Name: "sshd.exe"}, {Name: "sshd.exe"}, {Name: "services.exe"}},
	} {
		OwnTerminal(t)
		Ancestors = chainOf(chain...)
		if why := StartedInsideGAIA(); why != "" {
			t.Errorf("%s: refused: %s", name, why)
		}
	}
}

// The same shells, once GAIA is what opened them.
func TestTheSameShellsUnderGAIAAreRefused(t *testing.T) {
	explorer := Process{Name: "explorer.exe"}
	for name, chain := range map[string][]Process{
		"the desktop app's terminal panel": {{Name: "pwsh.exe"}, {Name: "gaia-ui.exe"}, explorer},
		"an older desktop app's panel":     {{Name: "pwsh.exe"}, {Name: "GAIA Agent UI.exe"}, explorer},
		"the desktop app's dev build": {{Name: "pwsh.exe"},
			{Name: "electron.exe", Command: `"C:\src\gaia\src\gaia\apps\webui\node_modules\electron\dist\electron.exe" .`}, explorer},
		"the native agent's shell":        {{Name: "bash.exe"}, {Name: "gaiacpp.exe"}, {Name: "gaia-cli.exe"}, {Name: "pwsh.exe"}, explorer},
		"the Python agent's shell":        {{Name: "cmd.exe"}, {Name: "gaia-agent.exe"}, {Name: "gaia-agent.exe"}, explorer},
		"the Agent UI backend's shell":    {{Name: "cmd.exe"}, {Name: "python.exe", Command: `python.exe -m gaia.ui.server --port 4200`}, explorer},
		"a shell under `gaia chat`":       {{Name: "cmd.exe"}, {Name: "python.exe", Command: `python.exe C:\venv\Scripts\gaia.exe chat`}, {Name: "gaia.exe"}, explorer},
		"an Electron that hides its path": {{Name: "pwsh.exe"}, {Name: "electron.exe", CommandErr: errors.New("no access")}, explorer},
	} {
		OwnTerminal(t)
		Ancestors = chainOf(chain...)
		if why := StartedInsideGAIA(); why == "" {
			t.Errorf("%s: allowed", name)
		}
	}
}

func TestAChainThatCannotBeReadRefuses(t *testing.T) {
	OwnTerminal(t)
	Ancestors = func() ([]Process, error) { return nil, errors.New("access denied") }
	why := StartedInsideGAIA()
	if !strings.Contains(why, "could not check") || !strings.Contains(why, "access denied") {
		t.Fatalf("unreadable chain: %q", why)
	}
	// An interpreter that hides what it runs is as unreadable as the whole chain.
	Ancestors = chainOf(Process{Name: "python.exe", CommandErr: errors.New("no access")})
	if why := StartedInsideGAIA(); !strings.Contains(why, "could not check") || !strings.Contains(why, "python.exe") {
		t.Fatalf("hidden interpreter: %q", why)
	}
}

func TestRaisingIsRefusedInsideGAIAButLoweringIsNot(t *testing.T) {
	aPerson(t)
	Ancestors = chainOf(Process{Name: "sh.exe"}, Process{Name: "gaiacpp.exe"})
	store := &recordingStore{level: Apps}
	if why := RaiseRefusal(""); !strings.Contains(why, "gaiacpp.exe") || !strings.Contains(why, "Nothing was changed") {
		t.Fatalf("RaiseRefusal = %q", why)
	}
	if err := TurnOn(store, Apps, func(bool) error { return nil }); err == nil || len(store.saved) != 0 {
		t.Fatalf("TurnOn inside GAIA: err=%v saved=%v", err, store.saved)
	}
	if err := TurnOff(store, func(bool) error { return nil }); err != nil || len(store.saved) != 1 || store.saved[0] != Off {
		t.Fatalf("TurnOff inside GAIA: err=%v saved=%v", err, store.saved)
	}
}

func TestTheRealChainReadsOnWindows(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("the chain is read on Windows only; computer use is not offered elsewhere")
	}
	chain, err := readAncestors()
	if err != nil || len(chain) == 0 {
		t.Fatalf("readAncestors() = %v, %v", chain, err)
	}
	// go test started this binary, so the Go tool is the nearest process.
	if base := baseName(chain[0].Name); base != "go" && !strings.Contains(base, "test") {
		t.Logf("nearest process is %s", chain[0].Name)
	}
	for _, p := range chain {
		if p.Name == "" {
			t.Fatalf("a process has no name: %+v", chain)
		}
		if isInterpreter(p.Name) && p.CommandErr == nil && p.Command == "" {
			t.Fatalf("%s has an empty command line", p.Name)
		}
	}
	t.Logf("chain: %+v", chain)
}

type recordingStore struct {
	level Level
	saved []Level
}

func (s *recordingStore) Load() (Level, error) { return s.level, nil }
func (s *recordingStore) Save(l Level) error   { s.saved = append(s.saved, l); s.level = l; return nil }

func TestGAIAHavingStartedTheJobRefusesEvenWhenTheChainWasCut(t *testing.T) {
	OwnTerminal(t)
	// Git Bash can leave a program with no parent above its shell.
	Ancestors = chainOf(Process{Name: "bash.exe"})
	JobStarters = chainOf(Process{Name: "gaiacpp.exe"})
	if why := StartedInsideGAIA(); !strings.Contains(why, "by gaiacpp.exe") {
		t.Fatalf("a job GAIA started: %q", why)
	}
	// A job someone else started, as Windows Terminal's is, refuses nothing.
	JobStarters = chainOf(Process{Name: "svchost.exe"}, Process{Name: "explorer.exe"})
	if why := StartedInsideGAIA(); why != "" {
		t.Fatalf("a job the desktop started: %q", why)
	}
	JobStarters = func() ([]Process, error) { return nil, errors.New("QueryInformationJobObject failed") }
	if why := StartedInsideGAIA(); !strings.Contains(why, "could not check") {
		t.Fatalf("a job that cannot be read: %q", why)
	}
}

const psTable = `      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND
    24485   24482   24482      23232  ?         197609 15:39:26 /usr/bin/bash
S   24509   24485   24482      54676  pty0      197609 15:39:49 /usr/bin/ps
    24482       1   24482      32144  ?         197609 15:39:26 /usr/bin/bash
`

func TestGitBashsOwnListSaysWhoStartedAShellWindowsLostTrackOf(t *testing.T) {
	for pid, want := range map[uint32]uint32{23232: 32144, 54676: 23232, 32144: 0} {
		if got, err := msysParent(psTable, pid); err != nil || got != want {
			t.Errorf("msysParent(%d) = %d, %v; want %d", pid, got, err, want)
		}
	}
	if _, err := msysParent(psTable, 999); err == nil {
		t.Error("a process that is not in the list was given a parent")
	}
}
