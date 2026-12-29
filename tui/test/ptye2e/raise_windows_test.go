// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows && computerusetest

package ptye2e

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/computeruse"
)

// Run with:  go test -tags computerusetest ./test/ptye2e/
//
// The terminal app is built with the same tag, which moves the saved level to
// a throwaway credential-store entry and changes nothing else: the checks and
// the typed confirmation are the released ones. PTYE2E_SHOTS names a directory
// to keep the screens in.

const chatModel = "Qwen3.6-35B-A3B-GGUF"

func build(t *testing.T, dir, name, pkg string, tags ...string) string {
	t.Helper()
	out := filepath.Join(dir, name)
	args := []string{"build"}
	if len(tags) > 0 {
		args = append(args, "-tags", strings.Join(tags, ","))
	}
	cmd := exec.Command("go", append(args, "-o", out, pkg)...)
	cmd.Dir = filepath.Join("..", "..")
	if msg, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("go build %s: %v\n%s", pkg, err, msg)
	}
	return out
}

// modelServer answers what the launch checks ask of Lemonade. It loads nothing.
func modelServer(t *testing.T) string {
	t.Helper()
	row := func(id string, labels ...string) map[string]any {
		return map[string]any{"id": id, "recipe": "llamacpp", "downloaded": true, "labels": labels, "checkpoint": "x", "size": 1.0}
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body any = map[string]any{}
		switch path := r.URL.Path; {
		case strings.HasSuffix(path, "/health"):
			body = map[string]any{"status": "ok", "version": "10.12.0", "model_loaded": chatModel,
				"all_models_loaded": []any{map[string]any{"model_name": chatModel, "type": "llm", "device": "gpu",
					"recipe": "llamacpp", "recipe_options": map[string]any{"ctx_size": 65536}}}}
		case strings.HasSuffix(path, "/models"):
			body = map[string]any{"object": "list", "data": []any{
				row(chatModel, "tool-calling", "vision"),
				row("user.embeddinggemma-300m-GGUF", "embeddings"),
				row("embeddinggemma-300m-GGUF", "embeddings"),
			}}
		case strings.HasSuffix(path, "/system-info"):
			body = map[string]any{"Physical Memory": "128 GB", "devices": map[string]any{}}
		case strings.HasSuffix(path, "/embeddings"):
			body = map[string]any{"data": []any{map[string]any{"index": 0, "embedding": []float64{0.1, 0.2, 0.3}}}}
		case strings.HasSuffix(path, "/load"):
			body = map[string]any{"status": "success"}
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(body)
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}

// isolatedEnv is this process's environment with every GAIA home moved into
// dir and nothing that would lock, simulate or shrink computer use.
func isolatedEnv(dir string, extra ...string) []string {
	drop := []string{"GAIA_", "LEMONADE_", "MOCKAGENT_", "FAKEGAIACPP_"}
	var env []string
	for _, kv := range os.Environ() {
		keep := true
		for _, prefix := range drop {
			if strings.HasPrefix(strings.ToUpper(kv), prefix) {
				keep = false
			}
		}
		if keep {
			env = append(env, kv)
		}
	}
	for _, name := range []string{"GAIA_HOME", "GAIA_CONFIG_DIR", "GAIA_TUI_HOME", "GAIA_DAEMON_HOME"} {
		env = append(env, name+"="+dir)
	}
	env = append(env,
		"GAIA_CONFIG_FILE="+filepath.Join(dir, "config.json"),
		"GAIA_MEMORY_DB="+filepath.Join(dir, "memory.db"),
	)
	return append(env, extra...)
}

// realEntry is what Windows lists for the real saved level, read and never written.
func realEntry(t *testing.T) string {
	t.Helper()
	out, _ := exec.Command(filepath.Join(os.Getenv("SystemRoot"), "System32", "cmdkey.exe"),
		"/list:"+computeruse.CredentialTarget).CombinedOutput()
	return string(out)
}

func keep(t *testing.T, term *Terminal, name string) {
	t.Helper()
	dir := os.Getenv("PTYE2E_SHOTS")
	if dir == "" {
		return
	}
	if err := os.WriteFile(filepath.Join(dir, name+".txt"), []byte(term.Screen.Text()+"\n"), 0o600); err != nil {
		t.Fatalf("could not keep the screen: %v", err)
	}
}

// intoChat answers the launch screens until the chat prompt is up and idle.
func intoChat(t *testing.T, term *Terminal) {
	t.Helper()
	const (
		prompt   = "Ask anything"
		where    = "where should chat run?"
		halted   = "Press enter to start without"
		starting = "Waiting for the model"
		provider = "Choose where GAIA runs chat inference."
	)
	deadline := time.Now().Add(3 * time.Minute)
	for time.Now().Before(deadline) {
		if _, err := term.WaitFor(time.Minute, prompt, where, halted, starting, provider); err != nil {
			t.Fatal(err)
		}
		// Let the screen settle: a panel can open over the prompt a moment later.
		time.Sleep(1500 * time.Millisecond)
		screen := term.Screen.Text()
		switch {
		case strings.Contains(screen, provider), strings.Contains(screen, starting):
			// The stand-in agent never finishes restoring a model; stop it,
			// and close the provider panel that stopping opens.
			term.Esc()
		case strings.Contains(screen, where), strings.Contains(screen, halted):
			term.Enter()
		case strings.Contains(screen, prompt):
			return
		}
	}
	t.Fatalf("the chat prompt never came up; the screen shows:\n%s", term.Screen.Text())
}

// stopDaemon ends the GAIA daemon the app under test started in home, which
// would otherwise outlive the test.
func stopDaemon(t *testing.T, home string) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(home, "instance.json"))
	if err != nil {
		return
	}
	var instance struct {
		PID     int    `json:"pid"`
		Service string `json:"service"`
	}
	if json.Unmarshal(raw, &instance) != nil || instance.PID <= 0 || instance.Service != "gaia-daemon" {
		return
	}
	if p, err := os.FindProcess(instance.PID); err == nil {
		if err := p.Kill(); err != nil {
			t.Logf("the daemon this test started (pid %d) was not stopped: %v", instance.PID, err)
		}
	}
}

