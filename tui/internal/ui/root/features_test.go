// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/providers"
)

func saveFeatures(t *testing.T, path, body string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// twinsRegister answers every text-only twin registration with err.
func twinsRegister(t *testing.T, err error) {
	t.Helper()
	t.Cleanup(preflight.StubTextTwinForTest(func(context.Context, string, string) error { return err }))
}

// launchedArgs is the command line of the agent the session now runs.
func launchedArgs(t *testing.T, m FlagshipModel) string {
	t.Helper()
	sub, ok := m.chatClient.c.(*client.SubprocessClient)
	if !ok {
		t.Fatalf("the session's client is %T, not a spawned agent", m.chatClient.c)
	}
	return " " + strings.Join(sub.LaunchArgs(), " ") + " "
}

// A /features change relaunches the same agent through the gate, keeping the
// transcript, and the new agent is started with the flags the change saved.
func TestFeaturesChangeRelaunchesTheAgent(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	t.Setenv(catalog.HarnessRAMEnv, "64")
	m, oldClient := programSession(t, f, preflight.FlagshipAgentNative)
	m.chat.AppendStatus("earlier line")

	// What `/features light` saves before it asks for the relaunch.
	saveFeatures(t, f.configPath, `{"harness_mode":"light"}`)
	updated, _ := m.Update(chat.FeaturesChangedMsg{})
	m = updated.(FlagshipModel)
	if m.activeView != viewPreflight || m.pending == nil || !m.pending.Native {
		t.Fatalf("no readiness gate for the relaunch: view=%v pending=%+v", m.activeView, m.pending)
	}
	m = passGate(t, m)
	m.chatClient.retiring.Wait()
	if !oldClient.closed {
		t.Fatal("the agent started with the old features is still running")
	}
	if !m.agent.Native || m.activeView != viewChat {
		t.Fatalf("the relaunch changed the agent program: %+v", m.agent)
	}
	all := transcript(m)
	if !strings.Contains(all, "earlier line") || !strings.Contains(all, featuresDivider) {
		t.Fatalf("the transcript or its divider did not survive the relaunch:\n%s", all)
	}
	if strings.Count(all, featuresRestarting) != 1 || strings.Contains(all, "gaia daemon restart") {
		t.Errorf("want one line saying the agent restarts, and none about the daemon:\n%s", all)
	}
	args := launchedArgs(t, m)
	for _, flag := range []string{" --no-memory ", " --no-documents ", " --no-vision ", " --no-skills ", " --no-pictures ", " --no-audio-tools ", " --no-email ", " --max-helpers 0 "} {
		if !strings.Contains(args, flag) {
			t.Errorf("the relaunched gaiacpp was not started with%s: argv =%s", flag, args)
		}
	}
	if strings.Contains(args, "--no-web") || strings.Contains(args, "--ctx-size") {
		t.Errorf("the relaunched gaiacpp got a flag Light does not set: argv =%s", args)
	}

	// Back to Full: the next relaunch carries none of them.
	saveFeatures(t, f.configPath, `{"harness_mode":"full"}`)
	updated, _ = m.Update(chat.FeaturesChangedMsg{})
	m = passGate(t, updated.(FlagshipModel))
	if args := launchedArgs(t, m); strings.Contains(args, "--no-") || strings.Contains(args, "--max-helpers") {
		t.Errorf("Full relaunched gaiacpp with a part switched off: argv =%s", args)
	}
}

// An agent the daemon runs cannot be restarted from here: one line says how, and none says it restarts.
func TestFeaturesChangeOnADaemonAgentSaysHowToRestart(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary)
	m, _ := programSession(t, f, preflight.FlagshipAgentPython)
	m.agent.Transport = catalog.TransportDaemon
	before := len(m.chat.Messages())
	updated, _ := m.Update(chat.FeaturesChangedMsg{})
	m = updated.(FlagshipModel)
	if m.activeView != viewChat || lastLine(t, m) != featuresDaemonRestart || !strings.Contains(lastLine(t, m), "gaia daemon restart") {
		t.Fatalf("view=%v last line: %s", m.activeView, lastLine(t, m))
	}
	if added := len(m.chat.Messages()) - before; added != 1 || strings.Contains(transcript(m), "Restarting the agent") {
		t.Fatalf("%d lines were added; the transcript also says the agent restarts:\n%s", added, transcript(m))
	}
}

// The relaunch restores the build the new features run: with image reading now
// off, the remembered model becomes its text-only twin, and back again.
func TestFeaturesRelaunchFollowsImageReadingToTheTextTwin(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	twinsRegister(t, nil)
	for _, step := range []struct{ config, want string }{
		{`{"harness_mode":"light"}`, "user.Qwen3.5-2B-Text-GGUF"},
		{`{"harness_mode":"full"}`, "Qwen3.5-2B-GGUF"},
	} {
		saveFeatures(t, path, step.config)
		m, _ := programSession(t, f, preflight.FlagshipAgentNative)
		start := "Qwen3.5-2B-GGUF"
		if step.want == start {
			start = "user.Qwen3.5-2B-Text-GGUF"
		}
		m = m.WithSavedModel(preflight.LastModel{Provider: "local", Model: start})
		updated, _ := m.Update(chat.FeaturesChangedMsg{})
		m = updated.(FlagshipModel)
		if provider, model, ok := m.restoring(m.agent); !ok || model != step.want || provider != "local" {
			t.Errorf("%s: the relaunch restores %q (%s), want %q", step.config, model, provider, step.want)
		}
	}
}

