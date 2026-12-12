// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import "testing"

func TestNoSmallModelImageNoteWhenAllToolsAreForced(t *testing.T) {
	saved := forcedFeatureTier
	t.Cleanup(func() { forcedFeatureTier = saved })
	forcedFeatureTier = func() string { return "full" }
	// A nil API would panic if the catalog were asked, so this also shows it is not.
	if got := chatModelImageNote(nil, "Gemma-4-E4B-it-GGUF"); got != "" {
		t.Fatalf("a forced full tier must drop the note, got %q", got)
	}
}
