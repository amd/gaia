// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/event"
)

// midAnswerCrashSrc streams part of an answer, logs as gaiacpp does, and exits
// before the turn ends.
const midAnswerCrashSrc = `package main

import (
	"bufio"
	"fmt"
	"os"
	"strings"
)

func main() {
	line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
	fmt.Println("{\"type\":\"token\",\"delta\":\"Half an answer\"}")
	for i := 0; i < 20; i++ {
		fmt.Fprintln(os.Stderr, "[HttpClient] POST http://localhost:1/api/v1/chat/completions")
	}
	if strings.Contains(line, "cleanly") {
		os.Exit(0)
	}
	os.Exit(3)
}
`

func crashMidAnswer(t *testing.T, query string) event.AgentErrorEvent {
	t.Helper()
	isolateSubprocessConnection(t)
	c := NewCanonicalSubprocessClient(buildAgentFrom(t, t.TempDir(), "mid_answer_crash", midAnswerCrashSrc), nil, false)
	defer c.Close()
	ch, err := c.Send(context.Background(), query)
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	var got *event.AgentErrorEvent
	for evt := range ch {
		if ae, ok := evt.(event.AgentErrorEvent); ok {
			got = &ae
		}
	}
	if got == nil {
		t.Fatal("the agent died mid-answer and nothing was reported")
	}
	return *got
}

func TestDeadAgentIsOneShortMessageAndItsLogGoesToAFile(t *testing.T) {
	home := t.TempDir()
	t.Setenv(control.EnvHome, home)

	got := crashMidAnswer(t, "crash")
	path := filepath.Join(home, ExitLogName)
	if strings.Contains(got.Content, "[HttpClient]") || strings.Contains(got.Content, "\n") {
		t.Errorf("log lines reached the message: %q", got.Content)
	}
	for _, want := range []string{"code 3", "next message will start it again", path} {
		if !strings.Contains(got.Content, want) {
			t.Errorf("message lacks %q: %q", want, got.Content)
		}
	}
	log, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("the named log does not exist: %v", err)
	}
	if n := strings.Count(string(log), "[HttpClient]"); n != 20 || !strings.Contains(string(log), "exited with code 3") {
		t.Errorf("log holds %d of 20 lines:\n%s", n, log)
	}
}

// Exit code 0 is still a dead agent when the turn never ended.
func TestAgentThatExitsCleanlyMidAnswerIsReported(t *testing.T) {
	t.Setenv(control.EnvHome, t.TempDir())
	if got := crashMidAnswer(t, "exit cleanly"); !strings.Contains(got.Content, "next message will start it again") {
		t.Errorf("message = %q", got.Content)
	}
}

func TestDeadAgentSaysWhenItsLogCannotBeSaved(t *testing.T) {
	blocked := filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(blocked, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(control.EnvHome, blocked)
	got := crashMidAnswer(t, "crash")
	if !strings.Contains(got.Content, "could not be saved") || !strings.Contains(got.Output, "[HttpClient]") {
		t.Errorf("content = %q, output = %q", got.Content, got.Output)
	}
}

func TestExitLogStartsOverWhenItIsLarge(t *testing.T) {
	home := t.TempDir()
	t.Setenv(control.EnvHome, home)
	path := filepath.Join(home, ExitLogName)
	if err := os.WriteFile(path, make([]byte, exitLogMax+1), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := saveExitLog("agent", 1, "why it died"); err != nil {
		t.Fatal(err)
	}
	if info, err := os.Stat(path); err != nil || info.Size() > 1024 {
		t.Fatalf("log did not start over: %v, %v", info, err)
	}
	if _, err := os.Stat(path + ".1"); err != nil {
		t.Fatalf("the previous log was not kept: %v", err)
	}
}
