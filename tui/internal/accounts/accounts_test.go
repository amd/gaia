// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package accounts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func writeAccounts(t *testing.T, home string) {
	t.Helper()
	doc := map[string]any{
		"version":         1,
		"last_account_id": "guest00001",
		"accounts": []map[string]any{
			{"id": "admin00001", "name": "Alex", "color": "#1c7ed6", "role": "admin", "order": 0},
			{"id": "guest00001", "name": "Sam", "color": "#2b8a3e", "role": "guest", "order": 1},
		},
	}
	raw, _ := json.Marshal(doc)
	if err := os.WriteFile(filepath.Join(home, "accounts.json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestNoAccountsKeepsTheMachineHome(t *testing.T) {
	home := t.TempDir()
	t.Setenv("GAIA_HOME", home)
	t.Setenv(Env, "")
	if got := Home(); got != home {
		t.Fatalf("Home() = %q, want %q", got, home)
	}
	if got := ConfigPathFor(filepath.Join(home, "config.json")); got != "" {
		t.Fatalf("ConfigPathFor = %q, want one file", got)
	}
}

func TestPinFollowsNameAndSetsTheEnv(t *testing.T) {
	home := t.TempDir()
	t.Setenv("GAIA_HOME", home)
	t.Setenv("GAIA_CONFIG_FILE", "")
	t.Setenv(Env, "")
	writeAccounts(t, home)
	acct, ok, err := Pin("alex")
	if err != nil || !ok || acct.ID != "admin00001" {
		t.Fatalf("Pin(alex) = %+v %v %v", acct, ok, err)
	}
	if os.Getenv(Env) != "admin00001" {
		t.Fatalf("GAIA_ACCOUNT not set")
	}
	if Label() != "Alex" {
		t.Fatalf("Label() = %q", Label())
	}
	want := filepath.Join(home, "accounts", "admin00001", "config.json")
	if got := ConfigPathFor(filepath.Join(home, "config.json")); got != want {
		t.Fatalf("ConfigPathFor = %q, want %q", got, want)
	}
	if _, _, err := Pin("nobody"); err == nil {
		t.Fatal("Pin(nobody) should fail")
	}
}

func TestMergeAndSplitKeepAccountKeysApart(t *testing.T) {
	machine := map[string]any{"llamacpp_backend": "vulkan", "last_model": "stale"}
	account := map[string]any{"last_model": "Gemma", "llamacpp_backend": "ignored"}
	merged := Merge(machine, account)
	if merged["last_model"] != "Gemma" || merged["llamacpp_backend"] != "vulkan" {
		t.Fatalf("Merge = %v", merged)
	}
	m, a := Split(merged)
	if _, ok := m["last_model"]; ok {
		t.Fatalf("machine half kept an account key: %v", m)
	}
	if a["last_model"] != "Gemma" {
		t.Fatalf("account half = %v", a)
	}
}

func TestDirForUsesTheLastOpenedAccount(t *testing.T) {
	home := t.TempDir()
	writeAccounts(t, home)
	got := DirFor(home, func(string) (string, bool) { return "", false })
	if want := filepath.Join(home, "accounts", "guest00001"); got != want {
		t.Fatalf("DirFor = %q, want %q", got, want)
	}
}
