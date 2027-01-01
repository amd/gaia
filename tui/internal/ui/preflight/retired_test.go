// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestARetiredModelMovesOnceAndSaysSo(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "config.json")
	t.Setenv(configFileEnv, path)
	const old, next = "fireworks.deepseek-v4p1-flash", "fireworks.deepseek-v4p1-flash-1214"
	saved := `{"default_model":"` + old + `","last_model":"` + old + `","last_provider":"fireworks",` +
		`"run_profiles":{"cloud":{"chat":"` + old + `"},"local":{"chat":"Gemma"}},` +
		`"chat_sampling":{"` + old + `":{"temperature":0}},"context_sizes":{"` + old + `":65536},"keep":1}`
	if err := os.WriteFile(path, []byte(saved), 0o600); err != nil {
		t.Fatal(err)
	}

	notice, err := MoveRetiredModels()
	if err != nil {
		t.Fatal(err)
	}
	want := "Fireworks is retiring deepseek-v4p1-flash, so GAIA now uses its replacement, deepseek-v4p1-flash-1214."
	if notice != want {
		t.Errorf("notice = %q, want %q", notice, want)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var got, expected map[string]any
	if err := json.Unmarshal(raw, &got); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal([]byte(strings.ReplaceAll(saved, old, next)), &expected); err != nil {
		t.Fatal(err)
	}
	a, _ := json.Marshal(got)
	b, _ := json.Marshal(expected)
	if string(a) != string(b) {
		t.Errorf("config = %s, want %s", a, b)
	}

	if again, err := MoveRetiredModels(); err != nil || again != "" {
		t.Errorf("second launch said %q, %v; the user is told once", again, err)
	}
}

func TestNoRetiredModelLeavesTheConfigUntouched(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "config.json")
	t.Setenv(configFileEnv, path)
	if notice, err := MoveRetiredModels(); err != nil || notice != "" {
		t.Fatalf("no config: %q, %v", notice, err)
	}
	const saved = `{"last_model": "amd.DeepSeek-V4.1-Flash"}`
	if err := os.WriteFile(path, []byte(saved), 0o600); err != nil {
		t.Fatal(err)
	}
	if notice, err := MoveRetiredModels(); err != nil || notice != "" {
		t.Fatalf("nothing to move: %q, %v", notice, err)
	}
	if raw, _ := os.ReadFile(path); string(raw) != saved {
		t.Errorf("config was rewritten: %s", raw)
	}
}
