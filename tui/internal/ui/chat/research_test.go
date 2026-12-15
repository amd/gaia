// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/event"
)

func flagshipModel(t *testing.T) ChatModel {
	t.Helper()
	m := NewChatModel(&nullClient{}, modelSwitchAgentID, "GAIA")
	m.width, m.height = 100, 30
	return m
}

func lastUserLine(m ChatModel) string {
	for i := len(m.messages) - 1; i >= 0; i-- {
		if m.messages[i].Role == RoleUser {
			return m.messages[i].Content
		}
	}
	return ""
}

func TestResearchCommandIsRecognisedOnlyAtTheStart(t *testing.T) {
	for line, want := range map[string]bool{
		"/research":             true,
		"/research RISC-V":      true,
		"  /RESEARCH jwst":      true,
		"/research\tthe EU act": true,
		"/research-report jwst": true,
		"/research-report":      true,
		"/researcher notes":     false,
		"/research-reports x":   false,
		"please /research this": false,
		"research RISC-V":       false,
	} {
		if got := isResearchCommand(line); got != want {
			t.Errorf("isResearchCommand(%q) = %v, want %v", line, got, want)
		}
	}
	if got := researchTopic("  /research   the EU AI Act "); got != "the EU AI Act" {
		t.Fatalf("topic = %q", got)
	}
	if got := researchTopic("/research-report jwst"); got != "jwst" {
		t.Fatalf("topic = %q", got)
	}
}

func TestResearchWithATopicSendsOneResearchTurn(t *testing.T) {
	m := flagshipModel(t)
	next, _ := m.submit("/research the history of RISC-V")
	m = next.(ChatModel)
	if got := lastUserLine(m); got != "/research the history of RISC-V" {
		t.Fatalf("sent %q", got)
	}
	if !m.streaming || m.researchMode {
		t.Fatal("a topic must start a turn and leave research mode as it was")
	}
}

func TestBareResearchTogglesResearchModeForEveryMessage(t *testing.T) {
	m := flagshipModel(t)
	next, _ := m.submit("/research")
	m = next.(ChatModel)
	if !m.researchMode || m.streaming {
		t.Fatal("bare /research must switch research mode on without a turn")
	}
	if !strings.Contains(m.messages[len(m.messages)-1].Content, "Research mode on") {
		t.Fatalf("no confirmation: %+v", m.messages)
	}
	if !strings.Contains(m.renderHeader(), "research") {
		t.Fatal("header does not show research mode")
	}

	next, _ = m.submit("the EU AI Act timeline")
	m = next.(ChatModel)
	if got := lastUserLine(m); got != "/research the EU AI Act timeline" {
		t.Fatalf("sent %q", got)
	}

	m.streaming = false
	next, _ = m.submit("/research")
	m = next.(ChatModel)
	if m.researchMode || strings.Contains(m.renderHeader(), "research") {
		t.Fatal("second /research did not switch it off")
	}
	next, _ = m.submit("plain question")
	m = next.(ChatModel)
	if got := lastUserLine(m); got != "plain question" {
		t.Fatalf("sent %q after research mode was switched off", got)
	}
}

func TestResearchModeLeavesOtherCommandsAlone(t *testing.T) {
	m := flagshipModel(t)
	m.researchMode = true
	if got := m.withResearch("/research already"); got != "/research already" {
		t.Fatalf("doubled the command: %q", got)
	}
	if got := m.withResearch("/research-report jwst"); got != "/research-report jwst" {
		t.Fatalf("prefixed the skill's own command: %q", got)
	}
	if got := m.withResearch("   "); got != "   " {
		t.Fatalf("prefixed an empty line: %q", got)
	}
}

func TestResearchModeLeavesSkillCommandsAlone(t *testing.T) {
	m := flagshipModel(t)
	m.researchMode = true
	m.skillCommands = []event.SkillCommand{{Name: "docx", Description: "Word documents."}}
	if got := m.withResearch("/docx draft a memo"); got != "/docx draft a memo" {
		t.Fatalf("researched a skill command: %q", got)
	}
	if got := m.withResearch("/docx"); got != "/docx" {
		t.Fatalf("researched a bare skill command: %q", got)
	}
	if got := m.withResearch("/docx\nthe memo"); got != "/docx\nthe memo" {
		t.Fatalf("researched a skill command with its request on the next line: %q", got)
	}
	// Named later in the line, the skill runs on the whole line, as the agent reads it.
	for _, line := range []string{"see /docx memo", "turn this into a memo with /docx.", "use /docs then /DOCX", "اكتب مذكرة بـ /docx؟"} {
		want := strings.Replace(line, "/DOCX", "/docx", 1)
		if got := m.withResearch(line); got != want {
			t.Fatalf("researched a line naming a skill later on: %q was sent as %q", line, got)
		}
	}
	for _, line := range []string{"/docs draft a memo", "/docx.txt notes", "/tmp/notes.txt", "plain question", "/docx-pro memo", "/docx/notes", "see https://x.test/docx", "and/docx"} {
		if got := m.withResearch(line); got != "/research "+line {
			t.Fatalf("%q was sent as %q, want the research prefix", line, got)
		}
	}
}

// A Claude Code plugin's skill is /<plugin>:<skill>; research mode leaves it
// alone and lowercases it like any other skill command.
func TestResearchModeLeavesPluginSkillCommandsAlone(t *testing.T) {
	m := flagshipModel(t)
	m.researchMode = true
	m.skillCommands = []event.SkillCommand{{Name: "garden-kit:plant-care", Description: "Plants."}}
	for line, want := range map[string]string{
		"/garden-kit:plant-care my fern": "/garden-kit:plant-care my fern",
		"/Garden-Kit:Plant-Care":         "/garden-kit:plant-care",
	} {
		if got := m.withResearch(line); got != want {
			t.Errorf("%q was sent as %q, want %q", line, got, want)
		}
	}
	if got := m.withResearch("/garden-kit:seed-swap tips"); got != "/research /garden-kit:seed-swap tips" {
		t.Errorf("an unknown plugin skill was sent as %q, want the research prefix", got)
	}
}

