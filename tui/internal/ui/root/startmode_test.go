// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package root

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/preflight"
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
	t.Setenv("GAIA_PROJECT_ROOT", "")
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

func TestUnreadableTrustDecisionsKeepAPlainFolderInAsk(t *testing.T) {
	for _, damaged := range []string{"{", "null", "[]"} {
		home, _ := startHome(t, "")
		writeFile(t, filepath.Join(home, "project_trust.json"), damaged)
		m := launched(t, fresh(false), catalog.FlagshipID)
		wantMode(t, m, onAsk)
		if !says(m, "project_trust.json") {
			t.Errorf("%s: nothing says why it asks", damaged)
		}
	}
}

func TestADamagedTrustEntryCountsForItsOwnFolderOnly(t *testing.T) {
	for _, damaged := range []string{`"x"`, `null`, `{"decision": 3}`, `{"decision": "maybe"}`} {
		home, folder := startHome(t, "")
		store := func(of string) {
			real, err := filepath.EvalSymlinks(of)
			if err != nil {
				t.Fatal(err)
			}
			key, _ := json.Marshal(real)
			writeFile(t, filepath.Join(home, "project_trust.json"), "{"+string(key)+": "+damaged+"}")
		}
		other := filepath.Join(home, "other")
		if err := os.Mkdir(other, 0o755); err != nil {
			t.Fatal(err)
		}
		store(other)
		wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAcceptEdits)
		store(folder)
		m := launched(t, fresh(false), catalog.FlagshipID)
		wantMode(t, m, onAsk)
		if !says(m, "type /trust") {
			t.Errorf("%s: nothing names /trust", damaged)
		}
		wantMode(t, typeTrust(t, m), onAcceptEdits)
		wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAcceptEdits)
	}
}

func says(m FlagshipModel, text string) bool {
	for _, msg := range m.chat.Messages() {
		if strings.Contains(msg.Content, text) {
			return true
		}
	}
	return false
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
// start mode has to look at it itself. The cases are shared with the test that
// runs `gaia trust add`, so the folder looked up is the one that command saves.
func TestAnUntrustedProjectStartsInAsk(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "tests", "fixtures", "project_folder_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var table struct {
		Cases []struct {
			ID, Start, Saved string
			Tree             []string
			Asks             bool
		}
	}
	if err := json.Unmarshal(raw, &table); err != nil || len(table.Cases) == 0 {
		t.Fatalf("no cases: %v", err)
	}
	for _, tc := range table.Cases {
		t.Run(tc.ID, func(t *testing.T) {
			home, _ := startHome(t, "")
			for _, entry := range tc.Tree {
				path := filepath.Join(home, filepath.FromSlash(entry))
				if strings.HasSuffix(entry, "/") {
					err = os.MkdirAll(path, 0o755)
				} else if err = os.MkdirAll(filepath.Dir(path), 0o755); err == nil {
					err = os.WriteFile(path, []byte("x"), 0o600)
				}
				if err != nil {
					t.Fatal(err)
				}
			}
			t.Chdir(filepath.Join(home, filepath.FromSlash(tc.Start)))
			saved := filepath.Join(home, filepath.FromSlash(tc.Saved))
			start := func(decision, want string) {
				t.Helper()
				m := launched(t, fresh(false), catalog.FlagshipID)
				wantMode(t, m, want)
				if asked := asksTrust(m); asked != (decision == "" && tc.Asks) {
					t.Errorf("%q: asks about the project: %v", decision, asked)
				}
				if said := says(m, "type /trust"); said != (decision == "declined") {
					t.Errorf("%q: names /trust: %v, in %s", decision, said, want)
				}
			}
			untrusted := onAcceptEdits
			if tc.Asks {
				untrusted = onAsk
			}
			start("", untrusted)
			trustAnswer(t, home, saved, "declined")
			start("declined", onAsk)
			trustAnswer(t, home, saved, "trusted")
			start("trusted", onAcceptEdits)

			if err := os.Remove(filepath.Join(home, "project_trust.json")); err != nil {
				t.Fatal(err)
			}
			m := launched(t, fresh(false), catalog.FlagshipID)
			if tc.Asks {
				m = tapKey(m, "y")
			} else {
				m = typeTrust(t, m)
			}
			wantMode(t, m, onAcceptEdits)
			for key := range savedTrust(t, home) {
				if real, _ := filepath.EvalSymlinks(saved); !strings.EqualFold(key, real) {
					t.Errorf("/trust saved %q, `gaia trust add` saves %q", key, real)
				}
			}
		})
	}
}