// A twin Lemonade cannot be given (it is down) is never restored: the vision build stays.
func TestFeaturesRelaunchKeepsTheVisionModelWhenTheTwinCannotBeSetUp(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	saveFeatures(t, f.configPath, `{"harness_mode":"light"}`)
	twinsRegister(t, lemonade.ErrUnreachable)
	m, _ := programSession(t, f, preflight.FlagshipAgentNative)
	m = m.WithSavedModel(preflight.LastModel{Provider: "local", Model: "Qwen3.5-2B-GGUF"})
	updated, _ := m.Update(chat.FeaturesChangedMsg{})
	m = updated.(FlagshipModel)
	if _, model, _ := m.restoring(m.agent); model != "Qwen3.5-2B-GGUF" {
		t.Errorf("the relaunch restores %q, a twin that was never registered", model)
	}
}

// Backing out of the relaunch gate: the features stay saved, the agent keeps
// its old ones, the chat says so, and the remembered model is the running one.
func TestCancellingTheFeaturesRelaunchSaysNothingWasAppliedAndRestoresTheModel(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	saveFeatures(t, f.configPath, `{"harness_mode":"light"}`)
	twinsRegister(t, nil)
	m, oldClient := programSession(t, f, preflight.FlagshipAgentNative)
	m = m.WithSavedModel(preflight.LastModel{Provider: "local", Model: "Qwen3.5-2B-GGUF"})
	m.model = "Qwen3.5-4B-GGUF"
	updated, _ := m.Update(chat.FeaturesChangedMsg{})
	m = updated.(FlagshipModel)
	if _, model := m.last.get(); model != "user.Qwen3.5-2B-Text-GGUF" || m.model != "user.Qwen3.5-4B-Text-GGUF" {
		t.Fatalf("test setup: the gate is not for the twins: last=%q launch=%q", model, m.model)
	}

	updated, _ = m.cancelFromGate()
	m = updated.(FlagshipModel)
	if m.activeView != viewChat || oldClient.closed {
		t.Fatalf("cancelling left the chat or stopped the agent: view=%v closed=%v", m.activeView, oldClient.closed)
	}
	if got := lastLine(t, m); got != featuresNotApplied || strings.Contains(got, "Switch cancelled") {
		t.Errorf("last line = %q", got)
	}
	if _, model := m.last.get(); model != "Qwen3.5-2B-GGUF" || m.model != "Qwen3.5-4B-GGUF" {
		t.Errorf("the models the agent runs were not restored: last=%q launch=%q", model, m.model)
	}
	if m.featuresRelaunch != nil || m.pendingTranscript != nil {
		t.Error("the cancelled relaunch is still pending")
	}
	// The features themselves stay saved.
	if s, _, err := preflight.ReadHarnessSetup(); err != nil || s.Mode != "light" {
		t.Errorf("setup=%+v err=%v", s, err)
	}
}

// A local model picked on the gate runs as the saved features run it; a cloud pick is untouched.
func TestAPickAtTheGateFollowsTheSavedFeatures(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	saveFeatures(t, path, `{"harness_mode":"light"}`)
	twinsRegister(t, nil)
	for picked, want := range map[string]string{
		"Qwen3.5-2B-GGUF":     "user.Qwen3.5-2B-Text-GGUF",
		"Gemma-4-E4B-it-GGUF": "Gemma-4-E4B-it-GGUF",
		"amd.gpt-4.1":         "amd.gpt-4.1",
	} {
		m := providerBlockedRoot(t)
		panel := providers.New("", 80, 24)
		m.providerPanel = &panel
		updated, _ := m.Update(providers.SelectedMsg{ID: picked})
		m = updated.(FlagshipModel)
		m.preflight.Cancel()
		if m.model != want || m.startupModel != want || m.localOptions(m.agent).Model != want {
			t.Errorf("picked %q: launch=%q startup=%q gate=%q, want %q", picked, m.model, m.startupModel, m.localOptions(m.agent).Model, want)
		}
	}
}

// A model named at launch (--model) is settled once the gate has passed, when Lemonade answers.
func TestALaunchModelFollowsTheSavedFeaturesOnceTheGatePasses(t *testing.T) {
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	saveFeatures(t, f.configPath, `{"harness_mode":"light"}`)
	twinsRegister(t, nil)
	m, _ := programSession(t, f, preflight.FlagshipAgentNative)
	m = m.WithModel("Qwen3.5-2B-GGUF")
	updated, _ := m.beginPreflight(m.agent)
	m = passGate(t, updated.(FlagshipModel))
	if args := launchedArgs(t, m); !strings.Contains(args, " --model user.Qwen3.5-2B-Text-GGUF ") {
		t.Errorf("gaiacpp was started on the vision build with image reading off: argv =%s", args)
	}
}
