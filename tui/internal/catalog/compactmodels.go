// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

// compactChatModels are the chat models on the compact feature tier:
// feature_tier="compact" in MODELS (src/gaia/llm/lemonade_client.py), pinned
// by tests/unit/computer/test_computer_use_apps_agree.py.
var compactChatModels = []string{
	"Gemma-4-E4B-it-GGUF",
	"Qwen3.5-2B-GGUF",
	"Qwen3.5-4B-GGUF",
	"gemma4-it-e2b-FLM",
	"gemma4-it-e4b-FLM",
	"user.Qwen3.5-2B-Text-GGUF",
	"user.Qwen3.5-4B-Text-GGUF",
}

// CompactChatModel reports whether model runs on the compact feature tier,
// which gets no feature its evals have not passed there.
func CompactChatModel(model string) bool {
	for _, id := range compactChatModels {
		if sameModel(model, id) {
			return true
		}
	}
	return false
}
