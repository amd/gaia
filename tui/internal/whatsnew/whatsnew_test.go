// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package whatsnew

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func entry(version string, items ...string) Release {
	return Release{Version: version, URL: "https://amd-gaia.ai/docs/releases/v" + version, New: items}
}

func listOf(t *testing.T, rs ...Release) []byte {
	t.Helper()
	data, err := json.Marshal(map[string]any{"releases": rs})
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func readState(t *testing.T, home string) map[string]any {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(home, StateFile))
	if err != nil {
		t.Fatal(err)
	}
	var state map[string]any
	if err := json.Unmarshal(data, &state); err != nil {
		t.Fatal(err)
	}
	return state
}

func writeState(t *testing.T, home, body string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(home, StateFile), []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

// start is one TUI start on version with list bundled.
func start(t *testing.T, home, version string, list []byte) (Note, bool) {
	t.Helper()
	note, due, err := check(home, version, list)
	if err != nil {
		t.Fatalf("check(%s): %v", version, err)
	}
	return note, due
}

func TestAFreshInstallShowsNothingAndRemembersTheVersion(t *testing.T) {
	home := t.TempDir()
	list := listOf(t, entry("0.28.0", "A"))
	if _, due := start(t, home, "0.28.0", list); due {
		t.Fatal("a fresh install showed the note")
	}
	if got := readState(t, home)["seen"]; got != "0.28.0" {
		t.Fatalf("seen = %v, want 0.28.0", got)
	}
	if _, due := start(t, home, "0.28.0", list); due {
		t.Fatal("the second start of a fresh install showed the note")
	}
}

func TestAnUpdateToAFinalShowsOnce(t *testing.T) {
	home := t.TempDir()
	start(t, home, "0.27.1", listOf(t, entry("0.27.1", "old")))
	list := listOf(t, entry("0.28.0", "A", "B"), entry("0.27.1", "old"))

	note, due := start(t, home, "0.28.0", list)
	if !due {
		t.Fatal("the first start after the update showed nothing")
	}
	if len(note.Releases) != 1 || note.Releases[0].Version != "0.28.0" || note.Earlier != 0 {
		t.Fatalf("listed %+v (earlier %d), want only 0.28.0", note.Releases, note.Earlier)
	}
	if state := readState(t, home); state["shown"] != "0.28.0" || state["seen"] != "0.28.0" {
		t.Fatalf("the note was not recorded as shown before it shows: %v", state)
	}
	if _, due := start(t, home, "0.28.0", list); due {
		t.Fatal("the note showed twice")
	}
}

func TestTheNoteReadsAsOneCompactBlock(t *testing.T) {
	note := Note{Version: "0.28.0", Releases: []Release{{
		Version: "0.28.0", URL: "https://amd-gaia.ai/docs/releases/v0.28.0",
		New: []string{"A", "B", "C", "D"}, Fixed: []string{"x", "y", "z"},
	}}}
	want := "Updated to v0.28.0 — here's what's new\n• A\n• B\n• C\n• D\n• x\n" +
		"Full notes: https://amd-gaia.ai/docs/releases/v0.28.0"
	if got := note.Text(); got != want {
		t.Fatalf("Text() =\n%s\nwant\n%s", got, want)
	}
}

func TestReleaseCandidatesAndDevBuildsShowNothing(t *testing.T) {
	for _, current := range []string{"0.28.0-rc.2", "0.28.0rc2", "0.28.0.dev0"} {
		t.Run(current, func(t *testing.T) {
			home := t.TempDir()
			list := listOf(t, entry("0.28.0", "A"))
			start(t, home, "0.27.1", list)
			if _, due := start(t, home, current, list); due {
				t.Fatalf("%s showed the note", current)
			}
		})
	}
	t.Run("dev", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.27.1", "shown": null}`)
		if _, due := start(t, home, "dev", nil); due {
			t.Fatal("a dev build showed the note")
		}
		if got := readState(t, home)["seen"]; got != "0.27.1" {
			t.Fatalf("a dev build rewrote the shared record: seen = %v", got)
		}
	})
}

func TestAReleaseCandidateThenItsFinalShowsTheFinals(t *testing.T) {
	home := t.TempDir()
	list := listOf(t, entry("0.28.0", "A"), entry("0.27.1", "old"))
	start(t, home, "0.27.1", list)
	start(t, home, "0.28.0-rc.1", list)
	note, due := start(t, home, "0.28.0", list)
	if !due || len(note.Releases) != 1 || note.Releases[0].Version != "0.28.0" {
		t.Fatalf("due=%v releases=%+v, want the final's list", due, note.Releases)
	}
}

