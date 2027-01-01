// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ui

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/sessionstore"
)

func TestOneShotSessionIsNewThenContinued(t *testing.T) {
	t.Setenv("GAIA_HOME", t.TempDir())
	t.Setenv(client.HistoryFileEnv, "")
	dir, err := sessionstore.Dir()
	if err != nil {
		t.Fatal(err)
	}
	file, line, err := oneShotSession(flagship(), "5e55000a")
	if err != nil || file != sessionstore.HistoryPath(dir, "5e55000a") || line != "session 5e55000a: new" {
		t.Fatalf("new: %q, %q, %v", file, line, err)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	transcript := filepath.Join(dir, "5e55000a.jsonl")
	if err := os.WriteFile(transcript, []byte(`{"user":"hi","answer":"hello"}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, line, err = oneShotSession(flagship(), "5e55000a")
	if err != nil || line != "session 5e55000a: continuing, 1 earlier turn(s)" {
		t.Fatalf("continued: %q, %v", line, err)
	}
	if err := os.WriteFile(transcript, []byte("not json\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := oneShotSession(flagship(), "5e55000a"); err == nil || !strings.Contains(err.Error(), "not valid JSON") {
		t.Fatalf("unreadable: %v", err)
	}
}

func TestOneShotSessionRefusals(t *testing.T) {
	t.Setenv("GAIA_HOME", t.TempDir())
	t.Setenv(client.HistoryFileEnv, "")
	for _, tc := range []struct {
		name  string
		agent catalog.Agent
		id    string
		want  string
	}{
		{"another agent", catalog.Agent{ID: "email", Transport: catalog.TransportDaemon}, "5e55000a", "keeps no sessions"},
		{"daemon flagship", catalog.Agent{ID: catalog.FlagshipID, Transport: catalog.TransportDaemon}, "5e55000a", "keeps no sessions"},
		{"a name", flagship(), "triage", "is not a session id"},
		{"a path", flagship(), "../5e55000a", "is not a session id"},
		{"unchecked gaiacpp", catalog.Agent{ID: catalog.FlagshipID, Transport: catalog.TransportSubprocess, Native: true}, "5e55000a", "could not check the agent"},
	} {
		_, _, err := oneShotSession(tc.agent, tc.id)
		if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: err = %v, want %q", tc.name, err, tc.want)
		}
	}
	t.Setenv(client.HistoryFileEnv, "/tmp/mine.sqlite3")
	if _, _, err := oneShotSession(flagship(), "5e55000a"); err == nil || !strings.Contains(err.Error(), client.HistoryFileEnv) {
		t.Errorf("pinned: %v", err)
	}
}
