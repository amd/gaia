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
	}
}

func key(s string) tea.KeyMsg {
	if s == " " {
		return tea.KeyMsg{Type: tea.KeySpace, Runes: []rune{' '}}
	}
	if s == "esc" {
		return tea.KeyMsg{Type: tea.KeyEsc}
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

func TestTurnedOffThisSessionSaysTheSessionKeepsIt(t *testing.T) {
	loadedAtLaunch(t)
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	m := press(newWith(f.store(), Session{ModelID: RecommendedModel}, 120, 40), " ")
	if got := view(m); !strings.Contains(got, "This session keeps it until GAIA is restarted.") {
		t.Errorf("turning it off mid-session must say the session still has it:\n%s", got)
	}
}

func TestTheNativeAgentHoldsItBack(t *testing.T) {
	f := &fakeStore{cfg: preflight.DeveloperModeConfig{Enabled: true}}
	got := view(newWith(f.store(), Session{ModelID: RecommendedModel, Native: true}, 120, 40))
	if !strings.Contains(got, "gaiacpp can't work on GAIA's code") || !strings.Contains(got, "/agent gaiapy") {
		t.Errorf("gaiacpp must be named as what stops it:\n%s", got)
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
	SetLaunch(Launch{Diagnostics: true, TracePath: "/tmp/t.jsonl", ControlAPI: true})
	got := view(newWith((&fakeStore{}).store(), Session{}, 120, 40))
	for _, want := range []string{"Diagnostics log on", "Event trace on /tmp/t.jsonl", "Control API on"} {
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