func tapKey(m FlagshipModel, key string) FlagshipModel {
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(key)}
	switch key {
	case "esc":
		msg = tea.KeyMsg{Type: tea.KeyEsc}
	case "enter":
		msg = tea.KeyMsg{Type: tea.KeyEnter}
	}
	updated, _ := m.chat.Update(msg)
	c := updated.(chat.ChatModel)
	m.chat = &c
	return m
}

func screenAt(m FlagshipModel, width int) string {
	updated, _ := m.chat.Update(tea.WindowSizeMsg{Width: width, Height: 32})
	return ansi.Strip(updated.(chat.ChatModel).View())
}

func asksTrust(m FlagshipModel) bool {
	return strings.Contains(screenAt(m, 110), "Trust this project?")
}

// guided is a project with instructions of its own and no saved answer.
func guided(t *testing.T, config string) (home, project string) {
	t.Helper()
	home, project = startHome(t, config)
	writeFile(t, filepath.Join(project, "AGENTS.md"), "x")
	return home, project
}

func TestTheTrustQuestionTakesOneKey(t *testing.T) {
	for _, tc := range []struct {
		key, saved, mode, next string
		asksAgain              bool
	}{
		{"y", "trusted", onAcceptEdits, onAcceptEdits, false},
		{"Y", "trusted", onAcceptEdits, onAcceptEdits, false},
		{"n", "declined", onAsk, onAsk, false},
		{"esc", "", onAsk, onAsk, true},
	} {
		t.Run(tc.key, func(t *testing.T) {
			home, _ := guided(t, "")
			m := tapKey(launched(t, fresh(false), catalog.FlagshipID), tc.key)
			if asksTrust(m) {
				t.Error("the question is still up")
			}
			wantMode(t, m, tc.mode)
			got := ""
			for _, answer := range savedTrust(t, home) {
				got = answer["decision"]
			}
			if got != tc.saved {
				t.Errorf("saved %q, want %q", got, tc.saved)
			}
			next := launched(t, fresh(false), catalog.FlagshipID)
			wantMode(t, next, tc.next)
			if asksTrust(next) != tc.asksAgain {
				t.Errorf("the next session asks again: %v", !tc.asksAgain)
			}
		})
	}
}

func TestTrustAnswersOnlyApplyToTheProjectThatWasShown(t *testing.T) {
	for _, tc := range []struct {
		change, key, decision, mode string
	}{
		{"nearer repository", "n", "declined", onAsk},
		{"tool servers", "y", "trusted", onAcceptEdits},
		{"added server", "n", "declined", onAsk},
		{"skills", "y", "trusted", onAcceptEdits},
		{"guidance", "n", "declined", onAsk},
	} {
		t.Run(tc.change, func(t *testing.T) {
			home, project := startHome(t, "")
			writeFile(t, filepath.Join(project, "go.mod"), "")
			start := filepath.Join(project, "src")
			if err := os.Mkdir(start, 0o755); err != nil {
				t.Fatal(err)
			}
			t.Chdir(start)
			if tc.change == "guidance" || tc.change == "added server" {
				writeFile(t, filepath.Join(project, "mcp_servers.json"), "{}")
			} else {
				writeFile(t, filepath.Join(project, "AGENTS.md"), "x")
			}
			m := launched(t, fresh(false), catalog.FlagshipID)
			if !asksTrust(m) {
				t.Fatal("no initial question")
			}
			switch tc.change {
			case "nearer repository":
				project = start
				writeFile(t, filepath.Join(project, "go.mod"), "")
				writeFile(t, filepath.Join(project, "AGENTS.md"), "x")
			case "tool servers":
				writeFile(t, filepath.Join(start, "mcp_servers.json"), "{}")
			case "added server":
				writeFile(t, filepath.Join(project, "mcp_servers.json"), `{"mcpServers":{"added":{}}}`)
			case "skills":
				if err := os.Mkdir(filepath.Join(project, ".claude"), 0o755); err != nil {
					t.Fatal(err)
				}
			case "guidance":
				writeFile(t, filepath.Join(project, "CLAUDE.md"), "x")
			}

			m = tapKey(m, tc.key)
			wantMode(t, m, onAsk)
			if !asksTrust(m) || len(savedTrust(t, home)) != 0 {
				t.Fatal("the stale answer must be discarded and the new project shown")
			}
			if tc.change == "tool servers" && !strings.Contains(screenAt(m, 110), "tool servers") {
				t.Fatal("the new question omits the tool servers")
			}
			m = tapKey(m, tc.key)
			wantMode(t, m, tc.mode)
			saved := savedTrust(t, home)
			if len(saved) != 1 || asksTrust(m) {
				t.Fatalf("expected one saved answer, got %v", saved)
			}
			for key, answer := range saved {
				real, err := filepath.EvalSymlinks(project)
				if err != nil || !strings.EqualFold(key, real) || answer["decision"] != tc.decision {
					t.Fatalf("wrong answer for %s: %v", project, saved)
				}
			}
		})
	}
}

