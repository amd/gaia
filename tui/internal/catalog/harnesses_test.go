// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import "testing"

// The TUI and Agent UI share the same engine label.
func TestHarnessLabelNamesTheFlagship(t *testing.T) {
	for name, want := range map[string]string{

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

// Platforms without a release build also require the native engine.
func TestDefaultFlagshipChoiceFollowsTheReleaseBuilds(t *testing.T) {
	for _, tc := range []struct{ goos, goarch, want string }{
		{"windows", "amd64", NativeAgentBinary},
		{"linux", "amd64", NativeAgentBinary},
		{"darwin", "arm64", NativeAgentBinary},
		{"darwin", "amd64", NativeAgentBinary},
		{"linux", "arm64", NativeAgentBinary},
		{"windows", "arm64", NativeAgentBinary},
	} {
		if got := defaultFlagshipChoiceFor(tc.goos, tc.goarch); got != tc.want {
			t.Errorf("defaultFlagshipChoiceFor(%s, %s) = %q, want %q", tc.goos, tc.goarch, got, tc.want)
		}
	}
}

func TestOnlyNativeIsRunnable(t *testing.T) {
	cpp, ok := HarnessNamed(NativeAgentBinary)
	if !ok || cpp.Status != "recommended" || !cpp.Runnable {
		t.Errorf("gaiacpp = %+v, want a runnable recommended harness", cpp)
	}
	for _, h := range harnesses {
		if h.Name != NativeAgentBinary && h.Runnable {
			t.Fatalf("unexpected runnable harness %s", h.Name)
		}
	}
}
