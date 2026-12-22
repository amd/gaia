package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/filelock"
)

// session is the chat the host named with --history-file, kept in the files
// the flagship keeps: what the model replays, <id>.json and <id>.jsonl to list
// it, and <id>.lock held for as long as this process lives. The layout is
// "session_index" in tests/fixtures/stdio/gaia_stdio_wire.json.
type session struct {
	history, kind string
	created       float64
	heard         []string
	lock          *os.File
}

// openSession opens the session in args, its earlier messages included. Nil
// when the host names none or MOCKAGENT_SESSIONS is off.
func openSession(args []string) (*session, error) {
	if os.Getenv("MOCKAGENT_SESSIONS") != "1" {
		return nil, nil
	}
	s := &session{created: now()}
	for i := 0; i+1 < len(args); i++ {
		switch args[i] {
		case "--history-file":
			s.history = args[i+1]
		case "--session-kind":
			s.kind = args[i+1]
		}
	}
	if s.history == "" {
		return nil, nil
	}
	if err := os.MkdirAll(filepath.Dir(s.history), 0o700); err != nil {
		return nil, err
	}
	var err error
	if s.lock, err = os.OpenFile(s.beside(".lock"), os.O_CREATE|os.O_RDWR, 0o600); err != nil {
		return nil, err
	}
	if ok, err := filelock.TryLock(s.lock); err != nil || !ok {
		return nil, fmt.Errorf("session %s is open in another process (%v)", s.history, err)
	}
	raw, err := os.ReadFile(s.history)
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return nil, err
	}
	return s, json.Unmarshal(raw, &s.heard)
}

func now() float64 { return float64(time.Now().UnixNano()) / 1e9 }

func (s *session) beside(ext string) string {
	return strings.TrimSuffix(s.history, filepath.Ext(s.history)) + ext
}

// turn adds one message and answers with all of them, so the answer shows what
// the model was given.
func (s *session) turn(query string) (string, error) {
	s.heard = append(s.heard, query)
	answer := "heard so far: " + strings.Join(s.heard, " / ")
	raw, err := json.Marshal(s.heard)
	if err != nil {
		return "", err
	}
	if err := os.WriteFile(s.history, raw, 0o600); err != nil {
		return "", err
	}
	line, err := json.Marshal(map[string]string{"user": query, "answer": answer})
	if err != nil {
		return "", err
	}
	log, err := os.OpenFile(s.beside(".jsonl"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return "", err
	}
	if _, err := log.Write(append(line, '\n')); err != nil {
		return "", errors.Join(err, log.Close())
	}
	if err := log.Close(); err != nil {
		return "", err
	}
	index, err := json.Marshal(map[string]any{
		"version": 1, "id": filepath.Base(s.beside("")), "title": s.heard[0], "kind": s.kind,
		"status": "done", "created_at": s.created, "updated_at": now(), "pid": os.Getpid(), "turns": len(s.heard),
	})
	if err != nil {
		return "", err
	}
	return answer, filelock.WriteAtomic(s.beside(".json"), index, 0o600)
}
