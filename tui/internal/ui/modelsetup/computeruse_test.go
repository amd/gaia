// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package modelsetup

import (
	"errors"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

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

// personAtThisPC is a Windows PC with a person at the keyboard and gaiacpp
// answering. switches records what the step wrote to chat's switch.
func personAtThisPC(t *testing.T, level computeruse.Level) (*levelStore, *ComputerUseStep, *[]bool) {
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
	return store, step, &switches
}

// computerUseStepRig is first-run setup on its Ready screen, for that person.
func computerUseStepRig(t *testing.T, level computeruse.Level, prep func(*ComputerUseStep)) (*harness, *levelStore, *[]bool) {
	t.Helper()
	store, step, switches := personAtThisPC(t, level)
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
	return h, store, switches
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

func TestComputerUseChecksTheCallerOnceOutsideReadyRedraws(t *testing.T) {
	_, step, _ := personAtThisPC(t, computeruse.Off)
	probes := 0
	computeruse.Ancestors = func() ([]computeruse.Process, error) {
		probes++
		return nil, nil
	}
	m := New(nil, Options{Mode: ModeFirstRun, ComputerUse: step})
	m.scr, m.sel.chat = scrReady, fullChatModel
	m, check := m.startComputerUseCheck(nil)
	if check == nil || probes != 0 {
		t.Fatalf("expected a deferred check, got %d probes", probes)
	}
	if _, retry := m.startComputerUseCheck(nil); retry != nil {
		t.Fatal("a second check was scheduled while the first was pending")
	}
	if _, open := m.computerUseOfferLines(80); open {
		t.Fatal("the prompt opened before the eligibility check")
	}
	result := check()
	if !IsMsg(result) {
		t.Fatal("first-run setup would drop the eligibility check before Ready could display it")
	}
	m, _ = m.Update(result)
	for i := 0; i < 100; i++ {
		if _, open := m.computerUseOfferLines(70 + i%3); !open {
			t.Fatal("a checked offer disappeared")
		}
	}
	if probes != 1 {
		t.Fatalf("checked the process tree %d times during redraws", probes)
	}
}

func TestEligibilityRecheckedWhenTheModelChangesDuringSetup(t *testing.T) {
	_, step, _ := personAtThisPC(t, computeruse.Off)
	computeruse.KeysCanBeInjected = func() bool { return true }
	for _, pending := range []bool{false, true} {
		m := New(nil, Options{Mode: ModeFirstRun, ComputerUse: step})
		m.scr, m.sel.chat = scrReady, compactChatModel
		m, check := m.startComputerUseCheck(nil)
		first := check()
		if !pending {
			m, _ = m.Update(first)
		}
		m.sel.chat = fullChatModel
		m, check = m.startComputerUseCheck(nil)
		if pending {
			m, check = m.Update(first)
		}
		if _, open := m.computerUseOffer(); open || check == nil {
			t.Fatalf("pending=%v: no fresh check after model change", pending)
		}
		m, _ = m.Update(check())
		if line, open := m.computerUseOffer(); open || !strings.Contains(line, "control API") {
			t.Fatalf("pending=%v: unexpected offer %q", pending, line)
		}
	}
}

func TestSavedAccessSkipsProbeAndRevokedAccessRequiresConfirmation(t *testing.T) {
	store, step, switches := personAtThisPC(t, computeruse.Apps)
	probes := 0
	computeruse.Ancestors = func() ([]computeruse.Process, error) {
		probes++
		return nil, nil
	}
	m := NewComputerUse(*step, fullChatModel, Motion{})
	if probes != 0 {
		t.Fatalf("already enabled, checked caller %d times", probes)
	}
	store.level = computeruse.Off
	m = m.openComputerUse().chooseComputerUse(computeruse.System)
	if m.cu.asking != computeruse.System || store.level != computeruse.Off || len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatal("turning off access in another session must invalidate the cached permission")
	}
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
			h, store, switches := computerUseStepRig(t, computeruse.Off, func(*ComputerUseStep) { block() })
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

// --- the step alone, as a first launch that skipped setup shows it ----------

const fullChatModel, compactChatModel = "Qwen3.6-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF"

// aloneRig is the step alone for that person, in the same harness setup's tests use.
func aloneRig(t *testing.T, level computeruse.Level) (*harness, *levelStore, *[]bool) {
	t.Helper()
	store, step, switches := personAtThisPC(t, level)
	h := &harness{t: t}
	h.m = NewComputerUse(*step, fullChatModel, Motion{})
	h.send(tea.WindowSizeMsg{Width: 100, Height: 40})
	return h, store, switches
}

func TestTheStepAloneSaysWhatReadySaysAndEnterOrEscLeavesItOff(t *testing.T) {
	for _, key := range []string{"enter", "esc"} {
		t.Run(key, func(t *testing.T) {
			h, store, switches := aloneRig(t, computeruse.Off)
			if h.m.Init() != nil {
				t.Error("the step alone asked the setup backend for something")
			}
			if h.m.Screen() != "computer-use-offer" {
				t.Fatalf("screen = %s, want computer-use-offer", h.m.Screen())
			}
			h.expect("Computer use (optional)")
			h.expect("Optional: GAIA can change this PC's settings for you (computer use). It is off. " +
				"Press c to choose a level, or enter to leave it off.")
			h.expect("c computer use")
			h.expect("enter start chatting")
			_, cmd := h.m.Update(keyMsg(key))
			msgs := collect(cmd)
			if len(msgs) != 1 || msgs[0] != (FinishedMsg{}) {
				t.Fatalf("%s sent %v, want an unchanged FinishedMsg", key, msgs)
			}
			if len(store.saves) != 0 || len(*switches) != 0 {
				t.Fatalf("leaving wrote the level %v and the switch %v", store.saves, *switches)
			}
		})
	}
}

func TestTheStepAloneTurnsItOnOnlyAfterTheTypedConfirmation(t *testing.T) {
	h, store, switches := aloneRig(t, computeruse.Off)
	h.key("c")
	if h.m.Screen() != "computer-use" {
		t.Fatalf("screen = %s, want computer-use", h.m.Screen())
	}
	h.key("down", "enter")
	h.expect("Type confirm and press enter to turn it on.")
	h.key("enter")
	h.typeText("yes")
	h.key("enter")
	if len(store.saves) != 0 || len(*switches) != 0 {
		t.Fatalf("an unconfirmed enter saved %v / %v", store.saves, *switches)
	}
	h.typeText("confirm")
	h.key("enter")
	if store.level != computeruse.System || len(*switches) != 1 || !(*switches)[0] {
		t.Fatalf("level = %q, switch writes = %v; want system and one true", store.level, *switches)
	}
	if h.m.Screen() != "computer-use-offer" {
		t.Fatalf("screen = %s, want computer-use-offer", h.m.Screen())
	}
	h.expect("Computer use is on: System settings.")
	_, cmd := h.m.Update(keyMsg("enter"))
	if msgs := collect(cmd); len(msgs) != 1 || msgs[0] != (FinishedMsg{ComputerUseChanged: true}) {
		t.Fatalf("enter sent %v, want FinishedMsg saying computer use changed", msgs)
	}
}

func TestEscInTheLevelsOfTheStepAloneReturnsToItsLine(t *testing.T) {
	h, store, _ := aloneRig(t, computeruse.Off)
	h.key("c", "esc")
	if h.m.Screen() != "computer-use-offer" || len(store.saves) != 0 {
		t.Fatalf("screen = %s, saves = %v; want the offer and nothing saved", h.m.Screen(), store.saves)
	}
}

func TestAFirstLaunchOffersTheStepOnlyWhereItCouldBeTurnedOn(t *testing.T) {
	cases := []struct {
		name    string
		model   string
		level   computeruse.Level
		prep    func(*ComputerUseStep)
		show    bool
		noteHas string
	}{
		{name: "a person, a full model, off", model: fullChatModel, show: true},
		{name: "a compact model", model: compactChatModel},
		{name: "already on", model: fullChatModel, level: computeruse.System},
		{name: "locked off", model: fullChatModel, prep: func(*ComputerUseStep) {
			computeruse.Env = func(k string) string {
				if k == computeruse.LockEnv {
					return "off"
				}
				return ""
			}
		}},
		{name: "an OS without it", model: fullChatModel, prep: func(*ComputerUseStep) {
			computeruse.Supported = func() bool { return false }
		}},
		{name: "another agent", model: fullChatModel, prep: func(s *ComputerUseStep) { s.Native = false }},
		{name: "the control API", model: fullChatModel, noteHas: "control API (--control or --dev)",
			prep: func(*ComputerUseStep) { computeruse.KeysCanBeInjected = func() bool { return true } }},
		{name: "the control API and a compact model", model: compactChatModel,
			prep: func(*ComputerUseStep) { computeruse.KeysCanBeInjected = func() bool { return true } }},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			store, step, switches := personAtThisPC(t, c.level)
			if c.prep != nil {
				c.prep(step)
			}
			panel, note := OfferComputerUse(*step, c.model, Motion{})
			show := panel != nil
			if show != c.show {
				t.Errorf("show = %v, want %v", show, c.show)
			}
			if c.noteHas == "" && note != "" {
				t.Errorf("note = %q, want none", note)
			}
			if c.noteHas != "" && (!strings.Contains(note, c.noteHas) ||
				!strings.HasPrefix(note, "Optional: computer use is off and can't be turned on here.")) {
				t.Errorf("note = %q, want Ready's line naming %q", note, c.noteHas)
			}
			if len(store.saves) != 0 || len(*switches) != 0 {
				t.Errorf("asking wrote the level %v and the switch %v", store.saves, *switches)
			}
		})
	}
}