// The agent reads skill names in lowercase only, so /Docx is sent as /docx,
// with research mode on or off.
func TestSkillCommandInAnyCaseRunsTheSkill(t *testing.T) {
	m := flagshipModel(t)
	m.skillCommands = []event.SkillCommand{{Name: "docx", Description: "Word documents."}}
	for _, research := range []bool{false, true} {
		m.researchMode = research
		for line, want := range map[string]string{
			"/Docx draft a memo":   "/docx draft a memo",
			"/DOCX":                "/docx",
			"/DocX\nThe Memo":      "/docx\nThe Memo",
			"  /Docx keep MY case": "  /docx keep MY case",
		} {
			if got := m.withResearch(line); got != want {
				t.Errorf("research=%v: %q was sent as %q, want %q", research, line, got, want)
			}
		}
	}
	m.researchMode = false
	for _, line := range []string{"/Docs memo", "/Tmp/notes.txt", "Plain question"} {
		if got := m.withResearch(line); got != line {
			t.Errorf("%q was rewritten to %q", line, got)
		}
	}
}

// A skill name inside code is quoted text: research mode still wraps the line.
func TestResearchModeWrapsASkillNamedOnlyInCode(t *testing.T) {
	m := flagshipModel(t)
	m.researchMode = true
	m.skillCommands = []event.SkillCommand{{Name: "docx", Description: "Word documents."}}
	for _, line := range []string{
		"```\n/docx\n```",
		"```bash\ncd /docx\n```",
		"~~~\n/docx go\n~~~",
		"```\nunclosed /docx",
		"why does `gaia /docx` fail",
	} {
		if got := m.withResearch(line); got != "/research "+line {
			t.Errorf("%q was sent as %q, want the research prefix", line, got)
		}
	}
	line := "```\n/docx\n```\nredo it with /Docx"
	if got, want := m.withResearch(line), "```\n/docx\n```\nredo it with /docx"; got != want {
		t.Errorf("%q was sent as %q, want %q", line, got, want)
	}
}

func TestResearchIsRefusedOnAnotherAgent(t *testing.T) {
	m, _ := newTestModel(t) // the email agent
	next, _ := m.submit("/research anything")
	m = next.(ChatModel)
	if m.streaming || m.researchMode {
		t.Fatal("another agent must not get a /research turn")
	}
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleError || !strings.Contains(last.Content, "flagship") {
		t.Fatalf("no refusal: %+v", last)
	}
}

func TestResearchIsInThePalette(t *testing.T) {
	for _, c := range paletteCommands {
		if c.Name == researchCommand {
			return
		}
	}
	t.Fatal("/research is missing from the command palette")
}

func TestResearchIsOfferedOnlyToTheFlagship(t *testing.T) {
	if !flagshipModel(t).availableCommandSet()[researchCommand] {
		t.Fatal("the flagship should offer /research")
	}
	other, _ := newTestModel(t)
	if other.availableCommandSet()[researchCommand] {
		t.Fatal("another agent should not offer /research")
	}
}

func TestClearTurnsResearchModeOff(t *testing.T) {
	m := flagshipModel(t)
	m.researchMode = true
	next, _ := m.submit("/clear")
	m = next.(ChatModel)
	if m.researchMode {
		t.Fatal("/clear left research mode on for the new conversation")
	}
}

// The cases the Python agent, gaiacpp and the Agent UI read too
// (tests/fixtures/skill_command_cases.json). The TUI only finds the name, so
// that is what is checked here: the line it sends names the skill in lowercase.
func TestSkillCommandsMatchTheSharedCases(t *testing.T) {
	// Python splits words at any Unicode space; Go's \S splits at ASCII ones only.
	unicodeSpaces := map[string]bool{
		"nbsp-after": true, "nbsp-before": true, "nbsp-leading": true, "ideographic-space-after": true,
	}
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "tests", "fixtures", "skill_command_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var table struct {
		Cases []struct {
			ID        string   `json:"id"`
			Text      string   `json:"text"`
			Installed []string `json:"installed"`
			Name      *string  `json:"name"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(raw, &table); err != nil {
		t.Fatal(err)
	}
	if len(table.Cases) < 30 {
		t.Fatalf("the shared table has %d cases", len(table.Cases))
	}
	differed := map[string]bool{}
	for _, c := range table.Cases {
		m := flagshipModel(t)
		m.skillCommands = []event.SkillCommand{}
		for _, name := range c.Installed {
			m.skillCommands = append(m.skillCommands, event.SkillCommand{Name: name})
		}
		line, ok := m.asSkillCommand(c.Text)
		agrees := ok == (c.Name != nil)
		if ok && c.Name != nil {
			agrees = strings.EqualFold(line, c.Text) && strings.Contains(line, "/"+*c.Name)
		}
		switch {
		case unicodeSpaces[c.ID]:
			if !agrees {
				differed[c.ID] = true
			}
		case !agrees:
			t.Errorf("%s: %q was read as %q, %v; Python reads the skill as %v", c.ID, c.Text, line, ok, c.Name)
		}
	}
	if len(differed) != len(unicodeSpaces) {
		t.Errorf("the TUI now reads a listed case as Python does: take it off the list (still differ: %v)", differed)
	}
}