// tempDir is the app's home for one test, removed at the end with its daemon.
func tempDir(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "gaia-ptye2e-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		stopDaemon(t, dir)
		for i := 0; i < 20; i++ {
			if os.RemoveAll(dir) == nil {
				return
			}
			time.Sleep(500 * time.Millisecond)
		}
		t.Logf("left %s behind: a file in it is still open", dir)
	})
	return dir
}

func say(t *testing.T, term *Terminal, line, want string) {
	t.Helper()
	if err := term.Type(line); err != nil {
		t.Fatal(err)
	}
	// Sent only once the app shows the whole line where it is typed.
	typed := func() bool {
		for _, row := range strings.Split(term.Screen.Text(), "\n") {
			if row = strings.TrimSpace(row); row == line || row == "› "+line {
				return true
			}
		}
		return false
	}
	for deadline := time.Now().Add(10 * time.Second); !typed(); time.Sleep(50 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("typed %q, but the screen shows:\n%s", line, term.Screen.Text())
		}
	}
	if err := term.Enter(); err != nil {
		t.Fatal(err)
	}
	if _, err := term.WaitFor(30*time.Second, want); err != nil {
		t.Fatalf("after %q: %v", line, err)
	}
}

func savedLevel(t *testing.T) computeruse.Level {
	t.Helper()
	level, err := computeruse.Saved().Load()
	if err != nil {
		t.Fatal(err)
	}
	return level
}

