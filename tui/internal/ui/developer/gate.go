// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package developer owns the in-chat Developer screen: the developer mode
// switch with what it does, and the developer settings a launch was given.
package developer

import "strings"

// RequiredModelLabel names the models developer mode runs on.
const RequiredModelLabel = "DeepSeek on Fireworks"

// RecommendedModel is the model to switch to; src/gaia/developer_mode.py
// names the same one.
const RecommendedModel = "fireworks.deepseek-v4p1-flash-1214"

// UltraFastModel is the default repair route, independent of the chat model.
const UltraFastModel = "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"

// developerModels are the Fireworks models developer mode runs on, the same
// names as DEVELOPER_MODELS in src/gaia/developer_mode.py.
var developerModels = map[string]bool{"deepseek-v4p1-flash-1214": true}

// IsDeveloperModel accepts the two model spellings and the exact router ID.
// It mirrors is_developer_model in src/gaia/developer_mode.py;
// testdata/developer_models.json pins both to the same cases.
func IsDeveloperModel(modelID string) bool {
	name := strings.ToLower(strings.TrimSpace(modelID))
	if name == UltraFastModel {
		return true
	}
	rest, ok := strings.CutPrefix(name, "fireworks.")
	if !ok {
		return false
	}
	rest = strings.TrimPrefix(rest, "accounts/fireworks/models/")
	return developerModels[rest]
}

// Who does a fix; the same names as CODERS in src/gaia/developer_mode.py.
const (
	CoderGaia       = "gaia"
	CoderClaudeCode = "claude-code"
)

// CoderModels are the models GAIA may fix on, the same list as CODER_MODELS
// in src/gaia/developer_mode.py; testdata/coder_models.json pins both.
var CoderModels = []string{UltraFastModel, RecommendedModel}