func TestReplacingTheLaunchFolderInvalidatesTheTrustQuestion(t *testing.T) {
	// Windows keeps the working directory open. Inspect the launch folder
	// without changing into it so it can be renamed on every platform.
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(home, "config.json"))
	t.Setenv("GAIA_PROJECT_ROOT", "")
	t.Setenv("GAIA_AGENT_CHILD", "")
	project := filepath.Join(home, "project")
	start := filepath.Join(project, "src")
	if err := os.MkdirAll(start, 0o755); err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(project, "go.mod"), "")
	writeFile(t, filepath.Join(project, "AGENTS.md"), "x")
	shown := preflight.ReadStartMode(start).AskTrust
	if shown == nil {
		t.Fatal("expected a trust question for the parent project")
	}
	if err := os.Rename(start, filepath.Join(project, "old-src")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(start, 0o755); err != nil {
		t.Fatal(err)
	}
	for _, answer := range []bool{true, false} {
		_, err := preflight.SaveProjectTrust(start, answer, shown)
		if !errors.Is(err, preflight.ErrProjectChanged) || len(savedTrust(t, home)) != 0 {
			t.Fatalf("answer %t must be discarded after replacement, got %v", answer, err)
		}
	}
}

func TestTrustKeepsAskWhenTheQuestionNoLongerApplies(t *testing.T) {
	home, project := guided(t, "")
	m := launched(t, fresh(false), catalog.FlagshipID)
	if err := os.Remove(filepath.Join(project, "AGENTS.md")); err != nil {
		t.Fatal(err)
	}
	m = tapKey(m, "y")
	wantMode(t, m, onAsk)
	if asksTrust(m) || len(savedTrust(t, home)) != 0 || !says(m, "did not save") {
		t.Fatal("a vanished source should leave no pending or saved answer")
	}
}

func TestAnExplicitRootMustAgreeWithTheLaunchProject(t *testing.T) {
	for _, selected := range []string{"other", "missing", "not a folder"} {
		t.Run(selected, func(t *testing.T) {
			home, start := startHome(t, "")
			other := filepath.Join(home, "other")
			if err := os.Mkdir(other, 0o755); err != nil {
				t.Fatal(err)
			}
			trustAnswer(t, home, other, "trusted")
			writeFile(t, filepath.Join(home, "not a folder"), "x")
			t.Setenv("GAIA_PROJECT_ROOT", filepath.Join("..", selected))

			m := launched(t, fresh(false), catalog.FlagshipID)
			wantMode(t, m, onAsk)
			if asksTrust(m) || !says(m, "GAIA_PROJECT_ROOT") {
				t.Fatal("explain why project trust cannot cover this launch")
			}
			m = typeTrust(t, m)
			wantMode(t, m, onAsk)
			if saved := savedTrust(t, home); len(saved) != 1 || says(m, "[✓] Trusted") {
				t.Fatalf("/trust must not save an answer for %s: %v", start, saved)
			}
		})
	}
}

