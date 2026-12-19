// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows && computerusetest

package ptye2e

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/computeruse"
)

// First-run setup needs the real `gaia` command and daemon, and a model server
// that has downloaded nothing. Name them to run these:
//
//	PTYE2E_GAIA      a gaia.exe that runs this checkout
//	PTYE2E_LEMONADE  installer/headless/fake_model_server.py --catalog, as http://host:port/api/v1
//	PTYE2E_GAIACPP   a built gaiacpp.exe, which setup's test chat runs
func firstRun(t *testing.T, extraArgs string, extraEnv ...string) (term *Terminal, home string) {
	t.Helper()
	gaia, server, native := os.Getenv("PTYE2E_GAIA"), os.Getenv("PTYE2E_LEMONADE"), os.Getenv("PTYE2E_GAIACPP")
	if gaia == "" || server == "" || native == "" {
		t.Skip("set PTYE2E_GAIA, PTYE2E_LEMONADE and PTYE2E_GAIACPP to run first-run setup")
	}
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
	env = lastWins(env)
	term, err = Start(fmt.Sprintf(`"%s" %s`, app, extraArgs), env, 120, 44)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { term.Close() })
	return term, home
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

// toReady takes a new home through the app's real setup, with the daemon it
// starts, to the Ready screen, with fullModel as the chat model.
func toReady(t *testing.T, term *Terminal) {
	t.Helper()
	const inChat = "has read its instructions"
	if wait(t, term, 3*time.Minute, "is not downloaded", inChat) != inChat {
		// A PC with no model yet: pick one, and the launch goes on to chat.
		press(t, term, "p")
		wait(t, term, time.Minute, "On this machine")
		time.Sleep(3 * time.Second)
		term.Enter()
		wait(t, term, time.Minute, "Local models")
		press(t, term, "gpt-oss 20")
		wait(t, term, time.Minute, "1 of 1")
		term.Enter()
		wait(t, term, 3*time.Minute, inChat)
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
