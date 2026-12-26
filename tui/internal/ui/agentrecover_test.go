// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ui

import (
	"errors"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/ui/agentrecovery"
)

var missingNative = &catalog.MissingProgramError{Binary: catalog.NativeAgentBinary,
	Lookup: catalog.Lookup{Looked: []string{"/h/bin"}}}

func TestOnlyASavedGaiacppIsRecovered(t *testing.T) {
	saved := AgentChoice{Program: catalog.NativeAgentBinary}
	if why, detail, ok := savedNativeBroken(saved, missingNative); !ok || !strings.Contains(why, "is not on this PC") || detail != "Looked in: /h/bin" {
		t.Errorf("a missing saved gaiacpp is not recovered: %q", why)
	}
	broken := &catalog.NativeIntegrityError{Binary: "gaiacpp", Reason: "it no longer matches what was downloaded"}
	if why, _, ok := savedNativeBroken(saved, broken); !ok || !strings.Contains(why, "no longer matches") {
		t.Errorf("a saved gaiacpp failing its check is not recovered: %q", why)
	}
	for name, tc := range map[string]struct {
		choice AgentChoice
		err    error
	}{
		"a flag is a demand":       {AgentChoice{Program: catalog.NativeAgentBinary, Pin: "--agent-program"}, missingNative},
		"the Python agent":         {AgentChoice{Program: catalog.PythonAgentBinary}, missingNative},
		"an unfinished install":    {saved, &catalog.MissingProgramError{Binary: catalog.NativeAgentBinary, Lookup: catalog.Lookup{Unverified: "/x"}}},
		"some other launch error":  {saved, errors.New("boom")},
		"a launch that worked":     {saved, nil},
		"no choice was ever saved": {AgentChoice{}, missingNative},
	} {
		if _, _, ok := savedNativeBroken(tc.choice, tc.err); ok {
			t.Errorf("%s: recovery was offered", name)
		}
	}
}

// recoveryRig replaces the screen and the catalog.
func recoveryRig(t *testing.T, pick agentrecovery.Choice) (asked *[]string) {
	t.Helper()
	asked = &[]string{}
	origAsk, origCat, origTTY := askRecovery, flagshipCatalog, interactive
	t.Cleanup(func() {
		askRecovery, flagshipCatalog, interactive = origAsk, origCat, origTTY
	})
	interactive = func() bool { return true }
	askRecovery = func(string, string, bool, *control.Options) (agentrecovery.Choice, error) { return pick, nil }
	flagshipCatalog = func(program string) (*catalog.Catalog, string, error) {
		*asked = append(*asked, program)
		return catalog.NewCatalog(), "", nil
	}
	return asked
}

// A failed download leaves nothing to launch: no catalog, no save, the error stands.
func TestAFailedRecoveryScreenLaunchesNothing(t *testing.T) {
	asked := recoveryRig(t, agentrecovery.Downloaded)
	boom := errors.New("screen failed")
	askRecovery = func(string, string, bool, *control.Options) (agentrecovery.Choice, error) {
		return agentrecovery.Downloaded, boom
	}
	if _, _, err := recoverSavedAgent("why", "detail", missingNative, false, nil); !errors.Is(err, boom) {
		t.Fatalf("err = %v", err)
	}
	if len(*asked) != 0 {
		t.Fatalf("launched %v after the screen failed", *asked)
	}
}

func TestADownloadRelaunchesOnGaiacppAndSavesNothing(t *testing.T) {
	asked := recoveryRig(t, agentrecovery.Downloaded)
	if _, _, err := recoverSavedAgent("why", "detail", missingNative, false, nil); err != nil {
		t.Fatal(err)
	}
	if len(*asked) != 1 || (*asked)[0] != catalog.NativeAgentBinary {
		t.Fatalf("launched %v", *asked)
	}
}

func TestQuittingRecoveryLaunchesNothing(t *testing.T) {
	asked := recoveryRig(t, agentrecovery.Quit)
	if _, _, err := recoverSavedAgent("why", "detail", missingNative, false, nil); !errors.Is(err, errLeftRecovery) {
		t.Fatalf("err = %v", err)
	}
	if len(*asked) != 0 {
		t.Fatal("quitting saved or launched something")
	}
}

// With no terminal to ask in, the launch fails with the original error.
func TestWithNoTerminalTheLaunchErrorStands(t *testing.T) {
	asked := recoveryRig(t, agentrecovery.Downloaded)
	interactive = func() bool { return false }
	if _, _, err := recoverSavedAgent("why", "detail", missingNative, false, nil); err != error(missingNative) {
		t.Fatalf("err = %v", err)
	}
	if len(*asked) != 0 {
		t.Fatal("a program was launched without a terminal")
	}
}