func TestTrustAcceptsEquivalentExplicitRoots(t *testing.T) {
	home, project := guided(t, "")
	writeFile(t, filepath.Join(project, "go.mod"), "")
	start := filepath.Join(project, "src")
	if err := os.Mkdir(start, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(start)
	t.Setenv("GAIA_PROJECT_ROOT", "..")
	m := launched(t, fresh(false), catalog.FlagshipID)
	if !asksTrust(m) {
		t.Fatal("no question for the enclosing project")
	}
	t.Setenv("GAIA_PROJECT_ROOT", "~/notes")
	writeFile(t, filepath.Join(start, "notes.txt"), "unrelated")
	m = tapKey(m, "y")
	wantMode(t, m, onAcceptEdits)
	if len(savedTrust(t, home)) != 1 {
		t.Fatal("an equivalent path must keep the original answer")
	}
	t.Setenv("GAIA_PROJECT_ROOT", project)
	wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAcceptEdits)
}

func TestAnInvalidRootWhileAnsweringCannotSaveTrust(t *testing.T) {
	for _, key := range []string{"y", "n"} {
		t.Run(key, func(t *testing.T) {
			home, _ := guided(t, "")
			m := launched(t, fresh(false), catalog.FlagshipID)
			t.Setenv("GAIA_PROJECT_ROOT", filepath.Join(home, "gone"))
			m = tapKey(m, key)
			wantMode(t, m, onAsk)
			if asksTrust(m) || len(savedTrust(t, home)) != 0 || !says(m, "GAIA_PROJECT_ROOT") {
				t.Fatal("a missing project must not receive an answer")
			}
		})
	}
}

func TestAPendingQuestionCannotOverwriteAnotherSessionsAnswer(t *testing.T) {
	home, project := guided(t, "")
	m := launched(t, fresh(false), catalog.FlagshipID)
	trustAnswer(t, home, project, "declined")
	m = tapKey(m, "y")
	wantMode(t, m, onAsk)
	if asksTrust(m) || !says(m, "did not save") {
		t.Fatal("another session already answered")
	}
	wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAsk)
}

// A message typed before the question was read must not answer it.
func TestOtherKeysDoNotAnswerTheTrustQuestion(t *testing.T) {
	home, _ := guided(t, "")
	m := launched(t, fresh(false), catalog.FlagshipID)
	for _, key := range []string{"h", "i", "enter", "a", "1", "/"} {
		m = tapKey(m, key)
	}
	updated, _ := m.chat.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y"), Paste: true})
	c := updated.(chat.ChatModel)
	m.chat = &c
	m = pressShiftTab(m)
	wantMode(t, m, onAsk)
	if !asksTrust(m) || len(savedTrust(t, home)) != 0 {
		t.Error("something other than y, n or Esc answered")
	}
}

func TestNoTrustQuestionWhereTheModeIsAlreadyChosen(t *testing.T) {
	for name, config := range map[string]string{"ask_mode": `{"ask_mode": true}`, "full access": ""} {
		guided(t, config)
		if asksTrust(launched(t, fresh(name == "full access"), catalog.FlagshipID)) {
			t.Errorf("%s: asks anyway", name)
		}
	}
}

