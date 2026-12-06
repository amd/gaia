// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// buildEchoAgent compiles a stand-in for gaiacpp --stdio that answers each
// stdin line with that line, verbatim, so a test can read what was sent.
func buildEchoAgent(t *testing.T) string {
	t.Helper()
	src := `package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
)

func main() {
	in := bufio.NewScanner(os.Stdin)
	in.Buffer(make([]byte, 0, 1<<20), 1<<20)
	for in.Scan() {
		out, _ := json.Marshal(map[string]string{"type": "final", "answer": in.Text()})
		fmt.Println(string(out))
	}
}
`
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "echo.go"), []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(dir, "echo_agent")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	cmd := exec.Command("go", "build", "-o", bin, filepath.Join(dir, "echo.go"))
	cmd.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build echo agent: %v\n%s", err, out)
	}
	return bin
}

// sentLine sends query and returns the stdin line the agent received.
func sentLine(t *testing.T, c *SubprocessClient, query string) map[string]any {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	ch, err := c.Send(ctx, query)
	if err != nil {
		t.Fatalf("Send(%q): %v", query, err)
	}
	var answer string
	for evt := range ch {
		if f, ok := evt.(event.CanonicalFinalEvent); ok {
			answer = f.Answer
		}
	}
	var line map[string]any
	if err := json.Unmarshal([]byte(answer), &line); err != nil {
		t.Fatalf("the agent did not get a JSON line for %q: %q (%v)", query, answer, err)
	}
	return line
}

func stubWindows(t *testing.T, windows map[string]int) *[]string {
	t.Helper()
	var asked []string
	t.Cleanup(lemonade.StubContextWindowForTest(func(_ context.Context, model string) (*int, error) {
		asked = append(asked, model)
		w, ok := windows[model]
		if !ok {
			return nil, errors.New("the model server did not report its memory")
		}
		return &w, nil
	}))
	return &asked
}

// gaiacpp reloads a model at its own small launch window after an idle unload
// or a crash; each query carries the window the app sized, as the Agent UI's do.
func TestEveryGaiacppQueryCarriesTheWindowSizedForItsModel(t *testing.T) {
	isolateSubprocessConnection(t)
	asked := stubWindows(t, map[string]int{"Qwen4-35B-A3B-GGUF": 131072, "Gemma-4-E4B-it-GGUF": 65536})
	c := NewNativeSubprocessClient(buildEchoAgent(t), []string{"--stdio", "--model", "Qwen4-35B-A3B-GGUF"}, false)
	defer c.Close()

	first := sentLine(t, c, "summarize\nthis")
	if first[queryKey] != "summarize\nthis" || first[ctxSizeKey] != float64(131072) {
		t.Errorf("first query line = %v, want the query with ctx_size 131072", first)
	}
	// A /model switch the agent confirmed: the next query is sized for the new model.
	c.RecordModelSwitch("Gemma-4-E4B-it-GGUF", false)
	if got := sentLine(t, c, "again")[ctxSizeKey]; got != float64(65536) {
		t.Errorf("after the switch ctx_size = %v, want 65536", got)
	}
	// The warm-up loads the model too.
	if got := sentLine(t, c, WarmUpQuery)[ctxSizeKey]; got != float64(65536) {
		t.Errorf("warm-up ctx_size = %v, want 65536", got)
	}
	want := []string{"Qwen4-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF", "Gemma-4-E4B-it-GGUF"}
	if strings.Join(*asked, ",") != strings.Join(want, ",") {
		t.Errorf("windows asked for %v, want %v", *asked, want)
	}
}

// The window is asked for on every query, so one chosen in Settings mid-chat
// is the one the next query loads with.
func TestAWindowChosenInSettingsReachesTheNextQuery(t *testing.T) {
	isolateSubprocessConnection(t)
	windows := map[string]int{"Gemma-4-E4B-it-GGUF": 65536}
	stubWindows(t, windows)
	c := NewNativeSubprocessClient(buildEchoAgent(t), []string{"--stdio", "--model", "Gemma-4-E4B-it-GGUF"}, false)
	defer c.Close()

	if got := sentLine(t, c, "one")[ctxSizeKey]; got != float64(65536) {
		t.Errorf("sized window = %v, want 65536", got)
	}
	windows["Gemma-4-E4B-it-GGUF"] = 98304
	if got := sentLine(t, c, "two")[ctxSizeKey]; got != float64(98304) {
		t.Errorf("window after the Settings change = %v, want 98304", got)
	}
}

// No window for a cloud model, for the sentinels that load none, or for the
// Python agent, which sizes its own loads; none of them asks the daemon.
func TestNoWindowIsSentWhereNoLocalModelIsLoaded(t *testing.T) {
	isolateSubprocessConnection(t)
	asked := stubWindows(t, map[string]int{"Gemma-4-E4B-it-GGUF": 65536})
	bin := buildEchoAgent(t)

	cloud := NewNativeSubprocessClient(bin, []string{"--stdio", "--model", "fireworks.glm-5"}, false)
	defer cloud.Close()
	if line := sentLine(t, cloud, "hi"); line[ctxSizeKey] != nil {
		t.Errorf("a cloud model was sent a window: %v", line)
	}

	local := NewNativeSubprocessClient(bin, []string{"--stdio", "--model", "Gemma-4-E4B-it-GGUF"}, false)
	defer local.Close()
	for _, q := range []string{clearConversationQuery, memoryDumpQuery} {
		if line := sentLine(t, local, q); line[ctxSizeKey] != nil {
			t.Errorf("sentinel %q was sent a window: %v", q, line)
		}
	}

	python := NewCanonicalSubprocessClient(bin, []string{"--model", "Gemma-4-E4B-it-GGUF"}, false)
	defer python.Close()
	if line := sentLine(t, python, "hi"); line[ctxSizeKey] != nil {
		t.Errorf("the Python agent was sent a window: %v", line)
	}
	if len(*asked) != 0 {
		t.Errorf("the daemon was asked for %v", *asked)
	}
}

// A window that can't be worked out stops the message and says why, rather
// than letting gaiacpp reload the model at its launch window.
func TestAWindowThatCannotBeWorkedOutStopsTheMessage(t *testing.T) {
	isolateSubprocessConnection(t)
	stubWindows(t, nil)
	c := NewNativeSubprocessClient(buildEchoAgent(t), []string{"--stdio", "--model", "Gemma-4-E4B-it-GGUF"}, false)
	defer c.Close()

	_, err := c.Send(context.Background(), "hi")
	if err == nil {
		t.Fatal("the message was sent without a window")
	}
	for _, want := range []string{"context window", "Gemma-4-E4B-it-GGUF", "not sent", "did not report its memory"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("err = %q, want it to say %q", err, want)
		}
	}
	if c.AgentStarted() {
		t.Error("the agent was started for a message that was not sent")
	}
}

func TestADaemonWindowBelowTheFloorIsRefused(t *testing.T) {
	stubWindows(t, map[string]int{"m": 512})
	if _, err := lemonade.ContextWindow(context.Background(), "m"); err == nil || !strings.Contains(err.Error(), "1024") {
		t.Errorf("err = %v, want a refusal naming the 1024-token floor", err)
	}
}
