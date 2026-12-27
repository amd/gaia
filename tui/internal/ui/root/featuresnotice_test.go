// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

const (
	lightNoticeNative = "GAIA is running in Light on this PC to save memory: memory, document search, image reading, " +
		"skills, picture creation, audio, email and helper agents are off. Type /features full to use everything, or /features to see the parts."
	lightNoticePython = "GAIA is running in Light on this PC to save memory: memory, document search, image reading, " +
		"skills, picture creation, audio and email are off. Type /features full to use everything, or /features to see the parts."
	noticeOpening = "GAIA is running in "
)

// startGaia launches the flagship as a start of the TUI does, on a PC with ram GB and config saved.
func startGaia(t *testing.T, program, ram, config string) (FlagshipModel, programFixture) {
	t.Helper()
	f := installPrograms(t, catalog.PythonAgentBinary, catalog.NativeAgentBinary)
	t.Setenv(catalog.HarnessRAMEnv, ram)
	if config != "" {
		saveFeatures(t, f.configPath, config)
	}
	m, _ := programSession(t, f, program)
	return relaunch(t, m), f
}

// relaunch starts the session's agent again through the gate.
func relaunch(t *testing.T, m FlagshipModel) FlagshipModel {
	t.Helper()
	updated, _ := m.beginPreflight(m.agent)
	return passGate(t, updated.(FlagshipModel))
}

func savedDoc(t *testing.T, path string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("config.json is not valid JSON: %v", err)
	}
	return doc
}

// An automatic Light PC that an earlier launch ran Full on is told once: the
// next launch, and the next start, say nothing.
func TestTheFeaturesNoticeIsShownOnce(t *testing.T) {
	m, f := startGaia(t, preflight.FlagshipAgentNative, "16", `{"default_model":"Gemma-4-E4B-it-GGUF","full_access":true,"harness_last_mode":"full","custom":{"a":[1,2]}}`)
	if got := strings.Count(transcript(m), lightNoticeNative); got != 1 {
		t.Fatalf("the notice is in the transcript %d times, want 1:\n%s", got, transcript(m))
	}
	want := map[string]any{
		"default_model":        "Gemma-4-E4B-it-GGUF",
		"full_access":          true,
		"harness_last_mode":    "light",
		"custom":               map[string]any{"a": []any{1.0, 2.0}},
		"features_notice_seen": true,
	}
	if doc := savedDoc(t, f.configPath); !reflect.DeepEqual(doc, want) {
		t.Errorf("config.json = %v, want %v", doc, want)
	}
	// A relaunch in the same run adds no second notice.
	if m = relaunch(t, m); strings.Contains(transcript(m), noticeOpening) {
		t.Errorf("a relaunch showed the notice again:\n%s", transcript(m))
	}
	// The next start of GAIA reads the saved key.
	again, _ := programSession(t, f, preflight.FlagshipAgentNative)
	if again = relaunch(t, again); strings.Contains(transcript(again), noticeOpening) {
		t.Errorf("the next start showed the notice again:\n%s", transcript(again))
	}
}

func TestTheFeaturesNoticeNamesThePythonAgentsParts(t *testing.T) {
	m, _ := startGaia(t, preflight.FlagshipAgentPython, "16", `{"harness_last_mode":"full"}`)
	if got := strings.Count(transcript(m), lightNoticePython); got != 1 {
		t.Fatalf("the notice is in the transcript %d times, want 1:\n%s", got, transcript(m))
	}
}

// No notice when it was seen, when GAIA runs Full, or when a mode was chosen.
// A launch records the mode it runs; a first launch below Full also counts as
// told. Nothing else is written.
func TestTheFeaturesNoticeIsNotShownWhenItDoesNotApply(t *testing.T) {
	for name, c := range map[string]struct{ ram, config, after string }{
		"seen":   {"16", `{"features_notice_seen":true}`, `{"features_notice_seen":true,"harness_last_mode":"light"}`},
		"full":   {"64", `{"last_model":"Qwen4-35B-A3B-GGUF"}`, `{"last_model":"Qwen4-35B-A3B-GGUF","harness_last_mode":"full"}`},
		"chosen": {"16", `{"harness_mode":"light"}`, `{"features_notice_seen":true,"harness_last_mode":"light","harness_mode":"light"}`},
		"none":   {"64", ``, `{"features_notice_seen":true,"harness_last_mode":"balanced"}`},
	} {
		m, f := startGaia(t, preflight.FlagshipAgentNative, c.ram, c.config)
		if strings.Contains(transcript(m), noticeOpening) {
			t.Errorf("%s: the notice was shown:\n%s", name, transcript(m))
		}
		var want map[string]any
		if err := json.Unmarshal([]byte(c.after), &want); err != nil {
			t.Fatal(err)
		}
		if doc := savedDoc(t, f.configPath); !reflect.DeepEqual(doc, want) {
			t.Errorf("%s: config.json = %v, want %v", name, doc, want)
		}
	}
}