// A yes also lets GAIA start servers the project names, so both texts say so.
func TestTheTrustQuestionNamesTheProjectsToolServers(t *testing.T) {
	const line = "GAIA clients that read project settings can start its tool servers."
	for _, tc := range []struct {
		name, title string
		files       []string
		servers     bool
	}{
		{"instructions", "instructions for agents", []string{"AGENTS.md"}, false},
		{"servers", "tool servers", []string{"mcp_servers.json"}, true},
		{"both", "instructions for agents", []string{"AGENTS.md", "mcp_servers.json"}, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, project := startHome(t, "")
			for _, file := range tc.files {
				writeFile(t, filepath.Join(project, file), "{}")
			}
			m := launched(t, fresh(false), catalog.FlagshipID)
			wantMode(t, m, onAsk)
			asked := strings.Join(strings.Fields(screenAt(m, 110)), " ")
			if !strings.Contains(asked, "Trust this project? It has its own "+tc.title+".") {
				t.Errorf("wrong question:\n%s", asked)
			}
			const guidance = "GAIA can use this project's skills. Your model and settings determine which instructions load. Local models skip instructions by default."
			if strings.Contains(asked, guidance) != (tc.title == "instructions for agents") {
				t.Errorf("the question misstates when project instructions load:\n%s", asked)
			}
			if strings.Contains(asked, line) != tc.servers {
				t.Errorf("the question names tool servers: %v", !tc.servers)
			}
			m = tapKey(m, "y")
			wantMode(t, m, onAcceptEdits)
			if !says(m, guidance) {
				t.Error("the trust note omits the local model default")
			}
			if says(m, line) != tc.servers {
				t.Errorf("the trust note names tool servers: %v", !tc.servers)
			}
		})
	}
}

func TestTheTrustQuestionFitsNarrowWindows(t *testing.T) {
	_, project := guided(t, "")
	writeFile(t, filepath.Join(project, "mcp_servers.json"), "{}")
	m := launched(t, fresh(false), catalog.FlagshipID)
	for _, width := range []int{40, 80, 110} {
		screen := screenAt(m, width)
		for _, want := range []string{"Trust this project?", "y yes", "n no", "esc not now", "waiting for your"} {
			if !strings.Contains(screen, want) {
				t.Errorf("%d columns: no %q in\n%s", width, want, screen)
			}
		}
		for _, line := range strings.Split(screen, "\n") {
			if ansi.StringWidth(line) > width {
				t.Errorf("%d columns: %q is too wide", width, line)
			}
		}
	}
}

// A start-up note must not take the welcome screen, and its suggestions, away.
func TestStartupNotesKeepTheWelcome(t *testing.T) {
	home, project := startHome(t, "")
	trustAnswer(t, home, project, "declined")
	for _, width := range []int{80, 110} {
		m := fresh(false)
		m.launchNotice = "Something about this launch."
		m = launched(t, m, catalog.FlagshipID)
		updated, _ := m.chat.Update(tea.WindowSizeMsg{Width: width, Height: 32})
		c := updated.(chat.ChatModel)
		screen := ansi.Strip(c.View())
		for _, want := range []string{"Welcome to GAIA", "type /trust", "Something about this launch."} {
			if !strings.Contains(screen, want) {
				t.Errorf("at %d columns the first screen lost %q:\n%s", width, want, screen)
			}
		}
		c.AppendStatus("Something the person asked for.")
		if strings.Contains(ansi.Strip(c.View()), "Welcome to GAIA") {
			t.Error("the welcome stayed after the session was used")
		}
	}
}

func typeTrust(t *testing.T, m FlagshipModel) FlagshipModel {
	t.Helper()
	var next tea.Model = *m.chat
	for _, r := range "/trust" {
		next, _ = next.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}})
	}
	next, _ = next.Update(tea.KeyMsg{Type: tea.KeyEnter})
	c := next.(chat.ChatModel)
	m.chat = &c
	return m
}

func savedTrust(t *testing.T, home string) map[string]map[string]string {
	t.Helper()
	saved := map[string]map[string]string{}
	raw, err := os.ReadFile(filepath.Join(home, "project_trust.json"))
	if err == nil {
		err = json.Unmarshal(raw, &saved)
	}
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	return saved
}

