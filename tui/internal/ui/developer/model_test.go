// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package developer

import (
	"errors"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/ui/preflight"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
)

type fakeStore struct {
	cfg      preflight.DeveloperModeConfig
	writes   []bool
	writeErr error

	coder       preflight.DeveloperCoderConfig
	coderWrites [][2]string
	claude      bool

	tier       preflight.FeatureTierConfig
	tierWrites []string
}

func (f *fakeStore) store() Store {
	return Store{
		Read: func() preflight.DeveloperModeConfig { return f.cfg },
		Write: func(on bool) (string, error) {
			if f.writeErr != nil {
				return "", f.writeErr
			}
			f.writes = append(f.writes, on)
			return "/home/u/.gaia/config.json", nil
		},
		ReadCoder: func() preflight.DeveloperCoderConfig { return f.coder },
		WriteCoder: func(coder, model string) (string, error) {
			if f.writeErr != nil {
				return "", f.writeErr
			}
			f.coderWrites = append(f.coderWrites, [2]string{coder, model})
			return "/home/u/.gaia/config.json", nil
		},
		ClaudeInstalled: func() bool { return f.claude },
		ReadTier:        func() preflight.FeatureTierConfig { return f.tier },
		WriteTier: func(tier string) (string, error) {
			if f.writeErr != nil {
				return "", f.writeErr
			}
			f.tierWrites = append(f.tierWrites, tier)
			return "/home/u/.gaia/config.json", nil
		},
	}
}

func key(s string) tea.KeyMsg {
	if s == " " {
		return tea.KeyMsg{Type: tea.KeySpace, Runes: []rune{' '}}
	}
	if s == "esc" {
		return tea.KeyMsg{Type: tea.KeyEsc}
	}
	if s == "down" {
		return tea.KeyMsg{Type: tea.KeyDown}
	}
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)}
}

func view(m Model) string { return strings.Join(strings.Fields(ansi.Strip(m.View())), " ") }

func press(m Model, s string) Model {
	updated, _ := m.Update(key(s))
	return updated.(Model)
}

func TestOffShowsTheSwitchAndWhatItDoes(t *testing.T) {
	f := &fakeStore{}
	m := newWith(f.store(), Session{ModelID: "Gemma-4-E4B-it-GGUF"}, 100, 40)
	got := view(m)
	for _, want := range []string{
		"[ ] Developer mode", "Off.",
		"Lets GAIA work on its own code",
		"Runs only when the chat model is DeepSeek on Fireworks",
		"This launch", "Diagnostics log off start with --dev",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("the screen is missing %q:\n%s", want, got)
		}
	}
}

func TestSpaceSavesTheSwitchAndSaysWhenItApplies(t *testing.T) {
	f := &fakeStore{}
	m := press(newWith(f.store(), Session{ModelID: RecommendedModel}, 100, 40), " ")
	if len(f.writes) != 1 || !f.writes[0] {
		t.Fatalf("space must save developer mode on, wrote %v", f.writes)
	}
	got := view(m)
	for _, want := range []string{"[x] Developer mode", "Saved in /home/u/.gaia/config.json", "Restart GAIA to apply", "On from the next launch: restart GAIA to load it."} {
		if !strings.Contains(got, want) {
			t.Errorf("after turning it on the screen is missing %q:\n%s", want, got)
		}
	}
	m = press(m, " ")
	if len(f.writes) != 2 || f.writes[1] {
		t.Fatalf("a second space must save it off, wrote %v", f.writes)
	}
	if !strings.Contains(view(m), "[ ] Developer mode") {
		t.Error("the box stayed ticked after turning it off")
	}
}

func TestAnotherModelHoldsItBackInWords(t *testing.T) {
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	got := view(newWith(f.store(), Session{ModelID: "Qwen3.6-35B-A3B-GGUF"}, 120, 40))
	for _, want := range []string{"On, but not running", "Qwen3.6-35B-A3B-GGUF", "DeepSeek on Fireworks", "/model " + RecommendedModel} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q:\n%s", want, got)
		}
	}
}

