// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

func lightPing(model string, light bool) event.CanonicalStatusEvent {
	return event.CanonicalStatusEvent{Type: "status", ModelID: model, ModelDisplay: model, ModelBackend: "lemonade", LightMode: light}
}

func TestLightModeTagFollowsEveryModelPing(t *testing.T) {
	m, _ := modeChat(t, "Gemma-4-E4B-it-GGUF", false, savedModes())
	m = feed(t, m, lightPing(modeLocalModel, true))
	if h := ansi.Strip(m.renderModelChip()); h != " │ Local · "+modeLocalModel+" light mode" {
		t.Errorf("light-mode header = %q", h)
	}
	if h := ansi.Strip(m.renderHeader()); !strings.Contains(h, modeLocalModel+" light mode") {
		t.Errorf("full header lacks the tag: %q", h)
	}

	m = feed(t, m, lightPing("Gemma-4-E4B-it-GGUF", false))
	if h := ansi.Strip(m.renderModelChip()); strings.Contains(h, "light mode") {
		t.Errorf("tag outlived a switch off the tiny model: %q", h)
	}
}

func TestModeExplainsLightModeOnlyWhileItIsOn(t *testing.T) {
	m, _ := modeChat(t, modeLocalModel, false, savedModes())
	m = feed(t, m, lightPing(modeLocalModel, true))
	updated, _ := m.submit("/mode")
	m = updated.(ChatModel)
	if got := lastMessage(m).Content; !strings.Contains(got, lightModeNote) {
		t.Errorf("/mode lacks the light-mode line:\n%s", got)
	}

	m = feed(t, m, lightPing("Gemma-4-E4B-it-GGUF", false))
	updated, _ = m.submit("/mode")
	m = updated.(ChatModel)
	if got := lastMessage(m).Content; strings.Contains(got, "Light mode") {
		t.Errorf("/mode still explains light mode after leaving it:\n%s", got)
	}
}
