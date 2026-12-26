// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package sessionstore

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

const (
	oldID   = "0123456789abcdef0123456789abcdef"
	newID   = "fedcba9876543210fedcba9876543210"
	heldID  = "aaaaaaaabbbbbbbbccccccccdddddddd"
	adapter = "11112222333344445555666677778888"
)

var agentFiles = []string{".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".json", ".jsonl", ".lock"}

// plant writes each file for id with content, all modified at mtime.
func plant(t *testing.T, dir, id string, mtime time.Time, suffixes ...string) {
	t.Helper()
	for _, s := range suffixes {
		path := filepath.Join(dir, id+s)
		if err := os.WriteFile(path, []byte("secret chat "+id+s), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(path, mtime, mtime); err != nil {
			t.Fatal(err)
		}
	}
}

func listDir(t *testing.T, dir string) string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	sort.Strings(names)
	return strings.Join(names, ",")
}

// zeroCheck makes every removal first confirm the file holds only zeros.
func zeroCheck(t *testing.T) *[]string {
	t.Helper()
	var shredded []string
	orig := removeFile
	removeFile = func(path string) error {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Errorf("read %s before removing it: %v", path, err)
		}
		if len(raw) == 0 || !bytes.Equal(raw, make([]byte, len(raw))) {
			t.Errorf("%s was removed without being zeroed: %q", path, raw)
		}
		shredded = append(shredded, filepath.Base(path))
		return orig(path)
	}
	t.Cleanup(func() { removeFile = orig })
	return &shredded
}

func TestPruneRemovesOnlyOldFinishedSessions(t *testing.T) {
	dir := t.TempDir()
	now := epoch
	old := now.Add(-40 * 24 * time.Hour)
	plant(t, dir, oldID, old, agentFiles...)
	plant(t, dir, adapter, old, ".sqlite3", ".sqlite3-wal", ".sqlite3-shm")
	plant(t, dir, newID, now.Add(-time.Hour), agentFiles...)
	plant(t, dir, heldID, old, agentFiles...)
	// Foreign files: a stem that is not an id, and an id with a suffix the store does not keep.
	plant(t, dir, "notes", old, ".json", ".sqlite3")
	plant(t, dir, oldID, old, ".txt")
	shredded := zeroCheck(t)

	n, err := Prune(dir, 30, now, heldIDs(heldID))
	if err != nil || n != 2 {
		t.Fatalf("removed %d, %v", n, err)
	}
	if len(*shredded) != 9 {
		t.Errorf("shredded %v", *shredded)
	}
	if last := (*shredded)[5]; last != oldID+".lock" {
		t.Errorf("the lock was not removed last: %v", *shredded)
	}
	var want []string
	for _, s := range agentFiles {
		want = append(want, newID+s, heldID+s)
	}
	want = append(want, "notes.json", "notes.sqlite3", oldID+".txt")
	sort.Strings(want)
	if got := listDir(t, dir); got != strings.Join(want, ",") {
		t.Fatalf("left\n%s\nwant\n%s", got, strings.Join(want, ","))
	}
	raw, _ := os.ReadFile(filepath.Join(dir, newID+".jsonl"))
	if string(raw) != "secret chat "+newID+".jsonl" {
		t.Errorf("a kept session's file changed: %q", raw)
	}
}

// One recent file keeps the whole session: the newest mtime decides.
func TestPruneKeepsASessionWithOneRecentFile(t *testing.T) {
	dir := t.TempDir()
	plant(t, dir, oldID, epoch.Add(-40*24*time.Hour), agentFiles...)
	plant(t, dir, oldID, epoch.Add(-time.Hour), ".sqlite3-wal")
	if n, err := Prune(dir, 30, epoch, noneHeld); err != nil || n != 0 {
		t.Fatalf("removed %d, %v", n, err)
	}
	if got := len(strings.Split(listDir(t, dir), ",")); got != len(agentFiles) {
		t.Fatalf("left %s", listDir(t, dir))
	}
}

func TestPruneWithZeroDaysKeepsEverything(t *testing.T) {
	dir := t.TempDir()
	plant(t, dir, oldID, epoch.AddDate(-5, 0, 0), agentFiles...)
	for _, days := range []int{0, -1} {
		if n, err := Prune(dir, days, epoch, nil); err != nil || n != 0 {
			t.Fatalf("days %d: removed %d, %v", days, n, err)
		}
	}
	if got := len(strings.Split(listDir(t, dir), ",")); got != len(agentFiles) {
		t.Fatalf("left %s", listDir(t, dir))
	}
}

func TestPruneOfAMissingDirRemovesNothing(t *testing.T) {
	if n, err := Prune(filepath.Join(t.TempDir(), "none"), 30, epoch, noneHeld); err != nil || n != 0 {
		t.Fatalf("removed %d, %v", n, err)
	}
}

// A lock that cannot be tested keeps the session and is reported; the rest are pruned.
func TestPruneReportsALockItCannotTestAndGoesOn(t *testing.T) {
	dir := t.TempDir()
	old := epoch.Add(-40 * 24 * time.Hour)
	plant(t, dir, oldID, old, agentFiles...)
	plant(t, dir, heldID, old, agentFiles...)
	held := func(lock string) (bool, error) {
		if filepath.Base(lock) == heldID+".lock" {
			return false, errors.New("access denied")
		}
		return false, nil
	}
	n, err := Prune(dir, 30, epoch, held)
	if n != 1 || err == nil || !strings.Contains(err.Error(), heldID) || !strings.Contains(err.Error(), "access denied") {
		t.Fatalf("removed %d, %v", n, err)
	}
	if _, err := os.Stat(filepath.Join(dir, heldID+".sqlite3")); err != nil {
		t.Fatalf("the untestable session was removed: %v", err)
	}
}

// A file that cannot be removed is named in the error, and the other sessions still go.
func TestPruneNamesAFileItCannotRemove(t *testing.T) {
	dir := t.TempDir()
	old := epoch.Add(-40 * 24 * time.Hour)
	plant(t, dir, oldID, old, agentFiles...)
	plant(t, dir, adapter, old, ".sqlite3")
	stuck := filepath.Join(dir, oldID+".jsonl")
	orig := removeFile
	removeFile = func(path string) error {
		if path == stuck {
			return errors.New("in use")
		}
		return orig(path)
	}
	t.Cleanup(func() { removeFile = orig })
	n, err := Prune(dir, 30, epoch, noneHeld)
	if n != 1 || err == nil || !strings.Contains(err.Error(), stuck) || !strings.Contains(err.Error(), "in use") {
		t.Fatalf("removed %d, %v", n, err)
	}
	if _, err := os.Stat(filepath.Join(dir, adapter+".sqlite3")); !os.IsNotExist(err) {
		t.Fatalf("the other session was kept: %v", err)
	}
}