// A notice that cannot be saved as shown is still shown, the log says why, and
// the next start shows it again. Both saves fail: config.json cannot be written.
func TestTheFeaturesNoticeShowsEvenWhenItCannotBeSaved(t *testing.T) {
	origRecord, origMark := recordHarnessLaunch, markFeaturesNoticeSeen
	t.Cleanup(func() { recordHarnessLaunch, markFeaturesNoticeSeen = origRecord, origMark })
	recordHarnessLaunch = func(catalog.HarnessSetup) error {
		return errors.New("config.json: disk is full")
	}
	markFeaturesNoticeSeen = func() error { return errors.New("config.json: disk is full") }

	m, f := startGaia(t, preflight.FlagshipAgentNative, "16", `{"harness_last_mode":"full"}`)
	if got := strings.Count(transcript(m), lightNoticeNative); got != 1 {
		t.Fatalf("the notice is in the transcript %d times, want 1:\n%s", got, transcript(m))
	}
	control.CloseLog()
	logPath, _ := control.LogPath()
	logged, _ := os.ReadFile(logPath)
	if !strings.Contains(string(logged), "config.json: disk is full") {
		t.Errorf("the failed save is not in the TUI log:\n%s", logged)
	}
	// Neither the launch record nor "seen" could be saved, so nothing says the
	// user was told.
	if doc := savedDoc(t, f.configPath); !reflect.DeepEqual(doc, map[string]any{"harness_last_mode": "full"}) {
		t.Errorf("config.json = %v, want only the saved full", doc)
	}
	if m = relaunch(t, m); strings.Contains(transcript(m), noticeOpening) {
		t.Errorf("a relaunch in the same run repeated the notice:\n%s", transcript(m))
	}
	again, _ := programSession(t, f, preflight.FlagshipAgentNative)
	if again = relaunch(t, again); strings.Count(transcript(again), lightNoticeNative) != 1 {
		t.Errorf("the next start did not show the notice once:\n%s", transcript(again))
	}
}

// The two ways the notice can fail are said in the transcript, not only in the
// log (#9639): the user sees what went wrong and what to do next.

func TestAFailedSaveOfTheFeaturesNoticeIsSaidInTheTranscript(t *testing.T) {
	orig := markFeaturesNoticeSeen
	t.Cleanup(func() { markFeaturesNoticeSeen = orig })
	markFeaturesNoticeSeen = func() error { return errors.New("config.json: disk is full") }

	// An earlier launch ran Full, so the drop to Light is told (#9638); a first
	// launch has nothing earlier to have dropped from.
	m, _ := startGaia(t, preflight.FlagshipAgentNative, "16", `{"harness_last_mode":"full"}`)
	shown := transcript(m)
	if !strings.Contains(shown, lightNoticeNative) {
		t.Fatalf("the notice is not in the transcript:\n%s", shown)
	}
	if !strings.Contains(shown, "GAIA couldn't save that you've seen this, so it will show again next start: config.json: disk is full.") {
		t.Errorf("the failed save is not said in the transcript:\n%s", shown)
	}
	if !strings.Contains(shown, "Check that ~/.gaia/config.json is writable.") {
		t.Errorf("the transcript does not say what to check:\n%s", shown)
	}
}

// The launch record is kept for a later drop to be told against, so a failure
// to save it is said too, and not only when the notice is due (#9639).

func TestAFailedSaveOfTheLaunchRecordIsSaidInTheTranscript(t *testing.T) {
	orig := recordHarnessLaunch
	t.Cleanup(func() { recordHarnessLaunch = orig })
	recordHarnessLaunch = func(catalog.HarnessSetup) error { return errors.New("config.json: disk is full") }

	// No drop to tell about here: the record is the only thing that goes wrong.
	m, _ := startGaia(t, preflight.FlagshipAgentNative, "16", `{}`)
	shown := transcript(m)
	if strings.Contains(shown, noticeOpening) {
		t.Errorf("the notice was shown with nothing earlier to have dropped from:\n%s", shown)
	}
	if !strings.Contains(shown, "GAIA couldn't save which Features mode this start ran, so a later change may not be announced: config.json: disk is full.") {
		t.Errorf("the failed save is not said in the transcript:\n%s", shown)
	}
	if !strings.Contains(shown, "Check that ~/.gaia/config.json is writable.") {
		t.Errorf("the transcript does not say what to check:\n%s", shown)
	}
}

func TestAFailedSaveOfTheLaunchRecordIsSaidBesideTheNotice(t *testing.T) {
	orig := recordHarnessLaunch
	t.Cleanup(func() { recordHarnessLaunch = orig })
	recordHarnessLaunch = func(catalog.HarnessSetup) error { return errors.New("config.json: disk is full") }

	// With a drop to tell about, both the notice and the failed save are said.
	m, _ := startGaia(t, preflight.FlagshipAgentNative, "16", `{"harness_last_mode":"full"}`)
	shown := transcript(m)
	if !strings.Contains(shown, lightNoticeNative) {
		t.Errorf("the notice is not in the transcript:\n%s", shown)
	}
	if !strings.Contains(shown, "GAIA couldn't save which Features mode this start ran, so a later change may not be announced: config.json: disk is full.") {
		t.Errorf("the failed save is not said in the transcript:\n%s", shown)
	}
}

func TestAFeaturesNoticeThatCannotBeCheckedIsSaidInTheTranscript(t *testing.T) {
	// The check itself fails while the config is otherwise readable, which is the
	// path #9639 is about. (A config.json that is not JSON is stopped earlier, by
	// the switch to gaia, and said there.)
	orig := featuresNoticeDue
	t.Cleanup(func() { featuresNoticeDue = orig })
	featuresNoticeDue = func(string, bool) (catalog.HarnessSetup, bool, error) {
		return catalog.HarnessSetup{}, false, errors.New("cannot read ~/.gaia/config.json: permission denied")
	}

	m, _ := startGaia(t, preflight.FlagshipAgentNative, "16", `{}`)
	shown := transcript(m)
	if strings.Contains(shown, noticeOpening) {
		t.Errorf("the notice was shown although it could not be checked:\n%s", shown)
	}
	if !strings.Contains(shown, "GAIA couldn't check your Features setting: cannot read ~/.gaia/config.json: permission denied. Open /features to see what's on.") {
		t.Errorf("the failed check is not said in the transcript:\n%s", shown)
	}
}
