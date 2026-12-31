// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package components

import (
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

const skillCommand = "python acme.py comment T-1 hello"

var commentCard = event.SkillCard{Name: "acme-tracker", Kind: "change", Label: "Add a comment", Sentence: "Adds a comment to T-1",
	Action: "comment", CommandDigest: "d1", AlwaysLabel: "Add a comment"}

func skillPrompt(card event.SkillCard, words event.InWords) ConfirmationModel {
	m := NewConfirmationModel("run-1", "bash_execute", skillCommand, "").
		WithWords(&words).WithSkill(&card).
		WithLiveChannel("cid-1", "this exact command").
		WithChangesScope("all changes from acme-tracker").WithEveryChat(true)
	m.SetWidth(80)
	return m
}

// skillView is the card's text on one line, after checking it fits 80 columns.
func skillView(t *testing.T, m ConfirmationModel) string {
	t.Helper()
	view := ansi.Strip(m.View())
	for _, row := range strings.Split(view, "\n") {
		if w := ansi.StringWidth(row); w > 80 {
			t.Errorf("a row is %d wide: %q", w, row)
		}
	}
	return strings.Join(strings.Fields(strings.ReplaceAll(view, "│", " ")), " ")
}

func pressOn(m ConfirmationModel, key string) (ConfirmationModel, tea.Msg) {
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(key)}
	switch key {
	case "enter":
		msg = tea.KeyMsg{Type: tea.KeyEnter}
	case "tab":
		msg = tea.KeyMsg{Type: tea.KeyTab}
	}
	m, cmd := m.Update(msg)
	if cmd == nil {
		return m, nil
	}
	return m, cmd()
}

