// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package sessionstore

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// sessionSuffixes are the files one session keeps. The lock is removed last.
// Messaging-adapter transcripts have only the sqlite files.
var sessionSuffixes = []string{".sqlite3-wal", ".sqlite3-shm", ".sqlite3", ".jsonl", ".json", ".lock"}

// removeFile is os.Remove; tests check the bytes were zeroed before it runs.
var removeFile = os.Remove

// Prune deletes every session in dir whose files are all older than days, and
// that no agent holds open. days <= 0 keeps everything. Each file is
// overwritten with zeros before it is removed. A session that cannot be
// checked or removed is kept going past; every failure is in the joined error.
func Prune(dir string, days int, now time.Time, held Held) (int, error) {
	if days <= 0 {
		return 0, nil
	}
	if held == nil {
		return 0, errors.New("sessionstore.Prune needs a Held func to tell open sessions from finished ones")
	}
	entries, err := os.ReadDir(dir)
	if errors.Is(err, os.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, fmt.Errorf("cannot list sessions in %s: %w", dir, err)
	}

	type session struct {
		files  []string
		newest time.Time
	}
	sessions := map[string]*session{}
	var errs []error
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		id, ok := sessionStem(e.Name())
		if !ok {
			continue
		}
		info, err := e.Info()
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			errs = append(errs, fmt.Errorf("cannot read %s: %w", filepath.Join(dir, e.Name()), err))
			sessions[id] = nil
			continue
		}
		s, seen := sessions[id]
		if seen && s == nil {
			continue
		}
		if !seen {
			s = &session{}
			sessions[id] = s
		}
		s.files = append(s.files, e.Name())
		if info.ModTime().After(s.newest) {
			s.newest = info.ModTime()
		}
	}

	ids := make([]string, 0, len(sessions))
	for id := range sessions {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	cutoff := now.Add(-time.Duration(days) * 24 * time.Hour)
	removed := 0
	for _, id := range ids {
		s := sessions[id]
		if s == nil || !s.newest.Before(cutoff) {
			continue
		}
		open, err := held(filepath.Join(dir, id+".lock"))
		if err != nil {
			errs = append(errs, fmt.Errorf("kept session %s: %w", id, err))
			continue
		}
		if open {
			continue
		}
		sort.Slice(s.files, func(i, j int) bool { return suffixRank(s.files[i]) < suffixRank(s.files[j]) })
		ok := true
		for _, name := range s.files {
			if err := shred(filepath.Join(dir, name)); err != nil {
				errs = append(errs, err)
				ok = false
			}
		}
		if ok {
			removed++
		}
	}
	return removed, errors.Join(errs...)
}

// sessionStem is the session id a file in the store belongs to.
func sessionStem(name string) (string, bool) {
	for _, suffix := range sessionSuffixes {
		if stem, ok := strings.CutSuffix(name, suffix); ok {
			return stem, ValidID(stem)
		}
	}
	return "", false
}

func suffixRank(name string) int {
	for i, suffix := range sessionSuffixes {
		if strings.HasSuffix(name, suffix) {
			return i
		}
	}
	return len(sessionSuffixes)
}

// shred overwrites path with zeros, syncs it, and removes it.
func shred(path string) error {
	f, err := os.OpenFile(path, os.O_WRONLY, 0) // #nosec G304 -- a session file in the store
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("cannot delete %s: %w", path, err)
	}
	info, err := f.Stat()
	if err == nil {
		_, err = io.CopyN(f, zeros{}, info.Size())
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return fmt.Errorf("cannot overwrite %s before deleting it: %w", path, err)
	}
	if err := removeFile(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("cannot delete %s: %w", path, err)
	}
	return nil
}

type zeros struct{}

func (zeros) Read(p []byte) (int, error) {
	clear(p)
	return len(p), nil
}
