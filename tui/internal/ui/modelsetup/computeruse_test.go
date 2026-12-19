// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package modelsetup

import (
	"errors"
	"testing"

	"github.com/amd/gaia/tui/internal/computeruse"
	"github.com/amd/gaia/tui/internal/setupapi"
	f "github.com/amd/gaia/tui/internal/setupapi/setupapitest"
)

// levelStore stands in for the OS credential store.
type levelStore struct {
	level computeruse.Level
	saves []computeruse.Level
	err   error
}

func (s *levelStore) Load() (computeruse.Level, error) {
	if s.level == "" {
		return computeruse.Off, nil
	}
	return s.level, nil
}

func (s *levelStore) Save(l computeruse.Level) error {
	if s.err != nil {
		return s.err
	}
	s.level, s.saves = l, append(s.saves, l)
	return nil
}

// computerUseStepRig is first-run setup on its Ready screen, on a Windows PC
// with a person at the keyboard and gaiacpp answering. switches records what
// the step wrote to chat's switch.
func computerUseStepRig(t *testing.T, level computeruse.Level, prep func(*ComputerUseStep)) (*harness, *levelStore, *[]bool) {
	t.Helper()
	store := &levelStore{level: level}
	oldSaved, oldSupported, oldEnv := computeruse.Saved, computeruse.Supported, computeruse.Env
	oldKeys, oldTerminal := computeruse.KeysCanBeInjected, computeruse.AtATerminal
	computeruse.Saved = func() computeruse.Store { return store }
	computeruse.Supported = func() bool { return true }
	computeruse.Env = func(string) string { return "" }
	computeruse.KeysCanBeInjected = func() bool { return false }
	computeruse.AtATerminal = func() bool { return true }
	computeruse.OwnTerminal(t)
	t.Cleanup(func() {
		computeruse.Saved, computeruse.Supported, computeruse.Env = oldSaved, oldSupported, oldEnv
		computeruse.KeysCanBeInjected, computeruse.AtATerminal = oldKeys, oldTerminal
	})
	var switches []bool
	step := &ComputerUseStep{Native: true, Agent: "GAIA", SetSwitch: func(on bool) error {
		switches = append(switches, on)
		return nil
	}}
	if prep != nil {
		prep(step)
	}
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api, func(o *Options) { o.ComputerUse = step })
	h.key("enter")
	api.SetRunState(setupapi.RunReady)
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	return h, store, &switches
}

func (h *harness) typeText(text string) {
	h.t.Helper()
	for _, r := range text {
		h.key(string(r))
	}
}

// finish presses enter on Ready and returns what setup told its host.
func finish(t *testing.T, h *harness) FinishedMsg {
	t.Helper()
	_, cmd := h.m.Update(keyMsg("enter"))
	for _, msg := range collect(cmd) {
		if done, ok := msg.(FinishedMsg); ok {
			return done
		}
	}
	t.Fatal("enter on Ready did not finish setup")
	return FinishedMsg{}
}

func TestSkippingTheStepLeavesComputerUseOff(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
	h.expect("Optional: GAIA can change this PC's settings for you (computer use). It is off.")
	h.expect("c computer use")
	if done := finish(t, h); done.ComputerUseChanged {
		t.Error("a skipped step reported a change")
	}
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("skipping wrote the level %v and the switch %v", store.saves, *switches)
	}
}

func TestTheStepTurnsItOnOnlyAfterTheTypedConfirmation(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
	h.key("c")
	if h.m.Screen() != "computer-use" {
		t.Fatalf("screen = %s, want computer-use", h.m.Screen())
	}
	h.expect("● Off: No saved access. Chats ask for app access unless you use All access.")
	h.expect("○ System settings: Settings, windows, devices and media, and opening or closing apps.")
	h.expect("Only you can turn it on.")

	h.key("down", "enter")
	h.expect("System settings would let GAIA change this PC for you")
	h.expect("Type confirm and press enter to turn it on.")
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("choosing a level saved %v / %v before any confirmation", store.saves, *switches)
	}

	// Enter alone, or the wrong word, turns nothing on.
	h.key("enter")
	h.typeText("yes")
	h.key("enter")
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("an unconfirmed enter saved %v / %v", store.saves, *switches)
	}
	h.expect("Type confirm to turn it on, or press esc to leave it as it is.")

	h.typeText("confirm")
	h.key("enter")
	if store.level != computeruse.System {
		t.Fatalf("level = %q, want system", store.level)
	}
	if len(*switches) != 1 || !(*switches)[0] {
		t.Fatalf("switch writes = %v, want one true", *switches)
	}
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	h.expect("Computer use is on: System settings.")
	if done := finish(t, h); !done.ComputerUseChanged {
		t.Error("the host was not told computer use changed")
	}
}

func TestEscAtTheConfirmationLeavesItOff(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
	h.key("c", "down", "down", "enter")
	h.expect("Apps too would let GAIA change this PC for you")
	h.typeText("confir")
	h.key("esc")
	h.expect("Left as it is: Off.")
	// The half-typed word is gone: a later enter confirms nothing.
	h.key("enter")
	h.key("enter")
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("esc then enter saved %v / %v", store.saves, *switches)
	}
}

