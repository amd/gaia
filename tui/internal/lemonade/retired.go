// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import "strings"

// RetiredModels maps a cloud model its provider is removing to the one that
// takes over. The same table as RETIRED_MODELS in
// src/gaia/llm/retired_models.py; tests/unit/test_retired_models.py pins them.
var RetiredModels = map[string]string{
	"fireworks.deepseek-v4p1-flash": "fireworks.deepseek-v4p1-flash-1214",
}

const fireworksPath = "fireworks.accounts/fireworks/models/"

// Replacement is the model to run for id: its replacement, or id itself.
func Replacement(id string) string {
	key := strings.TrimSpace(id)
	if name, ok := strings.CutPrefix(key, fireworksPath); ok {
		key = "fireworks." + name
	}
	if next, ok := RetiredModels[key]; ok {
		return next
	}
	return id
}
