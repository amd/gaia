// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ui

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/sessionstore"
)

func TestOneShotSessionIsNewThenContinued(t *testing.T) {
	t.Setenv(control.EnvHome, t.TempDir())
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
	// A first turn that timed out or was killed leaves only what the model replays.
	if err := os.WriteFile(file, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	_, line, err = oneShotSession(flagship(), "5e55000a")
	if err != nil || line != "session 5e55000a: continuing, 0 finished turn(s)" {
		t.Fatalf("unfinished: %q, %v", line, err)
	}
	transcript := filepath.Join(dir, "5e55000a.jsonl")
	if err := os.WriteFile(transcript, []byte(`{"user":"hi","answer":"hello"}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, line, err = oneShotSession(flagship(), "5e55000a")
	if err != nil || line != "session 5e55000a: continuing, 1 finished turn(s)" {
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
	t.Setenv(control.EnvHome, t.TempDir())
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

func TestOneShotSessionReachesTheAgent(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("the stub agent is a shell script")
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"data":[{"id":"` + lemonade.DefaultChatModel + `","downloaded":true}]}`))
	}))
	defer server.Close()
	bin, home := t.TempDir(), t.TempDir()
	args := filepath.Join(bin, "args")
	stub := "#!/bin/sh\necho \"$@\" > '" + args + "'\nread -r line\necho '{\"type\":\"final\",\"answer\":\"ok\"}'\n"
	if err := os.WriteFile(filepath.Join(bin, catalog.NativeAgentBinary), []byte(stub), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("HOME", home)
	t.Setenv("GAIA_HOME", home)
	t.Setenv(control.EnvHome, home)
	t.Setenv("GAIA_CONFIG_DIR", "")
	t.Setenv("LEMONADE_BASE_URL", server.URL+"/api/v1")
	t.Setenv(catalog.NativePathEnv, "")
	t.Setenv(client.HistoryFileEnv, "")
	t.Chdir(t.TempDir())

	code, err := RunAgent(catalog.FlagshipID, "hi", "", false, time.Minute, nil,
		false, false, "", "", AgentChoice{}, nil, time.Now(), "5e55000a")
	if err != nil || code != 0 {
		t.Fatalf("code %d, %v", code, err)
	}
	dir, err := sessionstore.Dir()
	if err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(args)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		client.HistoryFileFlag + " " + sessionstore.HistoryPath(dir, "5e55000a"),
		client.SessionKindFlag + " " + sessionstore.KindChat,
	} {
		if !strings.Contains(string(got), want) {
			t.Errorf("agent started with %q, want %q", got, want)
		}
	}
}