func TestTrustPutsTheSessionInAcceptEditsAtOnce(t *testing.T) {
	home, project := startHome(t, "")
	writeFile(t, filepath.Join(project, "package.json"), "{}")
	trustAnswer(t, home, project, "declined")
	inside := filepath.Join(project, "src")
	if err := os.Mkdir(inside, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(inside)
	m := launched(t, fresh(false), catalog.FlagshipID)
	wantMode(t, m, onAsk)
	wantMode(t, typeTrust(t, m), onAcceptEdits)
	saved := savedTrust(t, home)
	if len(saved) != 1 {
		t.Errorf("the old answer must be replaced: %v", saved)
	}
	for folder, answer := range saved {
		if answer["decision"] != "trusted" || !strings.EqualFold(filepath.Base(folder), "notes") {
			t.Errorf("saved %q as %v, want the project trusted", folder, answer)
		}
	}
	wantMode(t, launched(t, fresh(false), catalog.FlagshipID), onAcceptEdits)
}

func TestTrustDescribesTheModeThatRemainsActive(t *testing.T) {
	for _, tc := range []struct {
		name string
		bar  string
		note string
	}{
		{"ask", onAsk, "It still asks before saving files"},
		{"accept edits", onAcceptEdits, "It saves files here without asking. Commands still ask."},
		{"workspace", onWorkspace, "This session stays in workspace mode."},
		{"full access", onFullAccess, "This session stays in full access mode."},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home, folder := startHome(t, "")
			writeFile(t, filepath.Join(folder, "package.json"), "{}")
			switch tc.name {
			case "ask":
				writeFile(t, filepath.Join(home, "config.json"), `{"ask_mode": true}`)
			case "workspace":
				raw, err := json.Marshal(map[string]any{"workspace_folders": []string{folder}})
				if err != nil {
					t.Fatal(err)
				}
				writeFile(t, filepath.Join(home, "config.json"), string(raw))
			}
			m := typeTrust(t, launched(t, fresh(tc.name == "full access"), catalog.FlagshipID))
			wantMode(t, m, tc.bar)
			for _, msg := range m.chat.Messages() {
				if strings.Contains(msg.Content, "[✓] Trusted ") {
					if !strings.Contains(msg.Content, tc.note) ||
						(tc.bar != onAcceptEdits && strings.Contains(strings.ToLower(msg.Content), "commands still ask")) {
						t.Errorf("trust note %q does not describe %s", msg.Content, tc.name)
					}
					return
				}
			}
			t.Fatal("missing project trust confirmation")
		})
	}
}

func TestTrustKeepsAskWhenAskModeIsOn(t *testing.T) {
	home, project := startHome(t, `{"ask_mode": true}`)
	writeFile(t, filepath.Join(project, "package.json"), "{}")
	wantMode(t, typeTrust(t, launched(t, fresh(false), catalog.FlagshipID)), onAsk)
	if len(savedTrust(t, home)) != 1 {
		t.Error("the answer was not saved")
	}
}

func TestTrustIsRefused(t *testing.T) {
	for name, set := range map[string]func(home string){
		"in the home folder":      func(home string) { t.Chdir(home) },
		"in an agent's own shell": func(string) { t.Setenv("GAIA_AGENT_CHILD", "1") },
	} {
		home, project := startHome(t, "")
		writeFile(t, filepath.Join(project, "AGENTS.md"), "x")
		set(home)
		m := launched(t, fresh(false), catalog.FlagshipID)
		if asksTrust(m) {
			m = tapKey(m, "y")
		}
		m = typeTrust(t, m)
		wantMode(t, m, onAsk)
		if saved := savedTrust(t, home); len(saved) != 0 {
			t.Errorf("%s: saved %v", name, saved)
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

// Full access confirmed in one chat and turned off again is still explained the
// first time Shift+Tab reaches it in another.
func TestConfirmingFullAccessStaysWithItsSession(t *testing.T) {
	startHome(t, "")
	m := pressShiftTab(launched(t, fresh(true), catalog.FlagshipID)) // off
	wantMode(t, m, onAsk)
	m.fullAccess = false

	same := launched(t, m, catalog.FlagshipID)
	wantMode(t, pressShiftTab(pressShiftTab(same)), onFullAccess)

	m.resumeID = "other-session"
	other := launched(t, m, catalog.FlagshipID)
	wantMode(t, other, onAsk)
	other = pressShiftTab(pressShiftTab(other))
	wantMode(t, other, onAsk)
	if msgs := other.chat.Messages(); len(msgs) == 0 || !strings.Contains(msgs[len(msgs)-1].Content, "/full-access confirm") {
		t.Error("full access was not explained in the other chat")
	}
}
