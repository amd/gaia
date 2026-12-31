// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package event

import "testing"

// The fields a skill's prompts and results carry, as gaiacpp writes them.
func TestSkillFieldsAreRead(t *testing.T) {
	ask, ok := ParseCanonicalEvent([]byte(`{"type":"needs_confirmation","run_id":"r","action":"bash_execute",
		"summary":"acme add","confirm_id":"c","always_scope":"k","always_exact":true,"changes_scope":"all changes from acme-tracker",
		"in_words":{"text":"Add a comment","by":"model","label":"The model's reading","show_command":true},
		"skill":{"name":"acme-tracker","kind":"change","sentence":"Add a comment","action":"comment","command_digest":"d1",
		"always_label":"Add a comment"}}`)).(CanonicalNeedsConfirmationEvent)
	if !ok || ask.InWords == nil || ask.Skill == nil {
		t.Fatalf("read %+v", ask)
	}
	if *ask.InWords != (InWords{Text: "Add a comment", By: "model", Label: "The model's reading", ShowCommand: true}) ||
		!ask.AlwaysExact || ask.ChangesScope != "all changes from acme-tracker" ||
		ask.Skill.Name != "acme-tracker" || ask.Skill.Action != "comment" || ask.Skill.CommandDigest != "d1" || ask.Skill.SignIn {
		t.Errorf("read %+v, words %+v, skill %+v", ask, ask.InWords, ask.Skill)
	}

	done, ok := ParseCanonicalEvent([]byte(`{"type":"tool_result","tool":"bash_execute","ok":false,
		"skill":{"name":"acme-tracker","outcome":"not_done","why":"It is Read-only."}}`)).(CanonicalToolResultEvent)
	if !ok || done.Skill == nil || done.Skill.Outcome != "not_done" || done.Skill.Why != "It is Read-only." {
		t.Errorf("read %+v", done)
	}

	for line, want := range map[string]bool{
		`{"type":"status","state":"ready","capabilities":{"skill_access":{"chat_levels":true}}}`: true,
		`{"type":"status","state":"ready"}`: false,
	} {
		s, ok := ParseCanonicalEvent([]byte(line)).(CanonicalStatusEvent)
		if !ok || (s.Capabilities != nil && s.Capabilities.SkillAccess.ChatLevels) != want {
			t.Errorf("%s read as %+v", line, s)
		}
	}
}
