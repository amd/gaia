// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package root

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/ui/chat"
)

const (
	onAcceptEdits = "⏵⏵ accept edits (shift+tab)"
	onAsk         = "ask mode (shift+tab)"
	onWorkspace   = "⏵⏵ workspace (shift+tab)"
	onFullAccess  = "/full-access off"
)

// startHome is a throwaway home folder holding config.json, and a plain folder
// GAIA is started in.
func startHome(t *testing.T, config string) (home, folder string) {
	t.Helper()
	home = t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(home, "config.json"))
	if config != "" {
		writeFile(t, filepath.Join(home, "config.json"), config)
	}
	folder = filepath.Join(home, "notes")
	if err := os.Mkdir(folder, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(folder)
	return home, folder
}

func writeFile(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func trustAnswer(t *testing.T, home, folder, decision string) {
	t.Helper()
	real, err := filepath.EvalSymlinks(folder)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(map[string]any{real: map[string]string{"decision": decision}})
	writeFile(t, filepath.Join(home, "project_trust.json"), string(raw))
}

func launched(t *testing.T, m FlagshipModel, id string) FlagshipModel {
	t.Helper()
	updated, _ := m.launchAgent(fixtureAgent(t, id), true)
	return updated.(FlagshipModel)
}

func fresh(fullAccess bool) FlagshipModel {
	return FlagshipModel{chatClient: &clientBox{}, fullAccess: fullAccess}
}

func pressShiftTab(m FlagshipModel) FlagshipModel {
	updated, _ := m.chat.Update(tea.KeyMsg{Type: tea.KeyShiftTab})
	c := updated.(chat.ChatModel)
	m.chat = &c
	return m
}

// wantMode reads the mode off the status bar of a 110-column window.
func wantMode(t *testing.T, m FlagshipModel, want string) {
	t.Helper()
	updated, _ := m.chat.Update(tea.WindowSizeMsg{Width: 110, Height: 32})
	lines := strings.Split(strings.TrimRight(ansi.Strip(updated.(chat.ChatModel).View()), "\n"), "\n")
	if bar := lines[len(lines)-1]; !strings.Contains(bar, want) {
		t.Errorf("the status bar reads %q, want %q", strings.TrimSpace(bar), want)
	}
}

func TestANewSessionStartsInAcceptEdits(t *testing.T) {
	for name, config := range map[string]string{"no config": "", "ask_mode off": `{"ask_mode": false}`} {
		t.Run(name, func(t *testing.T) {
			startHome(t, config)
			m := launched(t, fresh(false), catalog.FlagshipID)
			wantMode(t, m, onAcceptEdits)
			for _, msg := range m.chat.Messages() {
				if strings.Contains(msg.Content, "ccept edits") {
					t.Errorf("the default mode needs no announcement: %q", msg.Content)
				}
			}
		})
	}
}

func TestASessionStartsInAskWhenToldToAsk(t *testing.T) {
	for name, config := range map[string]string{
		"ask_mode on": `{"ask_mode": true}`, "not a boolean": `{"ask_mode": "yes"}`, "damaged config": `{"ask_mode"`,
	} {
		t.Run(name, func(t *testing.T) {
			startHome(t, config)
			wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAsk)
		})
	}
}

func TestAHomeFolderOrDriveRootStartsInAsk(t *testing.T) {
	home, _ := startHome(t, "")
	for name, folder := range map[string]string{
		"home": home, "drive root": filepath.VolumeName(home) + string(filepath.Separator),
	} {
		t.Run(name, func(t *testing.T) {
			t.Chdir(folder)
			wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAsk)
		})
	}
}

