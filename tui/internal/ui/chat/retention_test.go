// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const (
	staleChat    = "0123456789abcdef0123456789abcdef"
	freshChat    = "fedcba9876543210fedcba9876543210"
	heldChat     = "aaaaaaaabbbbbbbbccccccccdddddddd"
	retentionNow = "2026-12-07T12:00:00Z"
)

// retentionStore points /retention at a temp history dir holding a stale, a
// fresh and an open session, and returns the dir.
func retentionStore(t *testing.T) string {
	t.Helper()
	now, _ := time.Parse(time.RFC3339, retentionNow)
	dir := t.TempDir()
	for id, age := range map[string]time.Duration{staleChat: 40 * 24 * time.Hour, freshChat: time.Hour, heldChat: 400 * 24 * time.Hour} {
		for _, s := range []string{".sqlite3", ".json", ".jsonl", ".lock"} {
			path := filepath.Join(dir, id+s)
			if err := os.WriteFile(path, []byte("chat"), 0o600); err != nil {
				t.Fatal(err)
			}
			mtime := now.Add(-age)
			if err := os.Chtimes(path, mtime, mtime); err != nil {
				t.Fatal(err)
			}
		}
	}
	orig := retentionDeps
	retentionDeps.dir = func() (string, error) { return dir, nil }
	retentionDeps.held = func(lock string) (bool, error) { return filepath.Base(lock) == heldChat+".lock", nil }
	retentionDeps.now = func() time.Time { return now }
	t.Cleanup(func() { retentionDeps = orig })
	return dir
}

func kept(t *testing.T, dir, id string) bool {
	t.Helper()
	_, err := os.Stat(filepath.Join(dir, id+".sqlite3"))
	return err == nil
}

func savedRetention(t *testing.T, path string) any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc["chat_retention_days"]
}

func runRetention(t *testing.T, query string) string {
	t.Helper()
	m := hostedGaiaModel(t)
	before := len(m.messages)
	updated, cmd := m.submit(query)
	if cmd != nil {
		t.Errorf("%s returned a command", query)
	}
	var lines []string
	for _, msg := range updated.(ChatModel).messages[before:] {
		if msg.Role == RoleUser {
			t.Fatalf("%q was posted as a chat message", query)
		}
		lines = append(lines, msg.Content)
	}
	return strings.Join(lines, "\n")
}

func TestRetentionShowsTheSetting(t *testing.T) {
	retentionStore(t)
	featuresConfig(t, "")
	if out := runRetention(t, "/retention"); !strings.HasPrefix(out, "Chats are kept until you delete them. ") ||
		!strings.Contains(out, "/retention off") {
		t.Fatalf("out:\n%s", out)
	}
	featuresConfig(t, `{"chat_retention_days": 30}`)
	if out := runRetention(t, "/retention"); !strings.HasPrefix(out, "Chats and transcripts older than 30 days are deleted. ") {
		t.Fatalf("out:\n%s", out)
	}
	featuresConfig(t, `{"chat_retention_days": 1}`)
	if out := runRetention(t, "/retention"); !strings.Contains(out, "older than 1 day are") {
		t.Fatalf("out:\n%s", out)
	}
}

func TestRetentionDaysSavesAndPrunesNow(t *testing.T) {
	dir := retentionStore(t)
	path := featuresConfig(t, `{"default_model": "Gemma-4-E4B-it-GGUF"}`)
	out := runRetention(t, "/retention 30")
	if out != "Saved. Chats and transcripts older than 30 days are deleted. Deleted 1 old chat now." {
		t.Fatalf("out:\n%s", out)
	}
	if savedRetention(t, path) != float64(30) {
		t.Fatalf("saved %v", savedRetention(t, path))
	}
	if kept(t, dir, staleChat) || !kept(t, dir, freshChat) || !kept(t, dir, heldChat) {
		t.Fatalf("stale kept=%v fresh kept=%v open kept=%v",
			kept(t, dir, staleChat), kept(t, dir, freshChat), kept(t, dir, heldChat))
	}
	if out := runRetention(t, "/retention 30"); !strings.HasSuffix(out, "None are that old yet.") {
		t.Fatalf("second run:\n%s", out)
	}
}

func TestRetentionOffSavesZeroAndDeletesNothing(t *testing.T) {
	dir := retentionStore(t)
	path := featuresConfig(t, `{"chat_retention_days": 30}`)
	if out := runRetention(t, "/retention OFF"); out != "Saved. Chats are kept until you delete them." {
		t.Fatalf("out:\n%s", out)
	}
	if savedRetention(t, path) != float64(0) || !kept(t, dir, staleChat) {
		t.Fatalf("saved %v, stale kept=%v", savedRetention(t, path), kept(t, dir, staleChat))
	}
}

func TestRetentionRefusesBadInputWithoutSaving(t *testing.T) {
	dir := retentionStore(t)
	path := featuresConfig(t, `{"chat_retention_days": 30}`)
	for _, query := range []string{"/retention 0", "/retention 3651", "/retention -5", "/retention 7d", "/retention forever", "/retention 30 days"} {
		out := runRetention(t, query)
		if !strings.Contains(out, "is not a /retention choice") || !strings.Contains(out, "/retention <days> (1 to 3650)") {
			t.Errorf("%s: out:\n%s", query, out)
		}
	}
	if savedRetention(t, path) != float64(30) || !kept(t, dir, staleChat) {
		t.Fatal("a refused /retention saved or deleted something")
	}
}

func TestRetentionReportsASettingItCannotRead(t *testing.T) {
	retentionStore(t)
	featuresConfig(t, `{"chat_retention_days": "a month"}`)
	if out := runRetention(t, "/retention"); !strings.Contains(out, "cannot be read") || !strings.Contains(out, "chat_retention_days") {
		t.Fatalf("out:\n%s", out)
	}
}

func TestPruneOldChatsAtStart(t *testing.T) {
	dir := retentionStore(t)
	featuresConfig(t, "")
	if got := PruneOldChats(dir, retentionDeps.held); got != "" || !kept(t, dir, staleChat) {
		t.Fatalf("with no setting: %q, stale kept=%v", got, kept(t, dir, staleChat))
	}
	featuresConfig(t, `{"chat_retention_days": 30}`)
	if got := PruneOldChats(dir, retentionDeps.held); got != "Deleted 1 old chat (older than 30 days, as /retention is set)." {
		t.Fatalf("got %q", got)
	}
	if got := PruneOldChats(dir, retentionDeps.held); got != "" {
		t.Fatalf("nothing left to delete, got %q", got)
	}
	featuresConfig(t, `{"chat_retention_days": -3}`)
	if got := PruneOldChats(dir, retentionDeps.held); !strings.Contains(got, "no old chats were deleted") {
		t.Fatalf("got %q", got)
	}
}
