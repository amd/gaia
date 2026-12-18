// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"testing"
)

func withEnv(t *testing.T, env map[string]string) {
	t.Helper()
	old := Env
	Env = func(key string) string { return env[key] }
	t.Cleanup(func() { Env = old })
}

func TestALevelAllowsItselfAndBelow(t *testing.T) {
	for _, c := range []struct {
		from, to Level
		want     bool
	}{
		{Off, Off, true}, {Off, System, false}, {Off, Apps, false},
		{System, Off, true}, {System, System, true}, {System, Apps, false},
		{Apps, Off, true}, {Apps, System, true}, {Apps, Apps, true},
		{Apps, "everything", false}, {"everything", Off, false},
	} {
		if got := c.from.Allows(c.to); got != c.want {
			t.Errorf("%s allows %s = %v, want %v", c.from, c.to, got, c.want)
		}
	}
}

func TestParseLevel(t *testing.T) {
	if l, ok := ParseLevel(" Apps "); !ok || l != Apps {
		t.Fatalf("ParseLevel(\" Apps \") = %q, %v", l, ok)
	}
	for _, bad := range []string{"", "on", "full", "system apps"} {
		if _, ok := ParseLevel(bad); ok {
			t.Errorf("ParseLevel(%q) was accepted", bad)
		}
	}
}

func TestTheLockReadsTheSameValuesAsTheGate(t *testing.T) {
	for _, v := range []string{"off", "0", "false", "no", "disabled", "never", "none", "locked", " OFF "} {
		withEnv(t, map[string]string{LockEnv: v})
		if !Locked() {
			t.Errorf("%s=%q does not lock computer use off", LockEnv, v)
		}
	}
	for _, v := range []string{"", "on", "1", "system", "apps"} {
		withEnv(t, map[string]string{LockEnv: v})
		if Locked() {
			t.Errorf("%s=%q locks computer use off", LockEnv, v)
		}
	}
}

func TestTheSimulatedPCsLevelComesFromItsVariableAndIsNeverSaved(t *testing.T) {
	withEnv(t, map[string]string{BackendEnv: "sim", SimLevelEnv: "system"})
	if !Simulated() || !Supported() {
		t.Fatal("the simulated PC is not seen")
	}
	store := Saved()
	if level, err := store.Load(); err != nil || level != System {
		t.Fatalf("Load() = %q, %v", level, err)
	}
	if err := store.Save(Apps); !errors.Is(err, ErrSimulated) {
		t.Fatalf("Save on the simulated PC = %v, want ErrSimulated", err)
	}
	withEnv(t, map[string]string{BackendEnv: "sim", SimLevelEnv: "everything"})
	if level, err := Saved().Load(); err == nil || level != Off {
		t.Fatalf("an unknown simulated level loaded as %q, %v", level, err)
	}
	withEnv(t, map[string]string{BackendEnv: "sim"})
	if level, err := Saved().Load(); err != nil || level != Off {
		t.Fatalf("no simulated level loaded as %q, %v", level, err)
	}
}

func TestTheSimulatedLevelIsIgnoredOnTheRealPC(t *testing.T) {
	withEnv(t, map[string]string{SimLevelEnv: "apps"})
	if Simulated() {
		t.Fatal("simulated without the backend variable")
	}
	if _, sim := Saved().(simStore); sim {
		t.Fatal("the real PC reads its level from the simulated PC's variable")
	}
}

func TestSetupOffersItOnlyWhereItCanBeTurnedOn(t *testing.T) {
	old := Supported
	t.Cleanup(func() { Supported = old })
	Supported = func() bool { return true }
	withEnv(t, nil)
	const full, compact = "Qwen3.6-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF"
	if offer := SetupOffer(full, true); offer == "" {
		t.Error("no offer for gaiacpp on a full model")
	}
	if offer := SetupOffer(compact, true); offer != "" {
		t.Errorf("offered on a compact model: %q", offer)
	}
	if offer := SetupOffer(full, false); offer != "" {
		t.Errorf("offered to the Python agent: %q", offer)
	}
	for name, env := range map[string]map[string]string{
		"locked":       {LockEnv: "off"},
		"simulated":    {BackendEnv: "sim"},
		"compact tier": {TierEnv: "compact"},
	} {
		withEnv(t, env)
		if offer := SetupOffer(full, true); offer != "" {
			t.Errorf("%s: offered %q", name, offer)
		}
	}
	withEnv(t, nil)
	Supported = func() bool { return false }
	if offer := SetupOffer(full, true); offer != "" {
		t.Errorf("offered off Windows: %q", offer)
	}
}
