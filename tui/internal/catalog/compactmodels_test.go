// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import "testing"

func TestCompactChatModelsAreFoundUnderAnySpelling(t *testing.T) {
	for _, id := range []string{"Gemma-4-E4B-it-GGUF", "gemma-4-e4b-it-gguf", "user.Gemma-4-E4B-it-GGUF", "gemma4-it-e4b-FLM", "Qwen3.5-2B-Text-GGUF"} {
		if !CompactChatModel(id) {
			t.Errorf("%s is not seen as compact", id)
		}
	}
	for _, id := range []string{"", "Qwen3.6-35B-A3B-GGUF", "fireworks.deepseek-v4p1-flash", "Gemma-4-E4B"} {
		if CompactChatModel(id) {
			t.Errorf("%q is seen as compact", id)
		}
	}
}
