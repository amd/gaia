// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"errors"
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/computeruse"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/providers"
)

// offerRig is a first launch whose gate just had a model picked on it. seen
// is what config.json holds; marks counts the saves that the step was shown.
type offerRig struct {
	seen  bool
	marks int
	asked []string
}

func firstLaunchPick(t *testing.T, show bool, note string) (FlagshipModel, *offerRig) {
	t.Helper()
	rig := &offerRig{}
	oldStep, oldSeen, oldMark, oldOffer := computerUseStep, computerUseOfferSeen, markComputerUseOfferSeen, offerComputerUse
	t.Cleanup(func() {
		computerUseStep, computerUseOfferSeen, markComputerUseOfferSeen, offerComputerUse = oldStep, oldSeen, oldMark, oldOffer
	})
	computerUseStep = func() *modelsetup.ComputerUseStep {
		return &modelsetup.ComputerUseStep{Native: true, Agent: "GAIA", SetSwitch: func(bool) error { return nil }}
	}
	computerUseOfferSeen = func() (bool, error) { return rig.seen, nil }
	markComputerUseOfferSeen = func() error {
		rig.seen, rig.marks = true, rig.marks+1
		return nil
	}
	offerComputerUse = func(step modelsetup.ComputerUseStep, model string, motion modelsetup.Motion) (*modelsetup.Model, string) {
		rig.asked = append(rig.asked, model)
		if !show {
			return nil, note
		}
		panel := modelsetup.NewComputerUse(step, model, motion)
		return &panel, ""
	}
	// The step reads the saved level when it opens: never this PC's.
	oldSaved, oldSupported := computeruse.Saved, computeruse.Supported
	t.Cleanup(func() { computeruse.Saved, computeruse.Supported = oldSaved, oldSupported })
	computeruse.Supported = func() bool { return false }

	m := providerBlockedRoot(t)
	next, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("p")})
	next, _ = next.(FlagshipModel).Update(providers.SelectedMsg{ID: "Qwen3.6-35B-A3B-GGUF"})
	m = next.(FlagshipModel)
	t.Cleanup(func() {
		if m.preflight != nil {
			m.preflight.Cancel()
		}
	})
	next, _ = m.Update(tea.WindowSizeMsg{Width: 100, Height: 40})
	return next.(FlagshipModel), rig
}

func proceed(t *testing.T, m FlagshipModel) FlagshipModel {
	t.Helper()
	next, cmd := m.Update(preflight.ProceedMsg{AgentID: catalog.FlagshipID})
	if n := next.(FlagshipModel); n.computerUseCheck != nil {
		next, _ = n.Update(cmd())
	}
	return next.(FlagshipModel)
}

func TestPendingComputerUseCheckDoesNotHoldTheGateOrReopenAfterSkip(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	proceed := preflight.ProceedMsg{AgentID: catalog.FlagshipID}
	next, check := m.Update(proceed)
	m = next.(FlagshipModel)
	if check == nil || len(rig.asked) != 0 || rig.marks != 0 || m.computerUse != nil {
		t.Fatal("the check ran on the UI thread or was marked seen before display")
	}
	for i := 0; i < 20; i++ {
		_ = m.View()
	}
	next, duplicate := m.Update(proceed)
	m = next.(FlagshipModel)
	if duplicate != nil || m.computerUseCheck == nil || len(rig.asked) != 0 {
		t.Fatal("a second proceed started another check")
	}
	next, _ = m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = next.(FlagshipModel)
	if m.preflight != nil || m.computerUseCheck != nil {
		t.Fatal("enter did not skip the pending offer")
	}
	next, _ = m.Update(check())
	m = next.(FlagshipModel)
	if m.computerUse != nil || len(rig.asked) != 1 || rig.marks != 0 {
		t.Fatal("a late result opened or marked the skipped offer")
	}
}