// Trust gates what the agent reads from a project, not accept edits, so the
// start mode has to look at it itself.
func TestAnUntrustedProjectStartsInAsk(t *testing.T) {
	for _, marker := range []string{".git", "package.json", "AGENTS.md"} {
		for _, tc := range []struct {
			decision string
			want     string
		}{{"", onAsk}, {"declined", onAsk}, {"trusted", onAcceptEdits}} {
			t.Run(marker+" "+tc.decision, func(t *testing.T) {
				home, project := startHome(t, "")
				writeFile(t, filepath.Join(project, marker), "x")
				inside := filepath.Join(project, "src")
				if err := os.Mkdir(inside, 0o755); err != nil {
					t.Fatal(err)
				}
				t.Chdir(inside)
				if tc.decision != "" {
					trustAnswer(t, home, project, tc.decision)
				}
				m := launched(t, fresh(false), catalog.FlagshipID)
				wantMode(t, m, tc.want)
				said := false
				for _, msg := range m.chat.Messages() {
					said = said || strings.Contains(msg.Content, "gaia trust add")
				}
				if said != (tc.want == onAsk) {
					t.Errorf("says how to trust the project: %v, in %s", said, tc.want)
				}
			})
		}
	}
}

func TestADeclinedPlainFolderStartsInAsk(t *testing.T) {
	home, folder := startHome(t, "")
	trustAnswer(t, home, folder, "declined")
	wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAsk)
}

func TestAConnectionWithoutAcceptEditsStartsInAsk(t *testing.T) {
	startHome(t, "")
	c := startMode(catalog.Agent{ID: catalog.FlagshipID}, chat.NewChatModelForFlagship(&nullClient{}, "gaia", "GAIA", true))
	m := FlagshipModel{chat: &c}
	wantMode(t, m, onAsk)
	if n := len(c.Messages()); n != 0 {
		t.Errorf("%d lines about a mode this connection doesn't have", n)
	}
}

func TestOtherLaunchModesWin(t *testing.T) {
	home, folder := startHome(t, "")
	wantMode(t, launched(t, fresh(true), catalog.FlagshipID), onFullAccess)

	raw, _ := json.Marshal(map[string]any{"workspace_folders": []string{folder}})
	writeFile(t, filepath.Join(home, "config.json"), string(raw))
	wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onWorkspace)
}

// A restarted agent (/features, /agent, /sessions) comes back in the mode the
// person left the session in.
func TestRestartingTheAgentKeepsTheMode(t *testing.T) {
	t.Run("ask picked over the default", func(t *testing.T) {
		startHome(t, "")
		m := pressShiftTab(launched(t, fresh(false), catalog.FlagshipID))
		wantMode(t, m, onAsk)
		m = launched(t, m, catalog.FlagshipID)
		wantMode(t, m, onAsk)
		m.resumeID = "other-session"
		wantMode(t, launched(t, m, catalog.FlagshipID), onAsk)
	})
	t.Run("accept edits picked over ask_mode", func(t *testing.T) {
		startHome(t, `{"ask_mode": true}`)
		m := pressShiftTab(launched(t, fresh(false), catalog.FlagshipID))
		wantMode(t, launched(t, m, catalog.FlagshipID), onAcceptEdits)
	})
	t.Run("full access turned off", func(t *testing.T) {
		startHome(t, "")
		m := pressShiftTab(launched(t, fresh(true), catalog.FlagshipID))
		wantMode(t, launched(t, m, catalog.FlagshipID), onAsk)
	})
	t.Run("workspace turned off in a trusted folder", func(t *testing.T) {
		home, folder := startHome(t, "")
		raw, _ := json.Marshal(map[string]any{"workspace_folders": []string{folder}})
		writeFile(t, filepath.Join(home, "config.json"), string(raw))
		m := pressShiftTab(launched(t, fresh(false), catalog.FlagshipID))
		wantMode(t, launched(t, m, catalog.FlagshipID), onAsk)
	})
}

// Full access confirmed by hand survives a restart of the same session, and is
// never carried into another one.
func TestFullAccessStaysWithItsSession(t *testing.T) {
	startHome(t, "")
	m := pressShiftTab(launched(t, fresh(true), catalog.FlagshipID)) // off
	m.fullAccess = false
	m = pressShiftTab(pressShiftTab(m)) // accept edits, then full access again
	wantMode(t, m, onFullAccess)
	m = launched(t, m, catalog.FlagshipID)
	wantMode(t, m, onFullAccess)

	m.resumeID = "other-session"
	wantMode(t, launched(t, m, catalog.FlagshipID), onAcceptEdits)
}