func loadedAtLaunch(t *testing.T) {
	t.Helper()
	old := launch
	t.Cleanup(func() { launch = old })
	SetLaunch(Launch{DeveloperMode: true})
}

func TestLoadedAtLaunchOnADeveloperModel(t *testing.T) {
	loadedAtLaunch(t)
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	if got := view(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40)); !strings.Contains(got, "On. It runs in sessions started on DeepSeek on Fireworks.") {
		t.Errorf("loaded at launch on a developer model must read as on:\n%s", got)
	}
}

// Reopening the screen after turning it on must not claim the running agent has it.
func TestTurnedOnThisSessionNeverReadsAsLoaded(t *testing.T) {
	f := &fakeStore{}
	m := press(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40), " ")
	f.cfg = preflight.DeveloperModeConfig{Enabled: m.Enabled()}
	got := view(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40))
	if !strings.Contains(got, "On from the next launch: restart GAIA to load it.") || strings.Contains(got, "It runs in sessions") {
		t.Errorf("a switch turned on after launch is not loaded yet:\n%s", got)
	}
}

func TestTurnedOffThisSessionExplainsStaleTools(t *testing.T) {
	loadedAtLaunch(t)
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	m := press(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40), " ")
	if got := view(m); !strings.Contains(got, "Off. Restart GAIA to remove the tools") || strings.Contains(got, "to apply it") {
		t.Errorf("turning it off mid-session must explain when tools disappear:\n%s", got)
	}
}

func TestNativeDeveloperModeExplainsTheMissingService(t *testing.T) {
	t.Setenv("GAIA_ENGINEERING_PYTHON", "")
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	got := view(newWith(f.store(), Session{ModelID: RecommendedModel, Native: true}, 120, 40))
	if !strings.Contains(got, "GAIA_ENGINEERING_PYTHON") || strings.Contains(got, "/agent gaiapy") {
		t.Errorf("missing service must be explained:\n%s", got)
	}
}

func TestTheEnvironmentLocksTheSwitch(t *testing.T) {
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true, Locked: true}}
	m := press(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40), " ")
	if len(f.writes) != 0 {
		t.Fatalf("a locked switch must save nothing, wrote %v", f.writes)
	}
	got := view(m)
	if !strings.Contains(got, "[x] Developer mode") || !strings.Contains(got, "GAIA_DEVELOPER_MODE decides developer mode for this launch") {
		t.Errorf("a locked switch must stay on and say why:\n%s", got)
	}
}

func TestAFailedSaveLeavesTheSwitchAndShowsTheReason(t *testing.T) {
	f := &fakeStore{writeErr: errors.New("config.json is locked")}
	m := press(newWith(f.store(), Session{}, 100, 40), " ")
	got := view(m)
	if m.Enabled() || !strings.Contains(got, "Could not save developer mode: config.json is locked") {
		t.Errorf("a failed save must leave it off and say why:\n%s", got)
	}
}

func TestAnUnreadableSettingIsShownNotReadAsOff(t *testing.T) {
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Err: errors.New("cannot read config.json: permission denied")}}
	if got := view(newWith(f.store(), Session{}, 100, 40)); !strings.Contains(got, "permission denied") {
		t.Errorf("the read failure is missing:\n%s", got)
	}
}

func TestLaunchFlagsAreShown(t *testing.T) {
	old := launch
	defer func() { launch = old }()
	SetLaunch(Launch{Diagnostics: true, LogPath: "/g/logs/gaia-tui.log", TracePath: "/tmp/t.jsonl", ControlAPI: true})
	got := view(newWith((&fakeStore{}).store(), Session{}, 120, 40))
	for _, want := range []string{"Diagnostics log on /g/logs/gaia-tui.log", "Event trace on /tmp/t.jsonl", "Control API on"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q:\n%s", want, got)
		}
	}
}

