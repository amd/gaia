// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
)

const featuresNoticeTail = " Type /features full to use everything, or /features to see the parts."

// The notice lists the parts that are off on the agent in use, never the model server.
func TestFeaturesNoticeListsThePartsThatAreOff(t *testing.T) {
	ram := 16.0
	host := catalog.HarnessHost{RAMGB: &ram}
	for _, c := range []struct {
		mode      string
		overrides map[string]any
		harness   string
		want      string
	}{
		{"light", nil, catalog.PythonAgentChoice,
			"GAIA is running in Light on this PC to save memory: memory, document search, image reading, skills, picture creation, audio and email are off."},
		{"light", nil, catalog.NativeAgentBinary,
			"GAIA is running in Light on this PC to save memory: memory, document search, image reading, skills, picture creation, audio, email and helper agents are off."},
		{"balanced", nil, catalog.PythonAgentChoice,
			"GAIA is running in Balanced on this PC to save memory: picture creation, audio and email are off."},
		{"balanced", nil, catalog.NativeAgentBinary,
			"GAIA is running in Balanced on this PC to save memory: picture creation, audio, email and helper agents are off."},
		{"balanced", map[string]any{"web": false, "helpers": true, "pictures": true, "media": true, "email": true}, catalog.NativeAgentBinary,
			"GAIA is running in Balanced on this PC to save memory: web lookups are off."},
		{"balanced", map[string]any{"media": true, "helpers": true, "pictures": true, "email": true}, catalog.PythonAgentChoice,
			"GAIA is running in Balanced on this PC to save memory."},
	} {
		setup, err := catalog.ResolveHarness(c.mode, c.overrides, host)
		if err != nil {
			t.Fatal(err)
		}
		if got := FeaturesNotice(setup, c.harness); got != c.want+featuresNoticeTail {
			t.Errorf("%s %v on %s:\n got %q\nwant %q", c.mode, c.overrides, c.harness, got, c.want+featuresNoticeTail)
		}
	}
}

// Every part the notice can name has words for it.
func TestEveryNoticePartHasAShortName(t *testing.T) {
	for _, p := range catalog.HarnessParts() {
		if short := featureParts[p.ID].short; (short == "") != (p.ID == catalog.FullModelServerPart) {
			t.Errorf("part %s: short name %q", p.ID, short)
		}
	}
}

// The session's own agent decides which parts the notice names.
func TestWithFeaturesNoticeUsesTheSessionsAgent(t *testing.T) {
	setup, err := catalog.ResolveHarness("light", nil, catalog.HarnessHost{})
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		m          ChatModel
		has, lacks string
	}{
		{nativeChat(t), "audio, email and helper agents", "model server"},
		{hostedGaiaModel(t), "audio and email", "helper agents"},
	} {
		before := len(c.m.messages)
		got := c.m.WithFeaturesNotice(setup).messages
		if len(got) != before+1 {
			t.Fatalf("the notice added %d lines", len(got)-before)
		}
		last := got[len(got)-1]
		if last.Role != RoleStatus || !strings.Contains(last.Content, c.has) || strings.Contains(last.Content, c.lacks) {
			t.Errorf("notice = %v %q, want %q and no %q", last.Role, last.Content, c.has, c.lacks)
		}
	}
}
