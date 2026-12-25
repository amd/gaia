// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"encoding/json"
	"strings"

	"github.com/amd/gaia/tui/internal/filelock"
)

// testedChatRecipes are the engines GAIA has evaluated chat models on, the
// same list as gaia.llm.backend_support.TESTED_CHAT_RECIPES; a Python test
// pins the two.
var testedChatRecipes = []string{"llamacpp", "flm"}

// RecipeUntested reports a local model on a Lemonade engine GAIA hasn't
// tested, such as gufo or Loom. Any engine not on the list is untested, so a
// new one needs no change here.
func RecipeUntested(m Model) bool {
	if m.Recipe == "" || m.Cloud() {
		return false
	}
	for _, r := range testedChatRecipes {
		if strings.EqualFold(r, m.Recipe) {
			return false
		}
	}
	return true
}

// UntestedBackendTag is the Agent UI's tag for such a model (setup.label.untestedBackend).
const UntestedBackendTag = "Untested backend"

// ExperimentalTag and ExperimentalWarning are the Agent UI's setup.label.experimental
// and setup.label.experimentalWarning: a model offered that may crash.
const (
	ExperimentalTag     = "Experimental"
	ExperimentalWarning = "Experimental: may crash. If chat stops, switch to Qwen4 35B A3B."
)

// BackendUntested reports a row whose model runs on an engine GAIA hasn't
// tested, or a recommendation marked Untested (an NPU build GAIA's evals
// haven't covered). Any other recommendation is a model GAIA's evals cover,
// such as Qwen4's Loom build, so it is tested on its own engine.
func (e Entry) BackendUntested() bool {
	if e.Recommended != nil {
		return e.Recommended.Untested
	}
	return RecipeUntested(e.Model)
}

// ExperimentalBackends reads experimental_backends from config.json under the
// shared lock. Absent, unreadable or not a boolean all mean off.
func ExperimentalBackends() bool {
	path := ConfigPath()
	if path == "" {
		return false
	}
	raw, err := filelock.ReadFile(path)
	if err != nil {
		return false
	}
	return configExperimentalBackends(raw)
}

func configExperimentalBackends(raw []byte) bool {
	var cfg struct {
		Experimental *bool `json:"experimental_backends"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil || cfg.Experimental == nil {
		return false
	}
	return *cfg.Experimental
}

// stripUserPrefix normalises Lemonade's "user." prefix so keep-list checks match Python.
func stripUserPrefix(id string) string {
	if len(id) >= 5 && strings.EqualFold(id[:5], "user.") {
		return id[5:]
	}
	return id
}

// OnlyTestedEngines drops models on an engine GAIA hasn't tested, and untested
// NPU builds, unless experimental is on. A model in keep, one the user already
// chose, stays, so an earlier choice still loads.
func OnlyTestedEngines(entries []Entry, keep []string, experimental bool) []Entry {
	if experimental {
		return entries
	}
	out := entries[:0:0]
	for _, e := range entries {
		if e.BackendUntested() && !chosen(e, keep) {
			continue
		}
		out = append(out, e)
	}
	return out
}

func chosen(e Entry, keep []string) bool {
	entryID := stripUserPrefix(e.Model.ID)
	for _, id := range keep {
		if strings.EqualFold(stripUserPrefix(id), entryID) {
			return true
		}
	}
	return false
}

// OnlyThisGPUsLoomBuild drops the Loom build offered on another GPU, so Qwen4
// on Loom is one row. One already downloaded, or in keep, stays.
func OnlyThisGPUsLoomBuild(entries []Entry, keep []string, capacity Capacity) []Entry {
	here := "strix_halo"
	if capacity.loomOnRadeon {
		here = "radeon"
	}
	out := entries[:0:0]
	for _, e := range entries {
		other := e.Recommended != nil && e.Recommended.LoomGPU != "" && e.Recommended.LoomGPU != here
		if other && !e.Model.Downloaded && !chosen(e, keep) {
			continue
		}
		out = append(out, e)
	}
	return out
}
