// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/computeruse"
)

// fakeLevelStore stands in for the OS credential store.
type fakeLevelStore struct {
	level computeruse.Level
	saves []computeruse.Level
	err   error
}

func (s *fakeLevelStore) Load() (computeruse.Level, error) {
	if s.level == "" {
		return computeruse.Off, nil
	}
	return s.level, nil
}

func (s *fakeLevelStore) Save(level computeruse.Level) error {
	if s.err != nil {
		return s.err
	}
	s.level = level
	s.saves = append(s.saves, level)
	return nil
}

// computerUseRig is a Windows PC with a person at the keyboard, gaiacpp
// answering on a full-tier model, and level saved. It returns the store, the
// chat and the config path.
func computerUseRig(t *testing.T, level computeruse.Level, config string) (*fakeLevelStore, ChatModel, string) {
	t.Helper()
	store := &fakeLevelStore{level: level}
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
	path := featuresConfig(t, config)
	m := nativeChat(t).WithAgentPrograms()
	m.setupChecking = false
	m.modelID = "Qwen3.6-35B-A3B-GGUF"
	return store, m, path
}

func computerUseInChat(t *testing.T, path string) bool {
	t.Helper()
	raw, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return false
	}
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Switches map[string]bool `json:"harness_switches"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc.Switches["computer_use"]
}

func TestComputerUseListsTheStateAndOneLinePerLevel(t *testing.T) {
	_, m, _ := computerUseRig(t, computeruse.Off, "")
	_, out, relaunch := runFeatures(t, m, "/computer-use")
	if relaunch {
		t.Error("listing relaunched the agent")
	}
	for _, want := range []string{
		"Computer use: Off\n",
		"● off: No saved access. Chats ask for app access unless you use All access.",
		"○ system: Settings, windows, devices and media, and opening or closing apps.",
		"○ apps: Also the buttons and fields inside apps you allow, one app at a time.",
		"Turn it on with /computer-use system or /computer-use apps.",
		"/computer-use help says how it works.",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("the listing lacks %q:\n%s", want, out)
		}
	}
	// The longer explanation waits for /computer-use help.
	if strings.Contains(out, "password managers") {
		t.Errorf("the listing spells out how it works:\n%s", out)
	}
	_, help, _ := runFeatures(t, m, "/computer-use help")
	if !strings.Contains(help, "Only you can turn this on") || !strings.Contains(help, "password managers") {
		t.Errorf("help does not say how it works:\n%s", help)
	}
}

func TestTurningItOnTakesATypedConfirmAndSetsLevelAndSwitch(t *testing.T) {
	for _, level := range []computeruse.Level{computeruse.System, computeruse.Apps} {
		store, m, path := computerUseRig(t, computeruse.Off, `{"harness_switches":{"other":true},"default_model":"x"}`)
		m, out, relaunch := runFeatures(t, m, "/computer-use "+string(level))
		if len(store.saves) != 0 || computerUseInChat(t, path) || relaunch {
			t.Fatalf("/computer-use %s changed something before the confirm: saves=%v", level, store.saves)
		}
		if !strings.Contains(out, "Type /computer-use confirm to turn it on") {
			t.Fatalf("no ask for the confirm:\n%s", out)
		}
		_, out, relaunch = runFeatures(t, m, "/computer-use confirm")
		if store.level != level || !computerUseInChat(t, path) {
			t.Fatalf("after the confirm: level=%q in chat=%v\n%s", store.level, computerUseInChat(t, path), out)
		}
		if !relaunch {
			t.Error("the agent was not restarted to get its tools")
		}
		if !strings.Contains(out, "Computer use is ON") {
			t.Errorf("the transcript does not say it is on:\n%s", out)
		}
		// Every other saved key and switch survives.
		raw, _ := os.ReadFile(path)
		for _, want := range []string{`"other": true`, `"default_model": "x"`} {
			if !strings.Contains(string(raw), want) {
				t.Errorf("config.json lost %s:\n%s", want, raw)
			}
		}
	}
}

func TestAConfirmWithNothingAskedChangesNothing(t *testing.T) {
	store, m, path := computerUseRig(t, computeruse.Off, "")
	_, out, relaunch := runFeatures(t, m, "/computer-use confirm")
	if len(store.saves) != 0 || computerUseInChat(t, path) || relaunch {
		t.Fatalf("a bare confirm changed something: %v", store.saves)
	}
	if !strings.Contains(out, "Nothing to confirm") {
		t.Errorf("unexpected answer:\n%s", out)
	}
}

func TestAnythingTypedInBetweenCancelsTheAsk(t *testing.T) {
	for _, between := range []string{"/computer-use", "/computer-use help", "/context", "/computer-use nonsense"} {
		store, m, _ := computerUseRig(t, computeruse.Off, "")
		m, _, _ = runFeatures(t, m, "/computer-use apps")
		updated, _ := m.submit(between)
		m = updated.(ChatModel)
		_, out, _ := runFeatures(t, m, "/computer-use confirm")
		if len(store.saves) != 0 {
			t.Errorf("a confirm after %q still saved %v", between, store.saves)
		}
		if !strings.Contains(out, "Nothing to confirm") {
			t.Errorf("after %q: %s", between, out)
		}
	}
}

// Nothing but a person at a terminal may raise the level: every other way in is refused, at both steps.
func TestOnlyAPersonAtTheKeyboardCanRaiseIt(t *testing.T) {
	blocks := map[string]func(m *ChatModel){
		"the control API is on":        func(*ChatModel) { computeruse.KeysCanBeInjected = func() bool { return true } },
		"the keyboard is no terminal":  func(*ChatModel) { computeruse.AtATerminal = func() bool { return false } },
		"the agent's shell started it": func(*ChatModel) { computeruse.AgentShell = func() bool { return true } },
		"an agent started it": func(*ChatModel) {
			computeruse.Ancestors = func() ([]computeruse.Process, error) {
				return []computeruse.Process{{Name: "pwsh.exe"}, {Name: "gaiacpp.exe"}}, nil
			}
		},
		"the desktop app's terminal started it": func(*ChatModel) {
			computeruse.Ancestors = func() ([]computeruse.Process, error) {
				return []computeruse.Process{{Name: "pwsh.exe"}, {Name: "GAIA Agent UI.exe"}}, nil
			}
		},
		"who started it cannot be read": func(*ChatModel) {
			computeruse.Ancestors = func() ([]computeruse.Process, error) { return nil, errors.New("access denied") }
		},
		"locked off": func(*ChatModel) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.LockEnv: "off"}[k] }
		},
		"not Windows":          func(*ChatModel) { computeruse.Supported = func() bool { return false } },
		"a compact chat model": func(m *ChatModel) { m.modelID = "Gemma-4-E4B-it-GGUF" },
		"the compact tier is forced": func(*ChatModel) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.TierEnv: "compact"}[k] }
		},
		"the Python agent":  func(m *ChatModel) { *m = hostedGaiaModel(t) },
		"another agent":     func(m *ChatModel) { m.agentID = "email" },
		"a turn is running": func(m *ChatModel) { m.streaming = true },
	}
	for name, block := range blocks {
		for _, from := range []computeruse.Level{computeruse.Off, computeruse.System} {
			store, m, path := computerUseRig(t, from, "")
			// Blocked from the start: the ask itself is refused.
			blocked := m
			block(&blocked)
			after, out, relaunch := runFeatures(t, blocked, "/computer-use apps")
			if after.computerUseArmed != "" {
				t.Errorf("%s from %s: the ask was accepted:\n%s", name, from, out)
			}
			_, _, relaunch2 := runFeatures(t, after, "/computer-use confirm")
			// Blocked only at the confirm: asked while allowed, then the block appears.
			computeruse.Env = func(string) string { return "" }
			computeruse.Supported = func() bool { return true }
			computeruse.KeysCanBeInjected = func() bool { return false }
			computeruse.AtATerminal = func() bool { return true }
			computeruse.OwnTerminal(t)
			armed, _, _ := runFeatures(t, m, "/computer-use apps")
			if armed.computerUseArmed != computeruse.Apps {
				t.Fatalf("%s from %s: the unblocked ask was not accepted", name, from)
			}
			block(&armed)
			armed.computerUseArmed = computeruse.Apps
			_, _, relaunch3 := runFeatures(t, armed, "/computer-use confirm")
			if len(store.saves) != 0 || store.level != from {
				t.Errorf("%s from %s: the level was raised: saves=%v", name, from, store.saves)
			}
			if computerUseInChat(t, path) || relaunch || relaunch2 || relaunch3 {
				t.Errorf("%s from %s: chat was changed", name, from)
			}
		}
	}
}

func TestTheControlAPIRefusalSaysWhy(t *testing.T) {
	_, m, _ := computerUseRig(t, computeruse.Off, "")
	computeruse.KeysCanBeInjected = func() bool { return true }
	_, out, _ := runFeatures(t, m, "/computer-use system")
	for _, want := range []string{"Only a person at the keyboard", "--control", "Nothing was changed"} {
		if !strings.Contains(out, want) {
			t.Errorf("the refusal lacks %q:\n%s", want, out)
		}
	}
}

func TestTheSimulatedPCsLevelIsNeverSaved(t *testing.T) {
	_, m, path := computerUseRig(t, computeruse.Off, "")
	env := map[string]string{computeruse.BackendEnv: "sim", computeruse.SimLevelEnv: "system"}
	computeruse.Env = func(k string) string { return env[k] }
	computeruse.Saved = func() computeruse.Store { return simLevel{} }
	m, out, _ := runFeatures(t, m, "/computer-use")
	if !strings.Contains(out, "Computer use: System settings") || !strings.Contains(out, computeruse.SimLevelEnv) {
		t.Errorf("the simulated level is not shown:\n%s", out)
	}
	m, out, _ = runFeatures(t, m, "/computer-use apps")
	if m.computerUseArmed != "" || !strings.Contains(out, "simulated PC") {
		t.Errorf("raising the simulated PC was not refused:\n%s", out)
	}
	if computerUseInChat(t, path) {
		t.Error("chat was changed")
	}
}

// simLevel is the simulated PC's store as chat sees it.
type simLevel struct{}

func (simLevel) Load() (computeruse.Level, error) { return computeruse.System, nil }
func (simLevel) Save(computeruse.Level) error     { return computeruse.ErrSimulated }

func TestOffAndLowerAreOneCommandAndNeverRefused(t *testing.T) {
	for _, c := range []struct {
		from, to computeruse.Level
	}{
		{computeruse.Apps, computeruse.Off}, {computeruse.System, computeruse.Off}, {computeruse.Apps, computeruse.System},
	} {
		// Even with every block on raising in place.
		store, m, path := computerUseRig(t, c.from, `{"harness_switches":{"computer_use":true}}`)
		computeruse.KeysCanBeInjected = func() bool { return true }
		computeruse.AtATerminal = func() bool { return false }
		m.modelID = "Gemma-4-E4B-it-GGUF"
		_, out, relaunch := runFeatures(t, m, "/computer-use "+string(c.to))
		if store.level != c.to {
			t.Fatalf("%s to %s: level is %q\n%s", c.from, c.to, store.level, out)
		}
		wantChat := c.to != computeruse.Off
		if computerUseInChat(t, path) != wantChat {
			t.Errorf("%s to %s: in chat = %v", c.from, c.to, !wantChat)
		}
		// Off restarts the agent without its tools; lower keeps it running.
		if relaunch != !wantChat {
			t.Errorf("%s to %s: relaunch = %v", c.from, c.to, relaunch)
		}
	}
}

func TestOffHoldsWhileATurnRuns(t *testing.T) {
	store, m, path := computerUseRig(t, computeruse.Apps, `{"harness_switches":{"computer_use":true}}`)
	m.streaming = true
	_, out, relaunch := runFeatures(t, m, "/computer-use off")
	if store.level != computeruse.Off || computerUseInChat(t, path) {
		t.Fatalf("off mid-turn: level=%q in chat=%v", store.level, computerUseInChat(t, path))
	}
	if relaunch {
		t.Error("the agent was restarted mid-turn")
	}
	if !strings.Contains(out, "Computer use is off") {
		t.Errorf("unexpected answer:\n%s", out)
	}
}

func TestTheSwitchAloneIsClearedByOffAndRaisesNothing(t *testing.T) {
	store, m, path := computerUseRig(t, computeruse.Off, `{"harness_switches":{"computer_use":true}}`)
	_, out, _ := runFeatures(t, m, "/computer-use")
	if !strings.Contains(out, "Computer use: Off") {
		t.Errorf("a switch with no level reads as on:\n%s", out)
	}
	runFeatures(t, m, "/computer-use off")
	if computerUseInChat(t, path) || len(store.saves) != 0 {
		t.Errorf("off left the switch on, or saved a level: %v", store.saves)
	}
}

func TestALevelSavedElsewhereCanBePutInChat(t *testing.T) {
	store, m, path := computerUseRig(t, computeruse.System, "")
	_, out, _ := runFeatures(t, m, "/computer-use")
	if !strings.Contains(out, "chat isn't using it yet: /computer-use system uses it in chat") {
		t.Errorf("the listing does not say chat lacks it:\n%s", out)
	}
	_, _, relaunch := runFeatures(t, m, "/computer-use system")
	if !computerUseInChat(t, path) || !relaunch || len(store.saves) != 0 {
		t.Errorf("in chat=%v relaunch=%v saves=%v", computerUseInChat(t, path), relaunch, store.saves)
	}
}

func TestAFailedSaveSaysSoAndLeavesChatAlone(t *testing.T) {
	store, m, path := computerUseRig(t, computeruse.Off, "")
	m, _, _ = runFeatures(t, m, "/computer-use system")
	store.err = errors.New("the vault is closed")
	_, out, relaunch := runFeatures(t, m, "/computer-use confirm")
	if computerUseInChat(t, path) || relaunch {
		t.Error("chat was changed though the level was not saved")
	}
	if !strings.Contains(out, "the vault is closed") || !strings.Contains(out, "Nothing was changed") {
		t.Errorf("the failure is not said:\n%s", out)
	}
}

func TestUnavailableStatesSayWhy(t *testing.T) {
	for want, block := range map[string]func(m *ChatModel){
		"Computer use works on Windows only for now.": func(*ChatModel) { computeruse.Supported = func() bool { return false } },
		"Locked off on this PC by GAIA_COMPUTER_USE.": func(*ChatModel) {
			computeruse.Env = func(k string) string { return map[string]string{computeruse.LockEnv: "0"}[k] }
		},
		"is too small for computer use. Choose a larger":      func(m *ChatModel) { m.modelID = "gemma4-it-e4b-FLM" },
		"Computer use needs the Fast and light agent. Switch": func(m *ChatModel) { *m = hostedGaiaModel(t) },
	} {
		_, m, _ := computerUseRig(t, computeruse.Off, "")
		block(&m)
		_, out, _ := runFeatures(t, m, "/computer-use")
		if !strings.Contains(out, want) {
			t.Errorf("the listing lacks %q:\n%s", want, out)
		}
		if strings.Contains(out, "Turn it on with") {
			t.Errorf("the listing still offers to turn it on:\n%s", out)
		}
	}
}

func TestComputerUseIsNotSentToTheAgentAsAQuestion(t *testing.T) {
	if !isComputerUseCommand("/computer-use") || !isComputerUseCommand(" /computer-use apps ") {
		t.Error("/computer-use is not recognised")
	}
	if isComputerUseCommand("/computer-users") || isComputerUseCommand("turn on /computer-use") {
		t.Error("something else is read as /computer-use")
	}
}