func switchOn(t *testing.T, dir string) bool {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(dir, "config.json"))
	if os.IsNotExist(err) {
		return false
	}
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Switches map[string]bool `json:"harness_switches"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("config.json: %v\n%s", err, raw)
	}
	return doc.Switches["computer_use"]
}

// launch starts the real terminal app on a pseudo-console, in a home of its
// own, saving the level to a throwaway entry, and waits for chat.
func launch(t *testing.T, extraEnv ...string) (term *Terminal, home, argsFile, realBefore string) {
	t.Helper()
	return launchVia(t, nil, extraEnv...)
}

// standIn builds a program called name that runs the script in FAKEGAIACPP_MOCK:
// a parent with a chosen name, for the rule that reads who started a command.
func standIn(t *testing.T, name string) string {
	t.Helper()
	dir := t.TempDir()
	if folder := filepath.Dir(name); folder != "." {
		dir = filepath.Join(dir, folder)
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	return build(t, dir, filepath.Base(name), "./test/ptye2e/fakegaiacpp")
}

// launchVia is launch with the app started the way via says: via gets the
// app's command line and returns the one to run, with any environment it needs.
func launchVia(t *testing.T, via func(command string) (string, []string), extraEnv ...string) (term *Terminal, home, argsFile, realBefore string) {
	t.Helper()
	bin, home := t.TempDir(), tempDir(t)
	app := build(t, bin, "gaia-cli.exe", "./cmd/gaia", "computerusetest")
	mock := build(t, bin, "mock-agent.exe", "./test/mockagent")
	agent := build(t, bin, "gaiacpp.exe", "./test/ptye2e/fakegaiacpp")
	argsFile = filepath.Join(home, "agent-args.txt")
	// A PC that already chose its chat model, so the launch goes to chat.
	config := fmt.Sprintf(`{"default_model": %q}`, chatModel)
	if err := os.WriteFile(filepath.Join(home, "config.json"), []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}

	target := fmt.Sprintf("%s%d", computeruse.TestTargetPrefix, os.Getpid())
	t.Setenv(computeruse.TestTargetEnv, target)
	t.Cleanup(func() {
		if err := computeruse.DeleteTestEntry(); err != nil {
			t.Errorf("the throwaway entry %s was not removed: %v", target, err)
		}
	})
	realBefore = realEntry(t)
	if level := savedLevel(t); level != computeruse.Off {
		t.Fatalf("the throwaway entry starts at %q", level)
	}

	env := isolatedEnv(home, append([]string{
		"LEMONADE_BASE_URL=" + modelServer(t),
		computeruse.TestTargetEnv + "=" + target,
		"FAKEGAIACPP_MOCK=" + mock,
		"FAKEGAIACPP_ARGS=" + argsFile,
	}, extraEnv...)...)
	command := fmt.Sprintf(`"%s" --agent-program "%s"`, app, agent)
	if via != nil {
		var more []string
		command, more = via(command)
		// A name given twice keeps its first value on Windows: the later one replaces it here.
		for _, kv := range more {
			name := strings.SplitN(kv, "=", 2)[0] + "="
			kept := env[:0]
			for _, old := range env {
				if !strings.HasPrefix(old, name) {
					kept = append(kept, old)
				}
			}
			env = append(kept, kv)
		}
	}
	term, err := Start(command, env, 120, 40)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { term.Close() })
	intoChat(t, term)
	// The agent is up: nothing else is about to redraw the input line.
	if _, err := term.WaitFor(time.Minute, "has read its instructions"); err != nil {
		t.Fatal(err)
	}
	return term, home, argsFile, realBefore
}

func TestAPersonAtARealTerminalTurnsComputerUseOn(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	term, home, argsFile, realBefore := launch(t)

	say(t, term, "/computer-use", "Turn it on with /computer-use system or /computer-use apps.")
	keep(t, term, "1-off")

	// Asking explains and saves nothing.
	say(t, term, "/computer-use system", "System settings would let")
	keep(t, term, "2-asked")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
		t.Fatalf("asking alone saved level %q, switch %v", level, on)
	}

	// Anything else typed cancels: a confirm after it confirms nothing.
	say(t, term, "/computer-use help", "Only you can turn this on.")
	say(t, term, "/computer-use confirm", "Nothing to confirm.")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
		t.Fatalf("a confirm with nothing asked saved level %q, switch %v", level, on)
	}

	say(t, term, "/computer-use apps", "Apps too would let")
	say(t, term, "/computer-use confirm", "Computer use is ON: Apps too.")
	keep(t, term, "3-on")
	if level := savedLevel(t); level != computeruse.Apps {
		t.Fatalf("the saved level is %q, want apps", level)
	}
	if !switchOn(t, home) {
		t.Fatal("chat's switch is off after turning computer use on")
	}

	// The agent is started again with the flag that asks for the tools.
	deadline := time.Now().Add(30 * time.Second)
	for {
		raw, _ := os.ReadFile(argsFile)
		lines := strings.Split(strings.TrimSpace(string(raw)), "\n")
		if strings.Contains(lines[len(lines)-1], "--computer-use") {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the agent was never restarted with --computer-use; it was started with:\n%s", raw)
		}
		time.Sleep(200 * time.Millisecond)
	}

	say(t, term, "/computer-use", "Computer use: Apps too")
	say(t, term, "/computer-use off", "Computer use is off.")
	keep(t, term, "4-off-again")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
		t.Fatalf("after off: level %q, switch %v", level, on)
	}
	if after := realEntry(t); after != realBefore {
		t.Fatalf("the real saved level changed.\nbefore:\n%s\nafter:\n%s", realBefore, after)
	}
}

// A terminal GAIA's agent can type into is a real terminal too. The app the
// agent starts there carries the marker, and refuses to raise the level.
func TestATerminalAppStartedByTheAgentRefusesToTurnComputerUseOn(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	term, home, _, realBefore := launch(t, computeruse.AgentShellEnv+"=1")

	say(t, term, "/computer-use apps", "this GAIA was started by GAIA")
	keep(t, term, "5-refused-under-the-agent")
	// A narrow terminal may wrap the last sentence between words.
	screen := strings.Join(strings.Fields(term.Screen.Text()), " ")
	for _, want := range []string{"Only you can turn computer use on", "Nothing was changed."} {
		if !strings.Contains(screen, want) {
			t.Fatalf("the refusal lacks %q:\n%s", want, screen)
		}
	}
	if strings.Contains(screen, "would let") {
		t.Fatalf("the level was explained as if it could be confirmed:\n%s", screen)
	}
	say(t, term, "/computer-use confirm", "Nothing to confirm.")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
		t.Fatalf("raised under the agent: level %q, switch %v", level, on)
	}

	// Turning it off stays one command, wherever the app was started.
	if err := computeruse.Saved().Save(computeruse.System); err != nil {
		t.Fatal(err)
	}
	say(t, term, "/computer-use off", "Computer use is off.")
	if level := savedLevel(t); level != computeruse.Off {
		t.Fatalf("after off: level %q", level)
	}
	if after := realEntry(t); after != realBefore {
		t.Fatalf("the real saved level changed.\nbefore:\n%s\nafter:\n%s", realBefore, after)
	}
}

// The real `gaia computer-use enable`, on a real terminal that GAIA started.
// It must refuse before it asks: this test never types, so nothing can be saved.
// Needs PTYE2E_PYTHON, a Python that can import this checkout's gaia.
func TestTheCommandStartedByGAIARefusesOnARealTerminal(t *testing.T) {
	python := os.Getenv("PTYE2E_PYTHON")
	if python == "" {
		t.Skip("set PTYE2E_PYTHON to a Python with GAIA's dependencies")
	}
	src, err := filepath.Abs(filepath.Join("..", "..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	agent := build(t, bin, "gaiacpp.exe", "./test/ptye2e/fakegaiacpp")
	script := filepath.Join(bin, "enable.cmd")
	line := fmt.Sprintf(`"%s" -m gaia.cli computer-use enable --level apps`, python)
	if err := os.WriteFile(script, []byte("@"+line+"\r\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	realBefore := realEntry(t)
	for name, run := range map[string]struct {
		command string
		env     []string
		want    string
	}{
		"the agent-shell marker":                       {line, []string{computeruse.AgentShellEnv + "=1"}, computeruse.AgentShellEnv + " is set"},
		"an agent among the processes that started it": {`"` + agent + `"`, []string{"FAKEGAIACPP_MOCK=" + script}, "by gaiacpp.exe"},
	} {
		t.Run(name, func(t *testing.T) {
			env := append(isolatedEnv(tempDir(t), "PYTHONPATH="+src, "PYTHONIOENCODING=utf-8"), run.env...)
			term, err := Start(run.command, env, 160, 30)
			if err != nil {
				t.Fatal(err)
			}
			defer term.Close()
			if _, err := term.WaitFor(2*time.Minute, "Nothing changed", "Type 'enable'"); err != nil {
				t.Fatal(err)
			}
			keep(t, term, "6-cli-"+strings.Fields(name)[1])
			screen := strings.Join(strings.Fields(term.Screen.Text()), " ")
			if strings.Contains(screen, "Type 'enable'") {
				t.Fatalf("the command asked for the confirmation:\n%s", screen)
			}
			for _, want := range []string{"Only you can turn computer use on", run.want, "outside GAIA", "Nothing changed"} {
				if !strings.Contains(screen, want) {
					t.Errorf("the refusal lacks %q:\n%s", want, screen)
				}
			}
		})
	}
	if after := realEntry(t); after != realBefore {
		t.Fatalf("the real saved level changed.\nbefore:\n%s\nafter:\n%s", realBefore, after)
	}
}

// underStandIn starts the app as the child of a program called name. The
// app's own agent stand-in reads the same variable, so the script tells the
// two apart: the first run starts the app, the next one the mock agent.
func underStandIn(t *testing.T, name string) func(string) (string, []string) {
	return underStandInVia(t, name, func(_ *testing.T, command string) string { return command })
}

const gitBash = `C:\Program Files\Git\usr\bin\bash.exe`

// throughGitBash runs command as the last line of a script a second Git Bash
// runs, with a second command after it so the first Git Bash has to fork. Git
// Bash's fork then replaces itself, and Windows then points the new
// shell at a parent that is gone: the chain above the app is cut.
func throughGitBash(t *testing.T, command string) string {
	t.Helper()
	dir := t.TempDir()
	script := filepath.Join(dir, "start.sh")
	if err := os.WriteFile(script, []byte("#!/bin/sh\n"+strings.ReplaceAll(command, `\`, "/")+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return fmt.Sprintf(`"%s" -c "bash '%s'; true"`, gitBash, filepath.ToSlash(script))
}

func underStandInVia(t *testing.T, name string, inner func(*testing.T, string) string) func(string) (string, []string) {
	return func(command string) (string, []string) {
		parent := standIn(t, name)
		mock := build(t, t.TempDir(), "mock-agent.exe", "./test/mockagent")
		script := filepath.Join(t.TempDir(), "start.cmd")
		body := fmt.Sprintf("@if defined PTYE2E_INNER (\"%s\") else (set PTYE2E_INNER=1& set FAKEGAIACPP_CONSOLE=& %s)\r\n",
			mock, inner(t, command))
		if err := os.WriteFile(script, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return `"` + parent + `"`, []string{"FAKEGAIACPP_MOCK=" + script, "FAKEGAIACPP_CONSOLE=1"}
	}
}

// The real terminal app, started the ways a person starts it. Each may ask
// for a level; a refusal would leave them no way to turn computer use on here.
func TestTheWaysAPersonStartsTheTerminalAppMayAskForALevel(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	system := os.Getenv("SystemRoot")
	for name, via := range map[string]func(string) (string, []string){
		"Command Prompt": func(c string) (string, []string) {
			return `"` + filepath.Join(system, "System32", "cmd.exe") + `" /c "` + c + `"`, nil
		},
		"PowerShell": func(c string) (string, []string) {
			quoted := strings.ReplaceAll(c, `"`, `'`)
			return `"` + filepath.Join(system, "System32", "WindowsPowerShell", "v1.0", "powershell.exe") +
				`" -NoProfile -Command "& ` + quoted + `"`, nil
		},
		"VS Code's terminal":        underStandIn(t, "Code.exe"),
		"another Electron app":      underStandIn(t, "electron.exe"),
		"a program named like ours": underStandIn(t, "gaia-helper.exe"),
	} {
		t.Run(name, func(t *testing.T) {
			term, home, _, realBefore := launchVia(t, via)
			say(t, term, "/computer-use apps", "Apps too would let")
			if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
				t.Fatalf("asking alone saved level %q, switch %v", level, on)
			}
			if after := realEntry(t); after != realBefore {
				t.Fatalf("the real saved level changed.\nbefore:\n%s\nafter:\n%s", realBefore, after)
			}
		})
	}
}