func TestTheStepIsUnavailableWhereAProgramCouldType(t *testing.T) {
	for name, block := range map[string]func(){
		"the control API is on":        func() { computeruse.KeysCanBeInjected = func() bool { return true } },
		"the keyboard is no terminal":  func() { computeruse.AtATerminal = func() bool { return false } },
		"the agent's shell started it": func() { computeruse.AgentShell = func() bool { return true } },
		"an agent started it": func() {
			computeruse.Ancestors = func() ([]computeruse.Process, error) {
				return []computeruse.Process{{Name: "pwsh.exe"}, {Name: "gaiacpp.exe"}}, nil
			}
		},
		"who started it cannot be read": func() {
			computeruse.Ancestors = func() ([]computeruse.Process, error) { return nil, errors.New("access denied") }
		},
	} {
		t.Run(name, func(t *testing.T) {
			h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
			block()
			h.expect("Optional: computer use is off and can't be turned on here.")
			h.expect("can turn computer use on")
			h.expectNot("c computer use")
			h.key("c")
			if h.m.Screen() != "ready" {
				t.Fatalf("c opened the step: screen = %s", h.m.Screen())
			}
			if len(store.saves) != 0 || len(*switches) != 0 {
				t.Fatalf("wrote %v / %v", store.saves, *switches)
			}
		})
	}
}

func TestAProgramThatStartsTypingMidStepIsRefusedAtTheConfirmation(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
	h.key("c", "down", "enter")
	computeruse.KeysCanBeInjected = func() bool { return true }
	h.typeText("confirm")
	h.key("enter")
	h.expect("Only a person at the keyboard can turn computer use on")
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("wrote %v / %v", store.saves, *switches)
	}
}

func TestTheStepIsLeftOutWhereComputerUseCannotRun(t *testing.T) {
	for name, block := range map[string]func(*ComputerUseStep){
		"the Python agent": func(s *ComputerUseStep) { s.Native = false },
		"locked off": func(*ComputerUseStep) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.LockEnv: "off"}[k] }
		},
		"a compact chat model": func(*ComputerUseStep) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.TierEnv: "compact"}[k] }
		},
		"a simulated PC": func(*ComputerUseStep) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.BackendEnv: "sim"}[k] }
		},
		"not Windows": func(*ComputerUseStep) { computeruse.Supported = func() bool { return false } },
	} {
		t.Run(name, func(t *testing.T) {
			var step *ComputerUseStep
			h, _, _ := computerUseStepRig(t, computeruse.Off, func(s *ComputerUseStep) { step = s })
			block(step)
			h.expectNot("computer use")
			h.key("c")
			if h.m.Screen() != "ready" {
				t.Fatalf("c opened the step: screen = %s", h.m.Screen())
			}
		})
	}
}

func TestALevelAlreadyOnCanBeTurnedOffInOneStep(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Apps, nil)
	h.expect("Computer use is on: Apps too.")
	h.key("c")
	h.key("up", "up", "enter")
	if store.level != computeruse.Off {
		t.Fatalf("level = %q, want off", store.level)
	}
	if len(*switches) != 1 || (*switches)[0] {
		t.Fatalf("switch writes = %v, want one false", *switches)
	}
	h.expect("[✓] Computer use: Off.")
}

func TestLoweringNeedsNoConfirmationEvenWhereAProgramCouldType(t *testing.T) {
	h, store, _ := computerUseStepRig(t, computeruse.Apps, nil)
	computeruse.KeysCanBeInjected = func() bool { return true }
	h.key("c")
	h.key("up", "enter")
	if store.level != computeruse.System {
		t.Fatalf("level = %q, want system", store.level)
	}
	// And back up is a raise, refused.
	h.key("down", "enter")
	h.expect("Only a person at the keyboard can turn computer use on")
	if store.level != computeruse.System {
		t.Fatalf("level = %q after a refused raise", store.level)
	}
}

func TestAFailedSaveSaysSoAndChangesNothing(t *testing.T) {
	h, store, switches := computerUseStepRig(t, computeruse.Off, nil)
	store.err = errors.New("could not save the computer-use level in the OS credential store: access denied")
	h.key("c", "down", "enter")
	h.typeText("confirm")
	h.key("enter")
	h.expect("access denied")
	h.expect("Nothing was changed.")
	if len(*switches) != 0 {
		t.Fatalf("the switch was written after a failed save: %v", *switches)
	}
	h.key("esc")
	if done := finish(t, h); done.ComputerUseChanged {
		t.Error("a failed save reported a change")
	}
}

func TestTheStepIsNotPartOfTheModelsScreen(t *testing.T) {
	store := &levelStore{}
	old := computeruse.Saved
	computeruse.Saved = func() computeruse.Store { return store }
	t.Cleanup(func() { computeruse.Saved = old })
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api, func(o *Options) {
		o.ComputerUse = &ComputerUseStep{Native: true, Agent: "GAIA", SetSwitch: func(bool) error { return nil }}
	})
	h.expectNot("computer use")
}
