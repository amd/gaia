// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package whatsnew is the Terminal UI's "Updated to vX.Y.Z" note: once, on
// the first start after an update to a final release, never for a release
// candidate, a dev build or a fresh install.
//
// It follows the Agent UI's rules (src/gaia/ui/whats_new.py) and shares its
// state file, <GAIA home>/whats_new.json ({"seen", "shown"}), so a release's
// note shows once across both apps. The lists are release_highlights.json, an
// identical copy of the Agent UI's that `util/release_versions.py --stamp`
// writes, embedded so the note needs neither the daemon nor the network.
package whatsnew

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

//go:embed release_highlights.json
var bundled []byte

const (
	// StateFile is the record both apps keep in GAIA's home folder.
	StateFile = "whats_new.json"
	// ReleasesURL lists every release's notes.
	ReleasesURL = "https://amd-gaia.ai/docs/releases"
	notesURL    = "https://amd-gaia.ai/docs/releases/v%s"

	// Past this many releases the note points at ReleasesURL instead.
	maxReleases = 3
	// One release gets more lines than each of several.
	itemsAlone = 5
	itemsEach  = 3
)

// Release is one final release's list, as the release notes' bold clauses.
type Release struct {
	Version string   `json:"version"`
	URL     string   `json:"url"`
	New     []string `json:"new"`
	Fixed   []string `json:"fixed"`
	More    int      `json:"more"`
}

// Note is what to show on this start.
type Note struct {
	Version string
	// Releases is every final after the last version run, up to this one,
	// newest first. Nil when ListErr is set.
	Releases []Release
	// Earlier counts the releases left out past maxReleases.
	Earlier int
	// ListErr says why the lists could not be read; the note then names the
	// update and links its notes, without a list.
	ListErr error
}

// Check reports whether the note is due on this start of version, recording
// it as shown before returning it, so a failure can skip it but never show it
// twice. home is GAIA's home folder. A build whose version is not a release
// (a dev build) is never due and leaves the record alone.
func Check(home, version string) (Note, bool, error) {
	return check(home, version, bundled)
}

func check(home, version string, list []byte) (Note, bool, error) {
	version = strings.TrimPrefix(strings.TrimSpace(version), "v")
	cur, ok := parse(version)
	if !ok {
		return Note{}, false, nil
	}
	if home == "" {
		return Note{}, false, errors.New("cannot find GAIA's home folder, so whether this start follows an update is unknown — set GAIA_HOME")
	}
	path := filepath.Join(home, StateFile)
	state, err := load(path)
	if err != nil {
		return Note{}, false, err
	}
	seen, _ := state["seen"].(string)
	if !due(state, cur, version) {
		if state == nil || seen != version {
			// Fresh install, a release candidate, or no newer version: remember this one.
			if err := save(path, map[string]any{"seen": version, "shown": state["shown"]}); err != nil {
				return Note{}, false, err
			}
		}
		return Note{}, false, nil
	}
	if err := save(path, map[string]any{"seen": version, "shown": version}); err != nil {
		return Note{}, false, err
	}
	note := Note{Version: version}
	note.Releases, note.Earlier, note.ListErr = releases(list, version, seen)
	return note, true, nil
}

func due(state map[string]any, cur version, current string) bool {
	if state == nil || !cur.final || state["shown"] == current {
		return false
	}
	seen, ok := state["seen"].(string)
	if !ok {
		return false
	}
	prev, ok := parse(seen)
	return ok && prev.less(cur)
}

// load reads the record; nil when there is none yet. A record that can't be
// read is an error, never a fresh start that would show a note twice.
func load(path string) (map[string]any, error) {
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read %s: %w", path, err)
	}
	var state map[string]any
	if err := json.Unmarshal(data, &state); err != nil || state == nil {
		return nil, fmt.Errorf("%s should hold a JSON object. Delete it and GAIA starts a new one", path)
	}
	return state, nil
}

func save(path string, state map[string]any) error {
	data, err := json.Marshal(state)
	if err != nil {
		return fmt.Errorf("cannot encode %s: %w", path, err)
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("cannot write %s: %w", path, err)
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".whats_new.")
	if err != nil {
		return fmt.Errorf("cannot write %s: %w", path, err)
	}
	defer os.Remove(tmp.Name())
	_, werr := tmp.Write(data)
	if cerr := tmp.Close(); werr == nil {
		werr = cerr
	}
	if werr != nil {
		return fmt.Errorf("cannot write %s: %w", path, werr)
	}
	if err := os.Rename(tmp.Name(), path); err != nil {
		return fmt.Errorf("cannot write %s: %w", path, err)
	}
	return nil
}

