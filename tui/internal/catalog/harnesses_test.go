// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import "testing"

// The two names the TUI shows come from the shared catalog, so they cannot
// drift from the Agent UI's wording.
func TestHarnessLabelNamesTheTwoFlagshipPrograms(t *testing.T) {
	for name, want := range map[string]string{
		PythonAgentChoice: "Full-featured",
		NativeAgentBinary: "Fast and light",
	} {
		if got := HarnessLabel(name); got != want {
			t.Errorf("HarnessLabel(%q) = %q, want %q", name, got, want)
		}
	}
}

// A name this build does not know is still named, rather than shown empty.
func TestHarnessLabelKeepsAnUnknownName(t *testing.T) {
	if got := HarnessLabel("unknown"); got != "unknown" {
		t.Errorf("HarnessLabel(unknown) = %q, want %q", got, "unknown")
	}
}

// With nothing saved, a PC a release builds gaiacpp for runs it; any other PC
// runs the Python agent, since it could never download gaiacpp.
func TestDefaultFlagshipChoiceFollowsTheReleaseBuilds(t *testing.T) {
	for _, tc := range []struct{ goos, goarch, want string }{
		{"windows", "amd64", NativeAgentBinary},
		{"linux", "amd64", NativeAgentBinary},
		{"darwin", "arm64", NativeAgentBinary},
		{"darwin", "amd64", PythonAgentChoice},
		{"linux", "arm64", PythonAgentChoice},
		{"windows", "arm64", PythonAgentChoice},
	} {
		if got := defaultFlagshipChoiceFor(tc.goos, tc.goarch); got != tc.want {
			t.Errorf("defaultFlagshipChoiceFor(%s, %s) = %q, want %q", tc.goos, tc.goarch, got, tc.want)
		}
	}
}

// gaiacpp is the recommended program and no longer beta; gaiapy stays runnable.
func TestGaiacppIsRecommendedAndGaiapyStaysAvailable(t *testing.T) {
	cpp, ok := HarnessNamed(NativeAgentBinary)
	if !ok || cpp.Status != "recommended" || !cpp.Runnable {
		t.Errorf("gaiacpp = %+v, want a runnable recommended harness", cpp)
	}
	py, ok := HarnessNamed(PythonAgentChoice)
	if !ok || py.Status == "beta" || !py.Runnable {
		t.Errorf("gaiapy = %+v, want a runnable, non-beta harness", py)
	}
}
