// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package components

import (
	"strings"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/textutil"
)

// SkillSignInAction is the prompt that waits while the person signs in again.
const SkillSignInAction = "skill_sign_in"

// ConfirmationSignInMsg asks for the skill's sign-in to be started. The prompt
// stays up until that sign-in is done.
type ConfirmationSignInMsg struct {
	Seq   uint64
	Skill string
}

var skillRisk = map[string]RiskTier{
	"read":         RiskRead,
	"change":       RiskWrite,
	"irreversible": RiskDestructive,
}

// WithSkill says which added skill the call is for. A command the skill's review
// knows is labelled by what the review found; any other keeps the agent's reading.
func (m ConfirmationModel) WithSkill(skill *event.SkillCard) ConfirmationModel {
	if skill == nil {
		return m
	}
	m.skill = *skill
	if m.skill.SignIn {
		name := textutil.SanitizeTerminal(m.skill.Name)
		m.summary, m.fullSummary = name+" is signed out. This step waits, and goes on once you have signed in.", ""
		m.tier = RiskAccess
		return m
	}
	if tier, ok := skillRisk[skill.Kind]; ok && skill.Sentence != "" {
		m.tier, m.riskFromAgent = tier, true
	}
	return m
}

// WithWords puts what the command does above the command.
func (m ConfirmationModel) WithWords(words *event.InWords) ConfirmationModel {
	if words != nil && strings.TrimSpace(words.Text) != "" {
		m.words = *words
	}
	return m
}

// WithEveryChat offers to keep this skill action's answer for every chat.
func (m ConfirmationModel) WithEveryChat(can bool) ConfirmationModel {
	m.everyChat = can && m.skill.Action != "" && m.skill.CommandDigest != "" && m.skill.AlwaysLabel != ""
	return m
}

// Skill is the added skill this prompt is about; its Name is empty for none.
func (m ConfirmationModel) Skill() event.SkillCard { return m.skill }

// OffersEveryChat reports whether e does anything on this prompt right now.
func (m ConfirmationModel) OffersEveryChat() bool { return m.OffersGrant("e") }

func (m ConfirmationModel) allowEveryChat() bool { return m.everyChat && m.allowAlways() }

// OffersC reports whether c shows the command or says the sign-in is done.
func (m ConfirmationModel) OffersC() bool { return m.skill.SignIn || m.hasFold() }

func (m ConfirmationModel) everyChatLabel() string {
	return textutil.SanitizeTerminal(m.skill.AlwaysLabel)
}

// hasFold reports a prompt whose command starts folded behind its words. Anything
// more than one plain command stays on screen: a note, a cut text, a deletion, a
// character that does not show. So does one whose c answers for every change.
func (m ConfirmationModel) hasFold() bool {
	return m.words.Text != "" && !m.words.ShowCommand && !m.allowChanges() && m.tier != RiskDestructive &&
		m.fullSummary == "" && m.rerunQuestion == "" &&
		!strings.Contains(m.summary, "[U+") && !strings.Contains(strings.TrimSpace(m.summary), "\n\n")
}

// CommandFolded reports whether the command is hidden behind its words right now.
func (m ConfirmationModel) CommandFolded() bool { return m.hasFold() && !m.commandOpen }

// wordsSaid is what the command does and whose words those are.
func (m ConfirmationModel) wordsSaid() string {
	if m.words.Text == "" {
		return ""
	}
	said := textutil.SanitizeTerminal(strings.TrimSpace(m.words.Text))
	whose := "From the checked commands of " + textutil.SanitizeTerminal(m.skill.Name) + "."
	if m.words.By != "review" {
		label := textutil.SanitizeTerminal(strings.TrimSpace(m.words.Label))
		if label == "" {
			label = "GAIA's reading of this command"
		}
		whose = strings.TrimSuffix(label, ".") + "."
	}
	if m.hasFold() && m.state == ConfirmationPending {
		if m.commandOpen {
			whose += " c hides the command."
		} else {
			whose += " c shows the command."
		}
	}
	return said + "\n" + whose
}

func (m ConfirmationModel) warningText() string {
	if m.skill.Kind == "irreversible" {
		return "This can't be undone."
	}
	return destructiveWarning(m.action, m.riskFromAgent)
}