func TestWordsLeadAndTheCommandUnfolds(t *testing.T) {
	m := skillPrompt(commentCard, event.InWords{Text: "Adds a comment to T-1", By: "review"}).WithChangesScope("")
	view := skillView(t, m)
	for _, want := range []string{"Adds a comment to T-1", "From the checked commands of acme-tracker.", "c shows the command",
		"y once", "a always", "e always, in every chat", "n/esc deny"} {
		if !strings.Contains(view, want) {
			t.Errorf("the card lacks %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, skillCommand) || !m.CommandFolded() {
		t.Errorf("the command isn't folded:\n%s", view)
	}
	m, _ = pressOn(m, "c")
	view = skillView(t, m)
	if words, command := strings.Index(view, "Adds a comment"), strings.Index(view, skillCommand); command < 0 || words > command {
		t.Errorf("the words must come before the command:\n%s", view)
	}
	if m, _ = pressOn(m, "c"); !m.CommandFolded() {
		t.Error("c does not hide the command again")
	}
}

// c can't both unfold the command and answer for every change.
func TestTheCommandStaysOpenWhereCAnswersForEveryChange(t *testing.T) {
	m := skillPrompt(commentCard, event.InWords{Text: "Adds a comment to T-1", By: "review"})
	view := skillView(t, m)
	for _, want := range []string{skillCommand, "e always, in every chat", "c always: all changes from acme-tracker (this session)"} {
		if !strings.Contains(view, want) {
			t.Errorf("the card lacks %q:\n%s", want, view)
		}
	}
	if m.OffersC() || strings.Contains(view, "shows the command") || strings.Contains(view, "hides the command") {
		t.Errorf("c is offered for the command too:\n%s", view)
	}
}

// Nothing lasting is on offer where the agent offered no "always", or for a call declined before.
func TestNoEveryChatWithoutAnAlways(t *testing.T) {
	words := event.InWords{Text: "Adds a comment", By: "review"}
	for name, m := range map[string]ConfirmationModel{
		"no scope": skillPrompt(commentCard, words).WithLiveChannel("cid-1", ""),
		"rerun":    skillPrompt(commentCard, words).WithRerunQuestion("Allow this once?"),
	} {
		for _, key := range []string{"a", "c", "e"} {
			if m.OffersGrant(key) {
				t.Errorf("%s: %s is offered", name, key)
			}
		}
	}
}

// What the person must read is never folded.
func TestTheCommandStaysOpenWhereItMatters(t *testing.T) {
	gone := commentCard
	gone.Kind = "irreversible"
	for name, m := range map[string]ConfirmationModel{
		"asked for":    skillPrompt(commentCard, event.InWords{Text: "Adds a comment", By: "model", ShowCommand: true}),
		"irreversible": skillPrompt(gone, event.InWords{Text: "Deletes T-1", By: "review"}),
	} {
		if view := skillView(t, m); !strings.Contains(view, skillCommand) || m.OffersC() {
			t.Errorf("%s: the command is folded:\n%s", name, view)
		}
	}
	if view := skillView(t, skillPrompt(gone, event.InWords{Text: "Deletes T-1", By: "review"})); !strings.Contains(view, "can't be undone") {
		t.Errorf("no warning on a command that can't be undone:\n%s", view)
	}
	view := skillView(t, skillPrompt(commentCard, event.InWords{Text: "Adds a comment", By: "model"}))
	if !strings.Contains(view, "GAIA's reading of this command") || strings.Contains(view, "From the checked commands") {
		t.Errorf("a model's words pass for the review's:\n%s", view)
	}
}

// A character that doesn't show arrives as its code, and the command must say so.
func TestACommandWithHiddenCharactersStaysOpen(t *testing.T) {
	const command = "acme comment T-1[U+202E]"
	m := NewConfirmationModel("run-1", "bash_execute", command, "").
		WithWords(&event.InWords{Text: "Adds a comment", By: "review"}).WithSkill(&commentCard).
		WithLiveChannel("cid-1", "")
	m.SetWidth(80)
	if view := skillView(t, m); m.CommandFolded() || !strings.Contains(view, "[U+202E]") {
		t.Errorf("the hidden character is folded away:\n%s", view)
	}
}

func TestWiderAnswersTakeEnter(t *testing.T) {
	words := event.InWords{Text: "Adds a comment", By: "review"}
	for key, want := range map[string]func(ConfirmationDecidedMsg) bool{
		"e": func(d ConfirmationDecidedMsg) bool { return d.EveryChat && !d.Always && !d.AlwaysChanges },
		"c": func(d ConfirmationDecidedMsg) bool {
			return d.Always && d.AlwaysChanges && !d.EveryChat && d.AlwaysScope == "all changes from acme-tracker"
		},
	} {
		m, said := pressOn(skillPrompt(commentCard, words), key)
		if said != nil {
			t.Fatalf("%s answered without Enter", key)
		}
		_, said = pressOn(m, "enter")
		if d, ok := said.(ConfirmationDecidedMsg); !ok || !d.Approved || !want(d) || d.Skill.CommandDigest != "d1" {
			t.Errorf("%s then Enter: %+v", key, said)
		}
	}
	m := skillPrompt(commentCard, words)
	var reached []ConfirmState
	for range 5 {
		m, _ = pressOn(m, "tab")
		reached = append(reached, m.chosen)
	}
	for _, want := range []ConfirmState{ConfirmationApproved, ConfirmationAlways, ConfirmationEveryChat, ConfirmationAlwaysChanges, ConfirmationDenied} {
		found := false
		for _, got := range reached {
			found = found || got == want
		}
		if !found {
			t.Errorf("Tab never reaches answer %v (%v)", want, reached)
		}
	}
}

func TestEveryChatNeedsWhatTheDaemonKeepsItBy(t *testing.T) {
	card := commentCard
	card.CommandDigest = ""
	m := skillPrompt(card, event.InWords{Text: "Adds a comment", By: "review"})
	if m.OffersEveryChat() || strings.Contains(skillView(t, m), "every chat") {
		t.Error("offers to keep an answer the daemon can't keep")
	}
	if m, _ = pressOn(m, "e"); m.Chosen() {
		t.Error("e picked an answer that isn't offered")
	}
}

func TestSignInCard(t *testing.T) {
	card := event.SkillCard{Name: "acme-tracker", SignIn: true}
	m := NewConfirmationModel("run-1", SkillSignInAction, "x", "").WithSkill(&card).WithLiveChannel("cid-1", "")
	m.SetWidth(80)
	view := skillView(t, m)
	for _, want := range []string{"Sign in to acme-tracker again?", "is signed out", "y sign in again", "c I've signed in, carry on", "n/esc skip this step"} {
		if !strings.Contains(view, want) {
			t.Errorf("the card lacks %q:\n%s", want, view)
		}
	}
	after, said := pressOn(m, "y")
	if s, ok := said.(ConfirmationSignInMsg); !ok || s.Skill != "acme-tracker" || !after.Pending() {
		t.Errorf("y must start the sign-in and keep waiting: %+v", said)
	}
	if _, said = pressOn(m, "c"); !said.(ConfirmationDecidedMsg).Approved {
		t.Error("c must let the step go on")
	}
	if _, said = pressOn(m, "n"); said.(ConfirmationDecidedMsg).Approved {
		t.Error("n must skip the step")
	}
}
