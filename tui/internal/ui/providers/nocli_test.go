// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package providers

import (
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// noCLIHome leaves no `gaia` beside the test binary, on PATH, in a venv or in
// ~/.gaia/bin, and no daemon record — a terminal-only install's cold state.
func noCLIHome(t *testing.T) {
	t.Helper()
	home := t.TempDir()
	t.Setenv("PATH", t.TempDir())
	t.Setenv("VIRTUAL_ENV", "")
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("GAIA_HOME", t.TempDir())
}

// #7694: a bare /model on an install with no `gaia` CLI opens the picker with
// every provider listed, through the real daemon call, and never tells the
// user to run a `gaia` command that isn't there.
func TestThePickerOpensWithoutTheGaiaCLI(t *testing.T) {
	resetStore()
	noCLIHome(t)
	origRestore, origCall := restoreKey, callDaemon
	t.Cleanup(func() { restoreKey, callDaemon = origRestore, origCall })
	restoreKey, callDaemon = realRestoreKey, daemon.Call

	srv := fakeLemonade(t, []lemonade.Model{{ID: "Gemma-4-E4B-it-GGUF", Downloaded: true}})
	m := New(srv, 120, 40)
	start := time.Now()
	msg := m.Init()()
	if elapsed := time.Since(start); elapsed > 20*time.Second {
		t.Fatalf("opening the picker took %s with no CLI to start", elapsed)
	}
	loaded, ok := msg.(loadedMsg)
	if !ok {
		t.Fatalf("Init returned %#v, want the provider read", msg)
	}
	if loaded.err != nil {
		t.Fatalf("the provider read failed: %v", loaded.err)
	}
	if loaded.restoreErr == nil {
		t.Fatal("a restore with no daemon and no CLI must still be reported")
	}
	next, _ := m.Update(loaded)
	view := ansi.Strip(next.(Model).View())
	for _, want := range []string{"Local", "this install doesn't include"} {
		if !strings.Contains(view, want) {
			t.Errorf("view is missing %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, "gaia daemon start") {
		t.Errorf("the picker sent a terminal-only user to a command they don't have:\n%s", view)
	}
}

// Only a missing CLI changes the wording: a daemon that would not start for
// another reason keeps its remedy.
func TestRestoreNoteKeepsTheStartRemedyWhenTheCLIExists(t *testing.T) {
	note, _ := restoreNote(fmt.Errorf("could not reach the GAIA daemon: %w", &daemon.StartError{Reason: "port bind failed"}))
	if !strings.Contains(note, "gaia daemon start") {
		t.Errorf("an installed daemon that failed lost its remedy: %q", note)
	}
	note, detail := restoreNote(fmt.Errorf("could not reach the GAIA daemon: %w", &daemon.StartError{Reason: "no gaia", NoCLI: true}))
	if strings.Contains(note, "gaia daemon start") || strings.Contains(note, "press r") {
		t.Errorf("no-CLI note offers a remedy that cannot work: %q", note)
	}
	if !strings.Contains(detail, "LEMONADE_<PROVIDER>_API_KEY") {
		t.Errorf("no-CLI detail should name the environment alternative: %q", detail)
	}
}

// Connecting with a key on a no-CLI install connects, and says plainly why the
// key was not kept.
func TestAKeyOnANoCLIInstallConnectsForTheSession(t *testing.T) {
	resetStore()
	store.rememberErr = fmt.Errorf("could not reach the GAIA daemon: %w", &daemon.StartError{Reason: "no gaia", NoCLI: true})
	srv := fakeLemonade(t, []lemonade.Model{{ID: "fireworks.glm-5p3-flash", Recipe: "cloud", Provider: "fireworks"}})
	view := ansi.Strip(connectFireworks(t, srv, "fw-key").View())
	if !strings.Contains(view, "this session only") || strings.Contains(view, "gaia daemon start") {
		t.Errorf("want a session-only note with no `gaia` remedy:\n%s", view)
	}
}

// The re-read after an action must not swap that action's note for the
// no-CLI key note, which the user saw when the picker opened.
func TestARereadKeepsTheNoteOnWhatJustHappened(t *testing.T) {
	noCLI := fmt.Errorf("could not reach the GAIA daemon: %w", &daemon.StartError{Reason: "no gaia", NoCLI: true})
	m := New("", 110, 40)
	next, _ := m.Update(loadedMsg{restoreErr: noCLI, started: time.Now()})
	m = next.(Model)
	if !strings.Contains(m.note, "background service") {
		t.Fatalf("first read note = %q", m.note)
	}
	m.note = "Removed DriveTest 0.6B and its download."
	next, _ = m.Update(loadedMsg{restoreErr: noCLI, started: time.Now()})
	if got := next.(Model).note; got != "Removed DriveTest 0.6B and its download." {
		t.Errorf("the re-read replaced the note with %q", got)
	}
}
