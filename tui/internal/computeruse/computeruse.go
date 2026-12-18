// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package computeruse reads and saves the level a person gave GAIA's computer
// use: off, system settings only, or apps too.
//
// The level lives in the OS credential store, under the entry Python's
// gaia.computer.store reads, so the agent's file tools cannot write it. Only a
// person may raise it: the chat screen saves a higher level after a typed
// confirmation, and never while keys can be injected (the control API).
package computeruse

import (
	"errors"
	"fmt"
	"os"
	"strings"

	"github.com/amd/gaia/tui/internal/catalog"
)

// Level is how much of the PC GAIA may change.
type Level string

const (
	Off    Level = "off"
	System Level = "system"
	Apps   Level = "apps"
)

// Levels lists every level, lowest first.
var Levels = []Level{Off, System, Apps}

func (l Level) rank() int {
	for i, known := range Levels {
		if l == known {
			return i
		}
	}
	return -1
}

// Allows reports whether l is at or above other, so moving to other raises nothing.
func (l Level) Allows(other Level) bool { return other.rank() >= 0 && l.rank() >= other.rank() }

// ParseLevel reads a level as typed or saved.
func ParseLevel(s string) (Level, bool) {
	l := Level(strings.ToLower(strings.TrimSpace(s)))
	return l, l.rank() >= 0
}

const (
	// CredentialTarget and CredentialUser name the saved level's entry:
	// KEYRING_SERVICE and KEYRING_LEVEL_KEY in src/gaia/computer/store.py.
	CredentialTarget = "gaia-computer-use"
	CredentialUser   = "level"

	// LockEnv forces computer use off whatever is saved (gate.LOCK_ENV).
	LockEnv = "GAIA_COMPUTER_USE"
	// BackendEnv set to "sim" drives a simulated PC, whose level is SimLevelEnv.
	BackendEnv  = "GAIA_COMPUTER_BACKEND"
	SimLevelEnv = "GAIA_COMPUTER_SIM_LEVEL"
)

// lockValues are the LockEnv values that lock it off (Gate.locked_off).
var lockValues = []string{"off", "0", "false", "no", "disabled", "never", "none", "locked"}

// ErrUnsupported is returned where GAIA has no proven computer-use backend.
var ErrUnsupported = errors.New("computer use works on Windows only for now")

// ErrSimulated is returned for a save while the level comes from SimLevelEnv.
var ErrSimulated = fmt.Errorf("this GAIA drives a simulated PC, whose level comes from %s; nothing was saved", SimLevelEnv)

// Env reads an environment variable; a var so tests set none.
var Env = os.Getenv

// Locked reports whether LockEnv forces computer use off.
func Locked() bool {
	value := strings.ToLower(strings.TrimSpace(Env(LockEnv)))
	for _, v := range lockValues {
		if value == v {
			return true
		}
	}
	return false
}

// Simulated reports whether this GAIA drives the simulated PC.
func Simulated() bool {
	return strings.ToLower(strings.TrimSpace(Env(BackendEnv))) == "sim"
}

// Supported reports whether this PC has a computer-use backend at all; a var so tests run on any OS.
var Supported = func() bool { return Simulated() || credentialStore }

// Store reads and writes the saved level.
type Store interface {
	Load() (Level, error)
	Save(Level) error
}

// Saved is the store holding the level for this PC: the OS credential store,
// or the simulated PC's own while that is what GAIA drives. A var so tests
// never touch the real credential store.
var Saved = func() Store {
	if Simulated() {
		return simStore{}
	}
	return credentialLevel{}
}

type simStore struct{}

func (simStore) Load() (Level, error) {
	raw := strings.TrimSpace(Env(SimLevelEnv))
	if raw == "" {
		return Off, nil
	}
	level, ok := ParseLevel(raw)
	if !ok {
		return Off, fmt.Errorf("%s must be off, system or apps, got %q", SimLevelEnv, raw)
	}
	return level, nil
}

func (simStore) Save(Level) error { return ErrSimulated }

// credentialLevel is the level in the OS credential store. A missing entry is
// off; an unreadable or unknown one is off with the reason.
type credentialLevel struct{}

func (credentialLevel) Load() (Level, error) {
	raw, found, err := readCredential()
	if err != nil {
		return Off, fmt.Errorf("could not read the saved computer-use level, so it stays off: %w", err)
	}
	if !found {
		return Off, nil
	}
	level, ok := ParseLevel(raw)
	if !ok {
		return Off, fmt.Errorf("the saved computer-use level %q is not a level, so it stays off", raw)
	}
	return level, nil
}

func (credentialLevel) Save(level Level) error {
	if level.rank() < 0 {
		return fmt.Errorf("%q is not a computer-use level", string(level))
	}
	if err := writeCredential(CredentialTarget, string(level)); err != nil {
		return fmt.Errorf("could not save the computer-use level in the OS credential store: %w", err)
	}
	return nil
}

// TierEnv forces one feature tier on every chat model (model_features.TIER_ENV).
const TierEnv = "GAIA_FEATURE_TIER"

// TooSmall reports whether chatModel is on the compact tier, which is not
// offered computer use: none of its evals ran there.
func TooSmall(chatModel string) bool {
	switch strings.ToLower(strings.TrimSpace(Env(TierEnv))) {
	case "compact":
		return true
	case "full":
		return false
	}
	return catalog.CompactChatModel(chatModel)
}

// SetupOffer is the line first-run setup ends on where computer use can be
// turned on: native is whether the gaiacpp agent answers. "" where it cannot,
// so setup offers nothing that would be refused.
func SetupOffer(chatModel string, native bool) string {
	if !Supported() || Locked() || Simulated() || !native || TooSmall(chatModel) {
		return ""
	}
	return "Optional: GAIA can change this PC's settings for you (computer use). It is off: " +
		"type /computer-use in chat to see the levels and turn it on."
}