func TestEscClosesAndTheSwitchStaysOnScreenWhenShort(t *testing.T) {
	m := newWith((&fakeStore{}).store(), Session{}, 60, 8)
	if !strings.Contains(view(m), "Developer mode") {
		t.Error("a short window must still show the switch")
	}
	_, cmd := m.Update(key("esc"))
	if cmd == nil {
		t.Fatal("esc must close the screen")
	}
	if _, ok := cmd().(ClosedMsg); !ok {
		t.Fatal("esc must report ClosedMsg")
	}
}

func TestGaiaFixesOnTheRecommendedModelUntilAChoiceIsSaved(t *testing.T) {
	got := view(newWith((&fakeStore{claude: true}).store(), Session{}, 100, 40))
	if !strings.Contains(got, "Fixes are done by GAIA on DeepSeek V4.1 Flash 1214 (Ultra-fast)") {
		t.Errorf("the coder row must show GAIA on the recommended model:\n%s", got)
	}
}

func TestSpaceOnTheCoderRowCyclesBothRoutesAndClaudeCode(t *testing.T) {
	f := &fakeStore{claude: true}
	m := press(press(newWith(f.store(), Session{}, 100, 40), "down"), " ")
	if len(f.writes) != 0 {
		t.Fatalf("the coder row must not flip developer mode, wrote %v", f.writes)
	}
	if len(f.coderWrites) != 1 || f.coderWrites[0] != [2]string{CoderGaia, RecommendedModel} ||
		strings.Contains(view(m), "Ultra-fast") {
		t.Fatalf("space must save the standard route, wrote %v", f.coderWrites)
	}
	m = press(m, " ")
	if len(f.coderWrites) != 2 || f.coderWrites[1] != [2]string{CoderClaudeCode, ""} {
		t.Fatalf("space must save Claude Code and leave the model alone, wrote %v", f.coderWrites)
	}
	if got := view(m); !strings.Contains(got, "Fixes are done by Claude Code") || !strings.Contains(got, "The next fix uses it.") {
		t.Errorf("the row must show Claude Code and when it applies:\n%s", got)
	}
	press(m, " ")
	if len(f.coderWrites) != 3 || f.coderWrites[2] != [2]string{CoderGaia, UltraFastModel} {
		t.Fatalf("a third space must go back to GAIA on Ultra-fast, wrote %v", f.coderWrites)
	}
}

func TestClaudeCodeCannotBeChosenWhereItIsNotInstalled(t *testing.T) {
	f := &fakeStore{coder: preflight.DeveloperCoderConfig{Coder: CoderGaia, Model: RecommendedModel}}
	m := press(press(newWith(f.store(), Session{}, 100, 40), "down"), " ")
	if len(f.coderWrites) != 1 || f.coderWrites[0] != [2]string{CoderGaia, UltraFastModel} {
		t.Fatalf("only GAIA may be saved, wrote %v", f.coderWrites)
	}
	got := view(m)
	for _, want := range []string{"Fixes are done by GAIA on", "Claude Code is not installed", "can't be chosen", "claude.com/claude-code"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q:\n%s", want, got)
		}
	}
}

func TestInvalidSettingsAreNamedWithoutValues(t *testing.T) {
	const private = "private-value"
	for _, cfg := range []preflight.DeveloperCoderConfig{{Coder: private}, {Model: private}} {
		f := &fakeStore{coder: cfg, tier: preflight.FeatureTierConfig{Tier: private}, claude: true}
		got := view(newWith(f.store(), Session{}, 100, 40))
		if !strings.Contains(got, "developer_coder") || !strings.Contains(got, "feature_tier") || strings.Contains(got, private) {
			t.Errorf("diagnostics must name only settings:\n%s", got)
		}
	}
}

