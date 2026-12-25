// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/amd/gaia/tui/internal/catalog"
)

// Recommended is a model GAIA points users at ahead of the rest of Lemonade's
// catalog. The list lives in recommended_models.json; the Python side
// (gaia.llm.lemonade_client.MODELS, gaia.llm.model_fit) must agree with it, and
// tests/unit/test_model_fit.py fails when the two drift.
type Recommended struct {
	ID       string `json:"id"`
	Provider string `json:"provider"`
	Label    string `json:"label"`
	Note     string `json:"note"`
	// Device is "npu" for a FastFlowLM model, which loads into system RAM
	// rather than GPU memory; empty for the rest.
	Device string `json:"device"`
	// Option marks a model listed for its size and window only: it is shown
	// with the other models, never under "Recommended" (Gemma on the NPU is
	// slower than on the GPU, so it is only ever the user's pick).
	Option bool `json:"option"`
	// ListedOnly marks a model offered only once Lemonade lists it: an
	// untested NPU model an older Lemonade cannot pull. Its SizeGB wins over
	// Lemonade's, which leaves out what the model reads from disk.
	ListedOnly bool `json:"listed_only"`
	// Untested marks an NPU build GAIA's evals haven't covered
	// (gaia.llm.lemonade_client.NPU_OPTIONAL_CHAT_MODELS): offered, tagged
	// Untested backend, only with Experimental backends on or once chosen.
	Untested bool `json:"untested"`
	// Floor marks the smallest default (DEFAULT_MODEL_LADDER[-1]): never shown
	// as tight, since there is no smaller model to suggest instead.
	Floor bool `json:"floor"`
	// Experimental marks a model that may crash
	// (gaia.llm.lemonade_client.EXPERIMENTAL_CHAT_MODELS): tagged, with a
	// warning, and never shown under "Recommended".
	Experimental bool `json:"experimental"`

	// Registration for a model that is not a Lemonade built-in. Empty for
	// built-ins, which Lemonade pulls by name.
	RegisterAs string  `json:"register_as"`
	SizeGB     float64 `json:"size_gb"`
	Checkpoint string  `json:"checkpoint"`
	Recipe     string  `json:"recipe"`
	// Engine is the Lemonade recipe a built-in runs on, for the fit check
	// only; Recipe stays empty because a pull naming one for a built-in 400s.
	Engine string `json:"engine"`
	// RunningGB is the peak memory measured for a Loom build
	// (gaia.llm.lemonade_client.ModelRequirement.running_gb); 0 when unmeasured.
	RunningGB float64 `json:"running_gb"`
	// LoomGPU is the GPU a Loom build is offered on, "strix_halo" or "radeon"
	// (gfx120X), as gaia.llm.lemonade_client.offered_ladder picks it.
	LoomGPU   string `json:"loom_gpu"`
	MMProj    string `json:"mmproj"`
	Vision    bool   `json:"vision"`
	Reasoning bool   `json:"reasoning"`
	// MinCtxSize is the window GAIA loads the model with at the least, and
	// KVBytesPerToken its KV cache per token of window; 0 when the fit rule's
	// shared margin covers the cache.
	MinCtxSize      int64 `json:"min_ctx_size"`
	KVBytesPerToken int64 `json:"kv_bytes_per_token"`

	// Custom marks a model the user added from a Hugging Face link
	// (ReadCustomModels), which they may remove; SourceURL is that link.
	Custom    bool   `json:"-"`
	SourceURL string `json:"-"`
}

// KVCacheGB is the KV cache at the model's floor window. GAIA grows the window
// past the floor only into memory left over, so a fit judged here is the fit
// `gaia init` judges at the window it picks.
func (r Recommended) KVCacheGB() float64 {
	return float64(r.KVBytesPerToken) * float64(r.MinCtxSize) / 1e9
}

// Matches reports whether a catalog id is this recommendation. A cloud id also
// matches its account-path form (fireworks.accounts/fireworks/models/<name>).
func (r Recommended) Matches(id string) bool {
	if id == r.ID || (r.RegisterAs != "" && id == r.RegisterAs) {
		return true
	}
	// Lemonade lists a registered user.X as X.
	if r.RegisterAs != "" && SameLocalID(id, r.RegisterAs) {
		return true
	}
	return r.Provider != "local" && rankKey(id) == rankKey(r.ID)
}

type fitConstants struct {
	MemoryOverheadFactor float64 `json:"memory_overhead_factor"`
	MemoryOverheadGB     float64 `json:"memory_overhead_gb"`
	// WindowsIGPUSharedRAMFraction is the share of RAM WDDM lets an
	// integrated GPU use beyond its carve-out.
	WindowsIGPUSharedRAMFraction float64 `json:"windows_igpu_shared_ram_fraction"`
	// AppReserveMinGB and AppReserveFraction set the RAM kept for the OS and
	// other apps where a model shares the PC's RAM: the larger of the two.
	AppReserveMinGB    float64 `json:"app_reserve_min_gb"`
	AppReserveFraction float64 `json:"app_reserve_fraction"`
	// LoomRuntimeFraction is what an unmeasured Loom model holds beyond its
	// weights, as a share of its download (gaia.llm.model_fit.LOOM_RUNTIME_FRACTION).
	LoomRuntimeFraction float64 `json:"loom_runtime_fraction"`
}

//go:embed recommended_models.json
var recommendedJSON []byte

var (
	recommended []Recommended
	fitRule     fitConstants
)

func init() {
	var doc struct {
		Fit    fitConstants  `json:"fit"`
		Models []Recommended `json:"models"`
	}
	if err := json.Unmarshal(recommendedJSON, &doc); err != nil {
		panic(fmt.Sprintf("recommended_models.json is invalid: %v", err))
	}
	if doc.Fit.MemoryOverheadFactor <= 0 {
		panic("recommended_models.json: fit.memory_overhead_factor must be positive")
	}
	if doc.Fit.WindowsIGPUSharedRAMFraction <= 0 {
		panic("recommended_models.json: fit.windows_igpu_shared_ram_fraction must be positive")
	}
	if doc.Fit.AppReserveMinGB <= 0 || doc.Fit.AppReserveFraction <= 0 {
		panic("recommended_models.json: fit.app_reserve_min_gb and fit.app_reserve_fraction must be positive")
	}
	if doc.Fit.LoomRuntimeFraction <= 0 {
		panic("recommended_models.json: fit.loom_runtime_fraction must be positive")
	}
	recommended, fitRule = doc.Models, doc.Fit
	// The ranked Fireworks list with its Evidence is RecommendedModels in
	// cloud.go; this JSON's Fireworks entries only label and group those rows in
	// the picker, and TestFireworksRecommendationsMatchTheRanking keeps the two
	// in the same order.
}

// RecommendedFor returns the recommendations for one provider, in list order.
func RecommendedFor(provider string) []Recommended {
	var out []Recommended
	for _, r := range recommended {
		if r.Provider == provider {
			out = append(out, r)
		}
	}
	return out
}

// LocalLabel is the name a local model id is shown under: its recommendation's
// label, a text-only twin's display name, else the id without "user.".
func LocalLabel(id string) string {
	if twin, ok := catalog.TextTwinRegistration(id); ok {
		return twin.DisplayName
	}
	for _, r := range RecommendedFor("local") {
		if r.Label != "" && (SameLocalID(id, r.ID) || SameLocalID(id, r.RegisterAs)) {
			return r.Label
		}
	}
	return strings.TrimPrefix(id, "user.")
}
