// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/gaiadiscord"
)

// fakeDiscordCLI stands in for `gaia`: it logs each argv, answers with status,
// and fails any command that names failOn.
func fakeDiscordCLI(t *testing.T, status, failOn string) (calls func() []string) {
	t.Helper()
	dir := t.TempDir()
	log, out := filepath.Join(dir, "calls.txt"), filepath.Join(dir, "out.json")
	if err := os.WriteFile(out, []byte(status), 0o600); err != nil {
		t.Fatal(err)
	}
	if failOn == "" {
		failOn = "never-matches"
	}
	bin := filepath.Join(dir, "gaia")
	script := "#!/bin/sh\necho \"$@\" >> '" + log + "'\nif [ \"$2\" = '" + failOn +
		"' ]; then echo 'the bridge is stuck' >&2; exit 1; fi\ncat '" + out + "'\n"
	if runtime.GOOS == "windows" {
		bin += ".cmd"
		script = "@echo off\r\necho %*>> \"" + log + "\"\r\nif \"%2\"==\"" + failOn +
			"\" (echo the bridge is stuck 1>&2& exit /b 1)\r\ntype \"" + out + "\"\r\n"
	}
	if err := os.WriteFile(bin, []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	original := gaiadiscord.Binary
	gaiadiscord.Binary = func() (string, error) { return bin, nil }
	t.Cleanup(func() { gaiadiscord.Binary = original })
	return func() []string {
		data, err := os.ReadFile(log)
		if err != nil {
			t.Fatal(err)
		}
		return strings.Split(strings.TrimSpace(strings.ReplaceAll(string(data), "\r", "")), "\n")
	}
}

// typeCommand sends a line through the chat and feeds the answer back.
func typeCommand(t *testing.T, line string) ChatModel {
	t.Helper()
	m := slackModel(t)
	m.modelID = "test-model"
	next, cmd := m.submit(line)
	if cmd == nil {
		t.Fatalf("%s ran nothing", line)
	}
	var msg tea.Msg = cmd()
	next, _ = next.(ChatModel).Update(msg)
	return next.(ChatModel)
}

func TestEachDiscordCommandRunsItsOwnAction(t *testing.T) {
	const connected = `{"connected":true,"paired":true,"state":"connected","bot_name":"gaia","owner_name":"sam"}`
	for line, want := range map[string][]string{
		"/discord":            {"discord status --json"},
		"/discord start":      {"discord start --detach --model test-model"},
		"/discord restart":    {"discord restart --model test-model"},
		"/discord takeover":   {"discord restart --model test-model --take-over"},
		"/discord pair":       {"discord pair"},
		"/discord stop":       {"discord stop", "discord status --json"},
		"/discord disconnect": {"discord disconnect", "discord status --json"},
		"/discord skip":       {"discord decline"},
		"/discord never":      {"discord decline --never"},
	} {
		t.Run(line, func(t *testing.T) {
			calls := fakeDiscordCLI(t, connected, "")
			after := typeCommand(t, line)
			if got := calls(); !slices.Equal(got, want) {
				t.Fatalf("ran %q, want %q", got, want)
			}
			if note := lastStatus(t, after); strings.HasSuffix(note, "…") {
				t.Fatalf("the result was never shown: %q", note)
			}
		})
	}
}

func TestAFailedDiscordStopIsNotReportedAsStopped(t *testing.T) {
	calls := fakeDiscordCLI(t, `{"connected":true,"state":"connected","bot_name":"gaia"}`, "stop")
	after := typeCommand(t, "/discord stop")
	if got := calls(); len(got) != 1 {
		t.Fatalf("ran %q, want only the failed stop", got)
	}
	if note := lastStatus(t, after); !strings.Contains(note, "failed") || !strings.Contains(note, "the bridge is stuck") {
		t.Fatalf("note %q does not say the stop failed and why", note)
	}
}

func TestAnUnknownDiscordCommandListsTheRealOnes(t *testing.T) {
	next, cmd := slackModel(t).handleDiscordCommand("/discord stopp")
	if cmd != nil {
		t.Fatal("a mistyped command must run nothing")
	}
	note := lastStatus(t, next.(ChatModel))
	for _, name := range []string{"setup", "start", "stop", "restart", "takeover", "pair", "disconnect"} {
		if !strings.Contains(note, "/discord "+name) {
			t.Errorf("help lacks /discord %s:\n%s", name, note)
		}
	}
}