func TestAFailedCoderSaveKeepsTheChoiceAndShowsTheReason(t *testing.T) {
	f := &fakeStore{claude: true, writeErr: errors.New("disk full")}
	got := view(press(press(newWith(f.store(), Session{}, 100, 40), "down"), " "))
	if !strings.Contains(got, "Could not save who fixes: disk full") || !strings.Contains(got, "Fixes are done by GAIA on") {
		t.Errorf("a failed save must keep GAIA and say why:\n%s", got)
	}
}

func TestAToolSetCannotBeForcedWithDeveloperModeOff(t *testing.T) {
	f := &fakeStore{}
	m := press(press(press(newWith(f.store(), Session{}, 100, 40), "down"), "down"), " ")
	if len(f.tierWrites) != 0 {
		t.Fatalf("nothing may be saved while developer mode is off, wrote %v", f.tierWrites)
	}
	if got := view(m); !strings.Contains(got, "Turn developer mode on first") || !strings.Contains(got, "Applies only in developer mode") {
		t.Errorf("the screen must say why:\n%s", got)
	}
}

func TestClaudeCodeChosenButMissingSaysAFixCannotStart(t *testing.T) {
	f := &fakeStore{coder: preflight.DeveloperCoderConfig{Coder: CoderClaudeCode, Model: "not-a-model"}}
	m := newWith(f.store(), Session{}, 100, 40)
	if got := view(m); !strings.Contains(got, "Fixes are done by Claude Code") || !strings.Contains(got, "a fix can't start") {
		t.Fatalf("a missing Claude Code must be called out, not replaced:\n%s", got)
	}
	press(press(m, "down"), " ")
	if len(f.coderWrites) != 1 || f.coderWrites[0][0] != CoderGaia {
		t.Fatalf("space must move the choice to GAIA, wrote %v", f.coderWrites)
	}
}

func TestSpaceOnTheToolsRowForcesAllToolsAndWarns(t *testing.T) {
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	m := newWith(f.store(), Session{}, 100, 40)
	if !strings.Contains(view(m), "Tools for small models follow the model") {
		t.Fatalf("the row must start by following the model:\n%s", view(m))
	}
	m = press(press(press(m, "down"), "down"), " ")
	if len(f.tierWrites) != 1 || f.tierWrites[0] != "full" {
		t.Fatalf("space must save the full tier, wrote %v", f.tierWrites)
	}
	got := view(m)
	for _, want := range []string{"Tools for small models all tools", "haven't passed GAIA's tests", "Restart GAIA to apply"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q:\n%s", want, got)
		}
	}
	press(press(m, " "), " ")
	if len(f.tierWrites) != 3 || f.tierWrites[1] != "compact" || f.tierWrites[2] != "" {
		t.Fatalf("space must go on to compact, then back to the model, wrote %v", f.tierWrites)
	}
}

func TestTheEnvironmentLocksTheToolSet(t *testing.T) {
	f := &fakeStore{tier: preflight.FeatureTierConfig{Tier: "compact", Locked: true}}
	m := press(press(press(newWith(f.store(), Session{}, 100, 40), "down"), "down"), " ")
	if len(f.tierWrites) != 0 {
		t.Fatalf("a locked tool set must not be saved, wrote %v", f.tierWrites)
	}
	if got := view(m); !strings.Contains(got, "small-model set") || !strings.Contains(got, "GAIA_FEATURE_TIER decides") {
		t.Errorf("the lock must be explained:\n%s", got)
	}
}

func TestTheToolsRowSaysTheNativeAgentDoesNotReadIt(t *testing.T) {
	got := view(newWith((&fakeStore{}).store(), Session{Native: true}, 100, 40))
	if !strings.Contains(got, "gaiacpp doesn't read this setting") || !strings.Contains(got, "GAIA_FEATURE_TIER") {
		t.Errorf("the native agent's gap must be stated:\n%s", got)
	}
}
