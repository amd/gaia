// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"os"
	"path/filepath"
	"testing"
)

func ids(entries []Entry) []string {
	out := []string{}
	for _, e := range entries {
		out = append(out, e.Model.ID)
	}
	return out
}

func engineEntries() []Entry {
	return []Entry{
		{Model: Model{ID: "Gemma-4-E4B-it-GGUF", Recipe: "llamacpp", Downloaded: true}},
		{Model: Model{ID: "gemma4-it-e4b-FLM", Recipe: "flm", Downloaded: true}},
		{Model: Model{ID: "Qwen3-8B-Loom", Recipe: "loom", Downloaded: true}},
		{Model: Model{ID: "Llama-3.2-3B-gufo", Recipe: "gufo", Downloaded: true}},
		{Model: Model{ID: "fireworks.kimi", Recipe: "cloud"}},
	}
}

func TestAnEngineOffTheTestedListIsUntested(t *testing.T) {
	want := map[string]bool{
		"Gemma-4-E4B-it-GGUF": false, "gemma4-it-e4b-FLM": false,
		"Qwen3-8B-Loom": true, "Llama-3.2-3B-gufo": true, "fireworks.kimi": false,
	}
	for _, e := range engineEntries() {
		if got := e.BackendUntested(); got != want[e.Model.ID] {
			t.Errorf("%s: BackendUntested = %v, want %v", e.Model.ID, got, want[e.Model.ID])
		}
	}
}

func TestOffHidesUntestedEnginesButKeepsTheChosenModel(t *testing.T) {
	got := ids(OnlyTestedEngines(engineEntries(), nil, false))
	want := []string{"Gemma-4-E4B-it-GGUF", "gemma4-it-e4b-FLM", "fireworks.kimi"}
	if len(got) != len(want) {
		t.Fatalf("off: got %v, want %v", got, want)
	}
	kept := ids(OnlyTestedEngines(engineEntries(), []string{"qwen3-8b-loom"}, false))
	if len(kept) != 4 || kept[2] != "Qwen3-8B-Loom" {
		t.Fatalf("off, Loom chosen: got %v, want it kept", kept)
	}
}

func TestOnListsEveryEngine(t *testing.T) {
	if got := OnlyTestedEngines(engineEntries(), nil, true); len(got) != 5 {
		t.Fatalf("on: got %v, want all five", ids(got))
	}
}

func TestTheSwitchIsReadFromConfigJSON(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	if got := ConfigPath(); got != path {
		t.Fatalf("ConfigPath = %q, want GAIA_CONFIG_FILE %q", got, path)
	}
	if ExperimentalBackends() {
		t.Fatal("no config.json read as on")
	}
	for raw, want := range map[string]bool{
		`{"experimental_backends": true}`:  true,
		`{"experimental_backends": false}`: false,
		`{"experimental_backends": "yes"}`: false,
		`{`:                                false,
	} {
		if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := ExperimentalBackends(); got != want {
			t.Errorf("%s: ExperimentalBackends = %v, want %v", raw, got, want)
		}
	}
}
