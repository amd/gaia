// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows && computerusetest

package ptye2e

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/computeruse"
)

// First-run setup needs the real `gaia` command and daemon, and a model server
// that has downloaded nothing. Name them to run these:
//
//	PTYE2E_GAIA      a gaia.exe that runs this checkout
//	PTYE2E_GAIACPP   a built gaiacpp.exe, which setup's test chat runs
//	PTYE2E_PYTHON    a Python, to start installer/headless/fake_model_server.py --catalog
//	                 anew for each test; or
//	PTYE2E_LEMONADE  one already running, as http://host:port/api/v1. It keeps what it
//	                 downloaded, so only the first launch against it picks a model.
func firstRun(t *testing.T, extraArgs string, extraEnv ...string) (term *Terminal, home string) {
	t.Helper()
	pc := newPC(t, extraEnv...)
	return pc.start(t, extraArgs), pc.home
}

// pc is a home that has never run GAIA, and what starts the terminal app in it.
type pc struct {
	app, home string
	env       []string
}

func (p pc) start(t *testing.T, extraArgs string) *Terminal {
	t.Helper()
	term, err := Start(fmt.Sprintf(`"%s" %s`, p.app, extraArgs), p.env, 120, 44)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { term.Close() })
	return term
}

// seenOffer reads whether a launch saved that it showed the computer-use step.
func (p pc) seenOffer(t *testing.T) bool {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(p.home, "config.json"))
	if os.IsNotExist(err) {
		return false
	}
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Seen bool `json:"computer_use_offer_seen"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("config.json: %v\n%s", err, raw)
	}
	return doc.Seen
}

// catalogServer is a model server that has downloaded nothing.
func catalogServer(t *testing.T) string {
	t.Helper()
	python := os.Getenv("PTYE2E_PYTHON")
	if python == "" {
		return os.Getenv("PTYE2E_LEMONADE")
	}
	script, err := filepath.Abs(filepath.Join("..", "..", "..", "installer", "headless", "fake_model_server.py"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	portFile, pidFile := filepath.Join(dir, "port"), filepath.Join(dir, "pid")
	cmd := exec.Command(python, script, "--catalog", "--port", "0", "--port-file", portFile,
		"--pid-file", pidFile, "--log", filepath.Join(dir, "requests.jsonl"))
	cmd.Env = append(os.Environ(), "FAKE_LEMONADE_PULL_SECONDS=1", "PYTHONIOENCODING=utf-8")
	if err := cmd.Start(); err != nil {
		t.Fatalf("could not start the stand-in model server: %v", err)
	}
	t.Cleanup(func() {
		// A venv's python.exe starts the real one as a child: stop that too.
		if pid, err := strconv.Atoi(strings.TrimSpace(readOr(pidFile))); err == nil {
			if server, err := os.FindProcess(pid); err == nil {
				server.Kill()
			}
		}
		cmd.Process.Kill()
		cmd.Wait()
	})
	for deadline := time.Now().Add(30 * time.Second); time.Now().Before(deadline); time.Sleep(200 * time.Millisecond) {
		if port := strings.TrimSpace(readOr(portFile)); port != "" {
			return "http://127.0.0.1:" + port + "/api/v1"
		}
	}
	t.Fatal("the stand-in model server never wrote its port")
	return ""
}

func readOr(path string) string {
	raw, _ := os.ReadFile(path)
	return string(raw)
}

func newPC(t *testing.T, extraEnv ...string) pc {
	t.Helper()
	gaia, native := os.Getenv("PTYE2E_GAIA"), os.Getenv("PTYE2E_GAIACPP")
	if gaia == "" || native == "" || os.Getenv("PTYE2E_PYTHON")+os.Getenv("PTYE2E_LEMONADE") == "" {
		t.Skip("set PTYE2E_GAIA, PTYE2E_GAIACPP and PTYE2E_PYTHON (or PTYE2E_LEMONADE) to run first-run setup")
	}
	server := catalogServer(t)
	bin, home := t.TempDir(), tempDir(t)
	app := build(t, bin, "gaia-cli.exe", "./cmd/gaia", "computerusetest")
	// The app runs the gaia beside it.
	raw, err := os.ReadFile(gaia)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(bin, "gaia.exe"), raw, 0o700); err != nil {
		t.Fatal(err)
	}

	target := fmt.Sprintf("%s%d", computeruse.TestTargetPrefix, os.Getpid())
	t.Setenv(computeruse.TestTargetEnv, target)
	t.Cleanup(func() {
		if err := computeruse.DeleteTestEntry(); err != nil {
			t.Errorf("the throwaway entry %s was not removed: %v", target, err)
		}
	})
	realBefore := realEntry(t)
	t.Cleanup(func() {
		if after := realEntry(t); after != realBefore {
			t.Errorf("the real saved level changed:\nbefore: %s\nafter:  %s", realBefore, after)
		}
	})

	env := isolatedEnv(home, append([]string{
		"LEMONADE_BASE_URL=" + server,
		"GAIA_GAIACPP_PATH=" + native,
		computeruse.TestTargetEnv + "=" + target,
		"USERPROFILE=" + home,
		"HOME=" + home,
		"APPDATA=" + filepath.Join(home, "AppData", "Roaming"),
		"LOCALAPPDATA=" + filepath.Join(home, "AppData", "Local"),
		"HF_HOME=" + filepath.Join(home, ".cache", "huggingface"),
		"PYTHONUTF8=1",
	}, extraEnv...)...)
	return pc{app: app, home: home, env: lastWins(env)}
}

// lastWins keeps the last value given for each name: Windows keeps the first.
func lastWins(env []string) []string {
	at := map[string]int{}
	var out []string
	for _, kv := range env {
		name := strings.ToUpper(strings.SplitN(kv, "=", 2)[0])
		if i, ok := at[name]; ok {
			out[i] = kv
			continue
		}
		at[name] = len(out)
		out = append(out, kv)
	}
	return out
}

// fullModel is a chat model the stand-in server offers that computer use is offered on.
const fullModel = "gpt-oss 20B"

func wait(t *testing.T, term *Terminal, timeout time.Duration, texts ...string) string {
	t.Helper()
	found, err := term.WaitFor(timeout, texts...)
	if err != nil {
		t.Fatal(err)
	}
	// Let the screen settle before the next key.
	time.Sleep(1200 * time.Millisecond)
	return found
}

func press(t *testing.T, term *Terminal, keys string) {
	t.Helper()
	if err := term.Type(keys); err != nil {
		t.Fatal(err)
	}
	time.Sleep(400 * time.Millisecond)
}

const (
	inChat = "has read its instructions"
	// theStep is the computer-use step's title, alone on a first launch.
	theStep = "Computer use (optional)"
)

// pickAtFirstLaunch answers the launch checklist of a PC with no model yet
// the way a person does: p, this machine, fullModel. It reports whether the
// checklist asked, which it does not once the server has the model.
func pickAtFirstLaunch(t *testing.T, term *Terminal) bool {
	t.Helper()
	if wait(t, term, 3*time.Minute, "is not downloaded", inChat) == inChat {
		return false
	}
	press(t, term, "p")
	wait(t, term, time.Minute, "On this machine")
	time.Sleep(3 * time.Second)
	term.Enter()
	wait(t, term, time.Minute, "Local models")
	press(t, term, "gpt-oss 20")
	wait(t, term, time.Minute, "1 of 1")
	term.Enter()
	return true
}

// toReady takes a new home through the app's real setup, with the daemon it
// starts, to the Ready screen, with fullModel as the chat model.
func toReady(t *testing.T, term *Terminal) {
	t.Helper()
	if pickAtFirstLaunch(t, term) {
		// A person is offered the step on the way to chat; enter leaves it off.
		if wait(t, term, 3*time.Minute, theStep, inChat) == theStep {
			term.Enter()
			wait(t, term, 3*time.Minute, inChat)
		}
	}
	say(t, term, "/setup", "Choose your models")
	time.Sleep(2 * time.Second)
	picked := func() bool { return strings.Contains(term.Screen.Text(), "(•) "+fullModel) }
	for i := 0; i < 20 && !picked(); i++ {
		for _, row := range strings.Split(term.Screen.Text(), "\n") {
			if row = strings.TrimSpace(row); strings.HasPrefix(row, ">") && strings.Contains(row, fullModel) {
				press(t, term, " ")
			}
		}
		if !picked() {
			term.Down()
		}
	}
	if !picked() {
		t.Fatalf("%s could not be picked:\n%s", fullModel, term.Screen.Text())
	}
	term.Enter()
	wait(t, term, 5*time.Minute, "GAIA is ready.")
	if screen := term.Screen.Text(); !strings.Contains(screen, fullModel) {
		t.Fatalf("setup finished on another chat model:\n%s", screen)
	}
}

func TestFirstRunSetupOffersComputerUseAndOnlyATypedConfirmTurnsItOn(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	term, home := firstRun(t, "")
	toReady(t, term)
	off := func(when string) {
		t.Helper()
		if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
			t.Fatalf("%s: level %q, switch %v", when, level, on)
		}
	}

	wait(t, term, 30*time.Second, "Press c to choose a level")
	keep(t, term, "setup-1-ready-offers")
	off("at Ready")

	// The levels open and close without changing anything.
	press(t, term, "c")
	wait(t, term, 30*time.Second, "Only you can turn it on.")
	keep(t, term, "setup-2-levels")
	term.Esc()
	wait(t, term, 30*time.Second, "GAIA is ready.")
	off("after opening the levels and going back")

	// Picking a level explains it and waits; esc leaves it off.
	press(t, term, "c")
	wait(t, term, 30*time.Second, "Only you can turn it on.")
	term.Down()
	term.Enter()
	wait(t, term, 30*time.Second, "Type confirm and press enter to turn it on.")
	keep(t, term, "setup-3-asked")
	off("while the level is explained")
	term.Esc()
	wait(t, term, 30*time.Second, "Left as it is: Off.")
	off("after esc at the question")

	// Enter without the word, and a wrong word, turn nothing on.
	term.Enter()
	wait(t, term, 30*time.Second, "Type confirm and press enter to turn it on.")
	term.Enter()
	wait(t, term, 30*time.Second, "or press esc to leave it as it is.")
	off("after enter with nothing typed")
	press(t, term, "yes")
	term.Enter()
	time.Sleep(2 * time.Second)
	keep(t, term, "setup-4-wrong-word")
	off("after a wrong word")

	// The word turns it on.
	press(t, term, "confirm")
	term.Enter()
	wait(t, term, 30*time.Second, "Computer use is on: System settings.")
	keep(t, term, "setup-5-on")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.System || !on {
		t.Fatalf("after the typed confirmation: level %q, switch %v", level, on)
	}

	// Off again takes no confirmation.
	press(t, term, "c")
	wait(t, term, 30*time.Second, "Only you can turn it on.")
	term.Up()
	term.Enter()
	wait(t, term, 30*time.Second, "Computer use: Off.")
	keep(t, term, "setup-6-off-again")
	off("after choosing Off")
}

func TestFirstRunSetupWithTheControlAPISaysWhyItCannotBeTurnedOn(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	term, home := firstRun(t, "--control")
	toReady(t, term)
	wait(t, term, 30*time.Second, "computer use is off and can't be turned on here.")
	keep(t, term, "setup-7-control-api")
	screen := strings.Join(strings.Fields(term.Screen.Text()), " ")
	if !strings.Contains(screen, "control API (--control or --dev)") {
		t.Fatalf("the reason is not shown:\n%s", term.Screen.Text())
	}
	if strings.Contains(screen, "c computer use") {
		t.Fatalf("c is offered though nothing can be turned on:\n%s", term.Screen.Text())
	}
	// c does nothing, and enter starts chat with it off.
	press(t, term, "c")
	time.Sleep(time.Second)
	if strings.Contains(term.Screen.Text(), "Only you can turn it on.") {
		t.Fatalf("the levels opened:\n%s", term.Screen.Text())
	}
	term.Enter()
	wait(t, term, time.Minute, "Ask anything")
	keep(t, term, "setup-8-chat-after-enter")
	if level, on := savedLevel(t), switchOn(t, home); level != computeruse.Off || on {
		t.Fatalf("after enter at Ready: level %q, switch %v", level, on)
	}
}

// The first launch itself, without /setup: checklist, model picker, the step, chat.

func firstLaunchToTheStep(t *testing.T, p pc) *Terminal {
	t.Helper()
	term := p.start(t, "")
	if !pickAtFirstLaunch(t, term) {
		t.Fatal("the model server already has the model, so this launch picks none: set PTYE2E_PYTHON for a server of its own")
	}
	wait(t, term, 3*time.Minute, "Press c to choose a level")
	if screen := term.Screen.Text(); !strings.Contains(screen, theStep) || strings.Contains(screen, inChat) {
		t.Fatalf("the step is not what the first launch shows after the model is picked:\n%s", screen)
	}
	return term
}

func TestAFirstLaunchOffersComputerUseOnceAndEnterLeavesItOff(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	p := newPC(t)
	term := firstLaunchToTheStep(t, p)
	keep(t, term, "first-1-offer")
	if level, on := savedLevel(t), switchOn(t, p.home); level != computeruse.Off || on {
		t.Fatalf("at the step: level %q, switch %v", level, on)
	}
	if !p.seenOffer(t) {
		t.Fatal("the launch did not save that it showed the step")
	}
	term.Enter()
	wait(t, term, 3*time.Minute, inChat)
	keep(t, term, "first-2-chat-after-enter")
	if level, on := savedLevel(t), switchOn(t, p.home); level != computeruse.Off || on {
		t.Fatalf("after enter at the step: level %q, switch %v", level, on)
	}
	term.Close()

	// The next launch of the same home goes to chat without it.
	again := p.start(t, "")
	if found := wait(t, again, 3*time.Minute, inChat, theStep, "is not downloaded"); found != inChat {
		t.Fatalf("the second launch stopped at %q:\n%s", found, again.Screen.Text())
	}
	keep(t, again, "first-3-second-launch")
	if strings.Contains(again.Screen.Text(), theStep) {
		t.Fatalf("the second launch showed the step again:\n%s", again.Screen.Text())
	}
}

func TestAFirstLaunchTurnsComputerUseOnOnlyAfterTheTypedConfirm(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	p := newPC(t)
	term := firstLaunchToTheStep(t, p)
	off := func(when string) {
		t.Helper()
		if level, on := savedLevel(t), switchOn(t, p.home); level != computeruse.Off || on {
			t.Fatalf("%s: level %q, switch %v", when, level, on)
		}
	}

	// The levels open, and esc returns to the step with nothing changed.
	press(t, term, "c")
	wait(t, term, 30*time.Second, "Only you can turn it on.")
	keep(t, term, "first-4-levels")
	term.Esc()
	wait(t, term, 30*time.Second, "Press c to choose a level")
	off("after opening the levels and going back")

	press(t, term, "c")
	wait(t, term, 30*time.Second, "Only you can turn it on.")
	term.Down()
	term.Enter()
	wait(t, term, 30*time.Second, "Type confirm and press enter to turn it on.")
	keep(t, term, "first-5-asked")
	term.Enter()
	wait(t, term, 30*time.Second, "or press esc to leave it as it is.")
	press(t, term, "yes")
	term.Enter()
	time.Sleep(2 * time.Second)
	off("after enter alone and a wrong word")

	press(t, term, "confirm")
	term.Enter()
	wait(t, term, 30*time.Second, "Computer use is on: System settings.")
	keep(t, term, "first-6-on")
	if level, on := savedLevel(t), switchOn(t, p.home); level != computeruse.System || !on {
		t.Fatalf("after the typed confirmation: level %q, switch %v", level, on)
	}

	// Chat starts with it on, and says so.
	term.Enter()
	wait(t, term, 3*time.Minute, inChat)
	say(t, term, "/computer-use", "System settings")
	keep(t, term, "first-7-chat-with-it-on")
}

func TestAFirstLaunchWithTheControlAPIGoesToChatAndSaysWhyItIsOff(t *testing.T) {
	if testing.Short() {
		t.Skip("builds and runs the terminal app")
	}
	p := newPC(t)
	term := p.start(t, "--control")
	if !pickAtFirstLaunch(t, term) {
		t.Fatal("the model server already has the model, so this launch picks none: set PTYE2E_PYTHON for a server of its own")
	}
	// No key is pressed: the launch must not wait on the step.
	if found := wait(t, term, 3*time.Minute, inChat, "Press c to choose a level"); found != inChat {
		t.Fatalf("an unattended launch stopped at the step:\n%s", term.Screen.Text())
	}
	wait(t, term, 30*time.Second, "computer use is off and can't be turned on here.")
	keep(t, term, "first-8-control-api")
	if screen := strings.Join(strings.Fields(term.Screen.Text()), " "); !strings.Contains(screen, "control API (--control or --dev)") {
		t.Fatalf("the reason is not shown:\n%s", term.Screen.Text())
	}
	if level, on := savedLevel(t), switchOn(t, p.home); level != computeruse.Off || on {
		t.Fatalf("level %q, switch %v", level, on)
	}
	if p.seenOffer(t) {
		t.Error("a launch no person could answer used up the one showing")
	}
}