// releases is the lists of every final after seen up to current, newest
// first, at most maxReleases of them, and how many more were left out.
func releases(list []byte, current, seen string) ([]Release, int, error) {
	var raw struct {
		Releases *[]Release `json:"releases"`
		Release
	}
	if err := json.Unmarshal(list, &raw); err != nil {
		return nil, 0, fmt.Errorf("the What's new list built into this program can't be read: %w", err)
	}
	var all []Release
	switch {
	case raw.Releases != nil:
		all = *raw.Releases
	case raw.Version != "":
		all = []Release{raw.Release} // the one-release shape before the history was kept
	}
	cur, _ := parse(current)
	prev, _ := parse(seen)
	var listed []Release
	found := false
	for _, r := range all {
		found = found || r.Version == current
		v, ok := parse(r.Version)
		if ok && v.final && prev.less(v) && !cur.less(v) {
			listed = append(listed, r)
		}
	}
	if !found {
		return nil, 0, fmt.Errorf("the What's new list built into this program has no entry for GAIA %s; "+
			"run `python util/release_versions.py --stamp` before building", current)
	}
	sort.SliceStable(listed, func(i, j int) bool {
		a, _ := parse(listed[i].Version)
		b, _ := parse(listed[j].Version)
		return b.less(a)
	})
	if len(listed) > maxReleases {
		return listed[:maxReleases], len(listed) - maxReleases, nil
	}
	return listed, 0, nil
}

// Text is the note as the chat shows it: what this start updated to, a few
// lines from each release's notes, and where the full notes are.
func (n Note) Text() string {
	var b strings.Builder
	fmt.Fprintf(&b, "Updated to v%s", n.Version)
	switch len(n.Releases) {
	case 0:
	case 1:
		b.WriteString(" — here's what's new")
		for _, item := range n.Releases[0].items(itemsAlone) {
			b.WriteString("\n• " + item)
		}
	default:
		b.WriteString(" — here's what's new")
		for _, r := range n.Releases {
			fmt.Fprintf(&b, "\nv%s", r.Version)
			for _, item := range r.items(itemsEach) {
				b.WriteString("\n  • " + item)
			}
		}
	}
	if n.Earlier > 0 {
		what := "releases"
		if n.Earlier == 1 {
			what = "release"
		}
		fmt.Fprintf(&b, "\n…and %d earlier %s: %s", n.Earlier, what, ReleasesURL)
	}
	b.WriteString("\nFull notes: " + n.notes())
	return b.String()
}

func (n Note) notes() string {
	if len(n.Releases) > 0 && n.Releases[0].Version == n.Version && n.Releases[0].URL != "" {
		return n.Releases[0].URL
	}
	return fmt.Sprintf(notesURL, n.Version)
}

// items is up to limit of the release's lines, new ones first.
func (r Release) items(limit int) []string {
	out := make([]string, 0, limit)
	for _, item := range append(append([]string{}, r.New...), r.Fixed...) {
		if len(out) == limit {
			break
		}
		out = append(out, item)
	}
	return out
}

// version is a release as gaia.ui.whats_new reads one: its numbers, and
// whether it is a final. Python's "0.28.0rc1" and this program's
// "0.28.0-rc.1" are both candidates for 0.28.0.
type version struct {
	nums  []int
	final bool
}

var versionRE = regexp.MustCompile(`^v?(\d+(?:\.\d+)*)(.*)$`)

func parse(s string) (version, bool) {
	m := versionRE.FindStringSubmatch(strings.TrimSpace(s))
	if m == nil {
		return version{}, false
	}
	var v version
	for _, p := range strings.Split(m[1], ".") {
		n, err := strconv.Atoi(p)
		if err != nil {
			return version{}, false
		}
		v.nums = append(v.nums, n)
	}
	v.final = m[2] == ""
	return v, true
}

// less orders as Python compares (numbers, is_final) tuples: a candidate
// sorts before its final.
func (a version) less(b version) bool {
	for i := 0; i < len(a.nums) && i < len(b.nums); i++ {
		if a.nums[i] != b.nums[i] {
			return a.nums[i] < b.nums[i]
		}
	}
	if len(a.nums) != len(b.nums) {
		return len(a.nums) < len(b.nums)
	}
	return !a.final && b.final
}
