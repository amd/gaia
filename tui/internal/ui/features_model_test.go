// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ui

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// A --model runs as the saved features run it: with image reading off, a model
// that has a text-only build starts on it once Lemonade has it registered.
func TestAnExplicitModelFollowsTheSavedFeatures(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_mode":"light"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	var registered []string
	t.Cleanup(preflight.StubTextTwinForTest(func(_ context.Context, _, model string) error {
		registered = append(registered, model)
		return nil
	}))
	for _, c := range []struct {
		model     string
		useClaude bool
		want      string
	}{
		{"Qwen3.5-2B-GGUF", false, "user.Qwen3.5-2B-Text-GGUF"},
		{"Gemma-4-E4B-it-GGUF", false, "Gemma-4-E4B-it-GGUF"},
		{"fireworks.glm", false, "fireworks.glm"},
		{"Qwen3.5-2B-GGUF", true, "Qwen3.5-2B-GGUF"},
		{"", false, ""},
	} {
		if got := explicitModel(c.model, c.useClaude); got != c.want {
			t.Errorf("explicitModel(%q, claude=%v) = %q, want %q", c.model, c.useClaude, got, c.want)
		}
	}
	if len(registered) != 1 || registered[0] != "user.Qwen3.5-2B-Text-GGUF" {
		t.Errorf("registered %v, want only the one twin that is used", registered)
	}

	// Lemonade down: the model named stays, rather than a twin nothing registered.
	t.Cleanup(preflight.StubTextTwinForTest(func(context.Context, string, string) error {
		return lemonade.ErrUnreachable
	}))
	if got := explicitModel("Qwen3.5-2B-GGUF", false); got != "Qwen3.5-2B-GGUF" {
		t.Errorf("with Lemonade down --model became %q", got)
	}
}
