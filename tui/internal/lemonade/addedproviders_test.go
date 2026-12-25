// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"os"
	"path/filepath"
	"testing"
)

func writeAddedProvidersConfig(t *testing.T, body string) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
}

func TestIsAddedCloudIDNeedsASavedProvider(t *testing.T) {
	writeAddedProvidersConfig(t, `{"cloud_providers": [{"id": "venice", "name": "Venice AI"}]}`)
	for id, want := range map[string]bool{
		"venice.llama-4":           true,
		"other.llama-4":            false,
		"user.My-Model-GGUF":       false,
		"Qwen3.5-4B-GGUF":          false,
		"venice.":                  false,
		"Qwen3.6-35B-A3B-GGUF.bak": false,
	} {
		got, err := IsAddedCloudID(id)
		if err != nil {
			t.Fatalf("%s: %v", id, err)
		}
		if got != want {
			t.Errorf("IsAddedCloudID(%q) = %v, want %v", id, got, want)
		}
	}
}

// The provider saved with the last model outlives the provider itself.
func TestAModelOfARemovedProviderIsStillACloudModel(t *testing.T) {
	writeAddedProvidersConfig(t, `{"last_provider": "venice", "last_model": "venice.llama-4"}`)
	if got, err := IsAddedCloudID("venice.llama-4"); !got || err != nil {
		t.Errorf("IsAddedCloudID = %v, %v; want true", got, err)
	}
	if got, err := IsAddedCloudID("other.llama-4"); got || err != nil {
		t.Errorf("another provider's model = %v, %v; want false", got, err)
	}
}

func TestCouldBeCloudIDNeedsAProviderName(t *testing.T) {
	for id, want := range map[string]bool{
		"venice.llama-4": true, "Qwen3.5-2B-GGUF": false, "user.my.model": false, "gemma4-it-e4b-FLM": false,
	} {
		if got := CouldBeCloudID(id); got != want {
			t.Errorf("CouldBeCloudID(%q) = %v, want %v", id, got, want)
		}
	}
}

func TestIsAddedCloudIDWithNoConfig(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "missing.json"))
	if got, err := IsAddedCloudID("venice.llama-4"); got || err != nil {
		t.Errorf("no config.json means no added providers, got %v, %v", got, err)
	}
}

func TestIsAddedCloudIDReportsAMalformedConfig(t *testing.T) {
	writeAddedProvidersConfig(t, `{"cloud_providers": "venice"}`)
	if _, err := IsAddedCloudID("venice.llama-4"); err == nil {
		t.Error("a malformed cloud_providers key was read as no providers")
	}
}
