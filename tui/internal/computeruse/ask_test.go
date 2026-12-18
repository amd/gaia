// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"strings"
	"testing"
)

type memStore struct {
	level Level
	saves []Level
	err   error
}

func (s *memStore) Load() (Level, error) {
	if s.level == "" {
		return Off, nil
	}
	return s.level, nil
}

func (s *memStore) Save(l Level) error {
	if s.err != nil {
		return s.err
	}
	s.level, s.saves = l, append(s.saves, l)
	return nil
}

// aPerson is a Windows PC with a person at a terminal and no control API.
func aPerson(t *testing.T) {
	t.Helper()
	oldKeys, oldTerminal, oldSupported := KeysCanBeInjected, AtATerminal, Supported
	t.Cleanup(func() { KeysCanBeInjected, AtATerminal, Supported = oldKeys, oldTerminal, oldSupported })
	OwnTerminal(t)
	KeysCanBeInjected = func() bool { return false }
	AtATerminal = func() bool { return true }
	Supported = func() bool { return true }
	withEnv(t, nil)
}

func TestUnavailableNamesWhatIsInTheWay(t *testing.T) {
	aPerson(t)
	const full, compact = "Qwen3.6-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF"
	if why, text := Unavailable(full, true); why != Available || text != "" {
		t.Fatalf("gaiacpp on a full model: %v %q", why, text)
	}
	if why, _ := Unavailable(full, false); why != WhyAgent {
		t.Errorf("the Python agent: %v, want WhyAgent", why)
	}
	if why, text := Unavailable(compact, true); why != WhyModel || !strings.Contains(text, "too small") {
		t.Errorf("a compact model: %v %q", why, text)
	}
	withEnv(t, map[string]string{LockEnv: "off"})
	if why, _ := Unavailable(full, true); why != WhyLocked {
		t.Errorf("locked: %v, want WhyLocked", why)
	}
	withEnv(t, nil)
	Supported = func() bool { return false }
	if why, _ := Unavailable(full, true); why != WhyUnsupported {
		t.Errorf("off Windows: %v, want WhyUnsupported", why)
	}
}

func TestAProgramTypingIsRefusedBeforeAnythingElse(t *testing.T) {
	aPerson(t)
	if why := RaiseRefusal(""); why != "" {
		t.Fatalf("a person was refused: %q", why)
	}
	KeysCanBeInjected = func() bool { return true }
	if why := RaiseRefusal("Something else is in the way."); !strings.Contains(why, "control API") {
		t.Errorf("with the control API on: %q, want the control API named first", why)
	}
	KeysCanBeInjected = func() bool { return false }
	AtATerminal = func() bool { return false }
	if why := RaiseRefusal(""); !strings.Contains(why, "not reading from a terminal") {
		t.Errorf("with no terminal: %q", why)
	}
	AtATerminal = func() bool { return true }
	withEnv(t, map[string]string{BackendEnv: "sim"})
	if why := RaiseRefusal(""); !strings.Contains(why, "simulated PC") {
		t.Errorf("simulated: %q", why)
	}
}

func TestTurnOnSavesTheLevelThenTheSwitch(t *testing.T) {
	aPerson(t)
	store := &memStore{}
	var order []string
	set := func(on bool) error {
		if on {
			order = append(order, "switch:"+string(store.level))
		}
		return nil
	}
	if err := TurnOn(store, System, set); err != nil {
		t.Fatal(err)
	}
	if store.level != System || len(order) != 1 || order[0] != "switch:system" {
		t.Fatalf("level %q, order %v: want the level saved before the switch", store.level, order)
	}
}

func TestTurnOnItselfRefusesAProgramAndOff(t *testing.T) {
	aPerson(t)
	store := &memStore{}
	set := func(bool) error { t.Fatal("the switch was written"); return nil }
	if err := TurnOn(store, Off, set); err == nil {
		t.Error("TurnOn accepted off")
	}
	KeysCanBeInjected = func() bool { return true }
	if err := TurnOn(store, Apps, set); err == nil {
		t.Error("TurnOn ran with the control API on")
	}
	KeysCanBeInjected = func() bool { return false }
	AtATerminal = func() bool { return false }
	if err := TurnOn(store, Apps, set); err == nil {
		t.Error("TurnOn ran with no terminal")
	}
	if len(store.saves) != 0 {
		t.Fatalf("a refused TurnOn saved %v", store.saves)
	}
}

func TestAFailedSwitchIsToldApartFromAFailedSave(t *testing.T) {
	aPerson(t)
	var switchErr *SwitchError
	err := TurnOn(&memStore{}, System, func(bool) error { return errors.New("disk full") })
	if !errors.As(err, &switchErr) {
		t.Fatalf("a failed switch came back as %v", err)
	}
	err = TurnOn(&memStore{err: errors.New("vault locked")}, System, func(bool) error { return nil })
	if err == nil || errors.As(err, &switchErr) {
		t.Fatalf("a failed save came back as %v", err)
	}
}

func TestTurnOffSavesOffBeforeClearingTheSwitch(t *testing.T) {
	store := &memStore{level: Apps}
	var levelAtSwitch Level
	err := TurnOff(store, func(on bool) error {
		levelAtSwitch = store.level
		if on {
			t.Fatal("off set the switch on")
		}
		return nil
	})
	if err != nil || store.level != Off || levelAtSwitch != Off {
		t.Fatalf("err %v, level %q, level when the switch was cleared %q", err, store.level, levelAtSwitch)
	}
}
