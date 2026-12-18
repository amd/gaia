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
	for _, want := range []string{AgentShellEnv, "Settings > Permissions > Computer use", "your own terminal, outside GAIA"} {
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
		{Name: "gaia-cli.exe"},
		{Name: "gaia.exe"},
		{Name: "electron.exe"},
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