func TestGoingBackToAnOlderVersionShowsNothing(t *testing.T) {
	home := t.TempDir()
	list := listOf(t, entry("0.28.0", "A"), entry("0.27.1", "old"))
	start(t, home, "0.27.1", list)
	start(t, home, "0.28.0", list)
	if _, due := start(t, home, "0.27.1", list); due {
		t.Fatal("a downgrade showed a note")
	}
	if _, due := start(t, home, "0.28.0", list); due {
		t.Fatal("coming back to a version already shown showed it again")
	}
}

// The Agent UI writes the same record (src/gaia/ui/whats_new.py), with
// Python's version spellings; whichever app starts first shows the note.
func TestTheRecordIsSharedWithTheAgentUI(t *testing.T) {
	list := listOf(t, entry("0.28.0", "A"), entry("0.27.1", "old"))

	t.Run("the Agent UI showed it first", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.28.0", "shown": "0.28.0"}`)
		if _, due := start(t, home, "0.28.0", list); due {
			t.Fatal("the TUI showed a note the Agent UI already showed")
		}
	})
	t.Run("the Agent UI ran an older core since", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.27.1", "shown": "0.28.0"}`)
		if _, due := start(t, home, "0.28.0", list); due {
			t.Fatal("the TUI showed a note already shown")
		}
	})
	t.Run("the Agent UI last ran a Python release candidate", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.28.0rc3", "shown": "0.27.1"}`)
		if _, due := start(t, home, "0.28.0", list); !due {
			t.Fatal("the final after a Python RC showed nothing")
		}
	})
	t.Run("the TUI records it in the Agent UI's form", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.27.1", "shown": null}`)
		start(t, home, "v0.28.0", list)
		state := readState(t, home)
		if state["seen"] != "0.28.0" || state["shown"] != "0.28.0" {
			t.Fatalf("recorded %v, want seen and shown 0.28.0 (no leading v)", state)
		}
	})
	t.Run("the Agent UI's fresh-install record", func(t *testing.T) {
		home := t.TempDir()
		writeState(t, home, `{"seen": "0.28.0", "shown": null}`)
		if _, due := start(t, home, "0.28.0", list); due {
			t.Fatal("the TUI showed a note on the version the Agent UI was installed at")
		}
	})
}

func TestABrokenRecordIsAnErrorNotAFreshStart(t *testing.T) {
	for _, body := range []string{"{not json", "[]", "null"} {
		home := t.TempDir()
		writeState(t, home, body)
		if _, due, err := check(home, "0.28.0", listOf(t, entry("0.28.0", "A"))); err == nil || due {
			t.Fatalf("%q: due=%v err=%v, want an error", body, due, err)
		}
		if got, _ := os.ReadFile(filepath.Join(home, StateFile)); string(got) != body {
			t.Fatalf("%q: the broken record was overwritten with %q", body, got)
		}
	}
}

func TestUnreadableHighlightsStillNameTheUpdate(t *testing.T) {
	for name, list := range map[string][]byte{
		"not JSON":             []byte("{oops"),
		"no entry for this":    listOf(t, entry("0.27.9", "A")),
		"empty":                []byte(`{"releases": []}`),
		"missing in the build": nil,
	} {
		t.Run(name, func(t *testing.T) {
			home := t.TempDir()
			writeState(t, home, `{"seen": "0.27.1", "shown": null}`)
			note, due := start(t, home, "0.28.0", list)
			if !due {
				t.Fatal("the update was not noted")
			}
			if note.ListErr == nil || note.Releases != nil {
				t.Fatalf("ListErr=%v Releases=%+v, want an error and no list", note.ListErr, note.Releases)
			}
			want := "Updated to v0.28.0\nFull notes: https://amd-gaia.ai/docs/releases/v0.28.0"
			if got := note.Text(); got != want {
				t.Fatalf("Text() =\n%s\nwant\n%s", got, want)
			}
			if _, due := start(t, home, "0.28.0", list); due {
				t.Fatal("the note showed twice")
			}
		})
	}
}