func TestAFirstLaunchThatPickedItsModelShowsTheComputerUseStepBeforeChat(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	m = proceed(t, m)
	if m.computerUse == nil || m.ControlSnapshot().Overlay != "computer-use-offer" {
		t.Fatalf("the step did not open: overlay %q", m.ControlSnapshot().Overlay)
	}
	if m.chat != nil || m.preflight == nil {
		t.Fatal("chat started before the step was answered")
	}
	if rig.marks != 1 || len(rig.asked) != 1 || rig.asked[0] != "Qwen3.6-35B-A3B-GGUF" {
		t.Fatalf("marks = %d, asked about %v; want one mark, for the picked model", rig.marks, rig.asked)
	}
	screen := strings.Join(strings.Fields(ansi.Strip(m.View())), " ")
	if !strings.Contains(screen, "Computer use (optional)") || !strings.Contains(screen, "enter start chatting") {
		t.Fatalf("the screen is not the step:\n%s", ansi.Strip(m.View()))
	}

	// Its keys are its own: p is not the gate's provider key here.
	next, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("p")})
	m = next.(FlagshipModel)
	if m.providerPanel != nil || m.computerUse == nil {
		t.Fatal("a key on the step reached the gate behind it")
	}
	// Nor does a late ProceedMsg start chat under it.
	if m = proceed(t, m); m.computerUse == nil || m.preflight == nil {
		t.Fatal("a second ProceedMsg went past the step")
	}

	// Enter leaves it off and goes on to chat.
	next, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = next.(FlagshipModel)
	if cmd == nil {
		t.Fatal("enter on the step did nothing")
	}
	if done, ok := cmd().(modelsetup.FinishedMsg); !ok || done.ComputerUseChanged {
		t.Fatalf("enter sent %#v, want an unchanged FinishedMsg", cmd())
	}
	next, _ = m.Update(modelsetup.FinishedMsg{})
	m = next.(FlagshipModel)
	if m.computerUse != nil || m.preflight != nil || m.pending != nil {
		t.Fatal("answering the step did not carry on past the gate")
	}
	if rig.marks != 1 || len(rig.asked) != 1 {
		t.Fatalf("the step was asked about again: marks %d, asked %v", rig.marks, rig.asked)
	}
}

func TestCtrlCOnTheComputerUseStepLeavesGAIA(t *testing.T) {
	m, _ := firstLaunchPick(t, true, "")
	m = proceed(t, m)
	_, cmd := m.Update(tea.KeyMsg{Type: tea.KeyCtrlC})
	if cmd == nil {
		t.Fatal("ctrl+c did nothing")
	}
	if _, quit := cmd().(tea.QuitMsg); !quit {
		t.Fatalf("ctrl+c sent %#v, want quit", cmd())
	}
}

func TestALaterLaunchDoesNotShowTheComputerUseStepAgain(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	rig.seen = true
	m = proceed(t, m)
	if m.computerUse != nil || rig.marks != 0 || len(rig.asked) != 0 {
		t.Fatalf("a home that saw the step was shown it again: marks %d, asked %v", rig.marks, rig.asked)
	}
	if m.preflight != nil {
		t.Fatal("the launch did not carry on past the gate")
	}
}

func TestALaunchThatPickedNoModelDoesNotShowTheComputerUseStep(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	m.startupKind = chat.StartupRestore
	m = proceed(t, m)
	if m.computerUse != nil || rig.marks != 0 || len(rig.asked) != 0 {
		t.Fatal("a launch with no model picked at the gate showed the step")
	}
}

func TestAPickAtAnAgentSwitchGateDoesNotShowTheComputerUseStep(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	live, _ := liveChatModel(t, catalog.FlagshipID)
	m.chat = live.chat
	if _, check := m.offerComputerUseOnce(); check != nil || rig.marks != 0 {
		t.Fatal("a gate over a running chat showed the first-launch step")
	}
}

// Compact model, locked, already on, unsupported OS: modelsetup says no, with no note.
func TestWhereComputerUseCouldNotBeTurnedOnTheStepIsSkippedAndKeptForLater(t *testing.T) {
	m, rig := firstLaunchPick(t, false, "")
	m = proceed(t, m)
	if m.computerUse != nil || m.preflight != nil {
		t.Fatal("the step showed, or held the launch, where it has nothing to offer")
	}
	if rig.marks != 0 || m.launchNotice != "" {
		t.Fatalf("marks = %d, notice = %q; want neither", rig.marks, m.launchNotice)
	}
}

func TestWithTheControlAPITheLaunchSaysWhyAndDoesNotWait(t *testing.T) {
	note := "Optional: computer use is off and can't be turned on here. " + "why"
	m, rig := firstLaunchPick(t, false, note)
	m = proceed(t, m)
	if m.computerUse != nil || m.preflight != nil {
		t.Fatal("an unattended launch waited on the step")
	}
	if rig.marks != 0 {
		t.Error("a launch no person could answer used up the one showing")
	}
	said := m.launchNotice
	if m.chat != nil {
		for _, msg := range m.chat.Messages() {
			said += "\n" + msg.Content
		}
	}
	if !strings.Contains(said, note) {
		t.Fatalf("the reason was not said: %q", said)
	}
}

func TestAConfigThatCannotBeReadSkipsTheStepAndSaysSo(t *testing.T) {
	m, rig := firstLaunchPick(t, true, "")
	computerUseOfferSeen = func() (bool, error) { return false, errors.New("cannot read config.json: denied") }
	next, check := m.offerComputerUseOnce()
	if check != nil || rig.marks != 0 || len(rig.asked) != 0 {
		t.Fatal("the step showed without knowing whether it had been shown")
	}
	if !strings.Contains(next.launchNotice, "cannot read config.json: denied") {
		t.Fatalf("the failure was not said: %q", next.launchNotice)
	}
}