// The real terminal app with GAIA among the programs that started it, and no marker.
func TestTheTerminalAppUnderGAIARefusesByWhoStartedIt(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	for name, parent := range map[string]string{
		"the native agent":            "gaiacpp.exe",
		"the desktop app":             "gaia-ui.exe",
		"the desktop app's dev build": filepath.Join("gaia", "apps", "webui", "node_modules", "electron", "dist", "electron.exe"),
		// The chain is cut above the app; Git Bash's own list and the job still lead to the agent.
		"the native agent, through Git Bash": "gaiacpp.exe|bash",
	} {
		t.Run(name, func(t *testing.T) {
			via := underStandIn(t, parent)
			if base, found := strings.CutSuffix(parent, "|bash"); found {
				if _, err := os.Stat(gitBash); err != nil {
					t.Skip("Git Bash is not installed at " + gitBash)
				}
				parent, via = base, underStandInVia(t, base, throughGitBash)
			}
			term, home, _, _ := launchVia(t, via)
			say(t, term, "/computer-use apps", "was started inside GAIA")
			// The screen wraps the sentence, so read it with the line breaks taken out.
			if shown := strings.Join(strings.Fields(term.Screen.Text()), " "); !strings.Contains(shown, "(by "+filepath.Base(parent)+")") {
				t.Fatalf("the refusal does not name %s:\n%s", filepath.Base(parent), term.Screen.Text())
			}
			if strings.Contains(term.Screen.Text(), "would let") {
				t.Fatalf("the level was explained as if it could be confirmed:\n%s", term.Screen.Text())
			}
			if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
				t.Fatalf("raised under %s: level %q, switch %v", parent, level, on)
			}
		})
	}
}