func TestASkippedReleaseIsListedTooNewestFirst(t *testing.T) {
	home := t.TempDir()
	writeState(t, home, `{"seen": "0.27.0", "shown": "0.27.0"}`)
	list := listOf(t,
		entry("0.27.1", "c"), entry("0.28.0", "a1", "a2", "a3", "a4"), entry("0.27.2", "b"), entry("0.27.0", "old"))
	note, due := start(t, home, "0.28.0", list)
	if !due {
		t.Fatal("nothing shown")
	}
	want := "Updated to v0.28.0 — here's what's new\n" +
		"v0.28.0\n  • a1\n  • a2\n  • a3\n" +
		"v0.27.2\n  • b\n" +
		"v0.27.1\n  • c\n" +
		"Full notes: https://amd-gaia.ai/docs/releases/v0.28.0"
	if got := note.Text(); got != want {
		t.Fatalf("Text() =\n%s\nwant\n%s", got, want)
	}
}

func TestManySkippedReleasesAreCappedWithALinkToTheRest(t *testing.T) {
	var rs []Release
	for minor := 22; minor <= 28; minor++ {
		rs = append(rs, entry(fmt.Sprintf("0.%d.0", minor), "x"))
	}
	home := t.TempDir()
	writeState(t, home, `{"seen": "0.22.0", "shown": "0.22.0"}`)
	note, _ := start(t, home, "0.28.0", listOf(t, rs...))
	if len(note.Releases) != maxReleases || note.Earlier != 3 {
		t.Fatalf("listed %d releases with %d earlier, want %d and 3", len(note.Releases), note.Earlier, maxReleases)
	}
	if got := note.Releases[len(note.Releases)-1].Version; got != "0.26.0" {
		t.Fatalf("the oldest listed is %s, want 0.26.0", got)
	}
	if !strings.Contains(note.Text(), "\n…and 3 earlier releases: "+ReleasesURL+"\n") {
		t.Fatalf("no link to the rest:\n%s", note.Text())
	}
}

func TestReleaseCandidatesAndNewerReleasesAreNeverListed(t *testing.T) {
	home := t.TempDir()
	writeState(t, home, `{"seen": "0.27.1", "shown": null}`)
	list := listOf(t, entry("0.29.0", "future"), entry("0.28.0", "a"), entry("0.28.0rc2", "rc"), entry("0.27.2", "b"))
	note, _ := start(t, home, "0.28.0", list)
	var got []string
	for _, r := range note.Releases {
		got = append(got, r.Version)
	}
	if strings.Join(got, ",") != "0.28.0,0.27.2" {
		t.Fatalf("listed %v, want 0.28.0 and 0.27.2", got)
	}
}

func TestTheOneReleaseFileFromBeforeTheHistoryStillReads(t *testing.T) {
	home := t.TempDir()
	writeState(t, home, `{"seen": "0.27.1"}`)
	old := []byte(`{"version": "0.28.0", "url": "u", "new": ["A"], "fixed": ["x"], "more": 2}`)
	note, _ := start(t, home, "0.28.0", old)
	if note.ListErr != nil || len(note.Releases) != 1 || note.Releases[0].Fixed[0] != "x" {
		t.Fatalf("the old shape did not read: %+v %v", note.Releases, note.ListErr)
	}
}

func TestTheBuiltInListParses(t *testing.T) {
	var data struct {
		Releases []Release `json:"releases"`
	}
	if err := json.Unmarshal(bundled, &data); err != nil {
		t.Fatalf("release_highlights.json: %v", err)
	}
	if len(data.Releases) == 0 || data.Releases[0].Version == "" || data.Releases[0].URL == "" {
		t.Fatalf("release_highlights.json lists no release: %+v", data.Releases)
	}
	for _, r := range data.Releases {
		if !strings.HasPrefix(r.URL, "https://amd-gaia.ai/docs/") {
			t.Errorf("%s links %s; amd-gaia.ai docs links keep the /docs/ prefix", r.Version, r.URL)
		}
	}
}

// The Agent UI's copy is the source; util/release_versions.py --stamp writes
// both, and lint fails when they differ. This catches a hand edit of one.
func TestTheBuiltInListMatchesTheAgentUIs(t *testing.T) {
	agentUI, err := os.ReadFile(filepath.Join("..", "..", "..", "src", "gaia", "ui", "release_highlights.json"))
	if err != nil {
		t.Skipf("the Agent UI's list is not in this checkout: %v", err)
	}
	norm := func(b []byte) string { return strings.ReplaceAll(string(b), "\r\n", "\n") }
	if norm(agentUI) != norm(bundled) {
		t.Fatal("tui/internal/whatsnew/release_highlights.json differs from src/gaia/ui/release_highlights.json; " +
			"run `python util/release_versions.py --stamp`")
	}
}

func TestNoHomeFolderIsAnError(t *testing.T) {
	if _, due, err := check("", "0.28.0", nil); err == nil || due {
		t.Fatalf("due=%v err=%v, want an error", due, err)
	}
}
