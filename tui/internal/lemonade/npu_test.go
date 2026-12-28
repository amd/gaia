// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// Lemonade /system-info bodies for the two NPU target PCs, plus one without.
const (
	haloNPU    = `{"OS Version":"Linux-7.0.0-31-generic","Physical Memory":"62.40 GB","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":64.0,"virtual_mem_gb":32.0}],"amd_npu":{"available":true,"family":"XDNA2"}},"model_storage":{"free_bytes":900000000000}}`
	laptopNPU  = `{"Physical Memory":"16 GB","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":0.5,"virtual_mem_gb":7.7}],"amd_npu":{"available":true}},"model_storage":{"free_bytes":200000000000}}`
	npuMissing = `{"Physical Memory":"64 GB","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":32.0}],"amd_npu":{"available":false}},"model_storage":{"free_bytes":900000000000}}`
)

func flmCatalog() []Model {
	return []Model{
		{ID: "qwen3.6-moe-35b-a3b-FLM", Recipe: "flm", Size: 22.1, Labels: []string{"vision", "tool-calling", "chat"}},
		{ID: "gemma4-it-e4b-FLM", Recipe: "flm", Size: 9.1, Labels: []string{"audio", "vision", "tool-calling", "chat"}},
		{ID: "gemma4-it-e2b-FLM", Recipe: "flm", Size: 6.0, Labels: []string{"chat"}},
	}
}

func entriesByID(entries []Entry) map[string]Entry {
	out := map[string]Entry{}
	for _, e := range entries {
		out[e.Model.ID] = e
	}
	return out
}

// Mirrors tests/unit/test_npu_twin_models.py: the NPU's memory is the RAM Linux
// sees, and the GPU pool is left as it was.
func TestNPUMemoryIsTheRAMLinuxSees(t *testing.T) {
	c := capacityOf(t, haloNPU)
	if c.NPUMemoryGB != 62.4 || c.MemorySource != "AMD iGPU" {
		t.Fatalf("got NPU %.1f GB, pool %q", c.NPUMemoryGB, c.MemorySource)
	}
	if npu, ok := c.NPU(); !ok || npu.MemoryGB != 62.4 || npu.MemorySource != "NPU, system RAM" {
		t.Fatalf("NPU view: %+v ok=%v", npu, ok)
	}
	if _, ok := capacityOf(t, npuMissing).NPU(); ok {
		t.Fatal("an unavailable NPU must have no NPU capacity")
	}
}

func TestOnlyGemmaIsRecommendedAsAnNPUModel(t *testing.T) {
	// Qwen3.6's FLM build was too slow per agent turn to recommend. Qwen4's is
	// offered untested, and only once Lemonade lists it.
	want := map[string]bool{"gemma4-it-e4b-FLM": true}
	for _, r := range RecommendedFor("local") {
		if r.Device == "npu" && r.ListedOnly {
			if r.ID != qwen4NPU {
				t.Fatalf("unexpected untested NPU model %s", r.ID)
			}
			continue
		}
		if r.Device == "npu" && !want[r.ID] {
			t.Fatalf("unexpected NPU recommendation %s", r.ID)
		}
		delete(want, r.ID)
	}
	if len(want) != 0 {
		t.Fatalf("missing NPU recommendations: %v", want)
	}
}

func TestBigNPUPCIsOfferedGemma(t *testing.T) {
	by := entriesByID(BuildEntries("local", flmCatalog(), capacityOf(t, haloNPU), nil, verdict(true, true, true)))
	if e := by["gemma4-it-e4b-FLM"]; !e.Selectable() || !e.OnNPU() || e.Recommended == nil {
		t.Fatalf("Gemma NPU should be a selectable NPU recommendation: %+v", e)
	}
	if e := by["qwen3.6-moe-35b-a3b-FLM"]; e.Recommended != nil {
		t.Fatalf("Qwen NPU must not be recommended: %+v", e)
	}
}

const qwen4NPU = "qwen4-35b-a3b-FLM"

func qwen4NPUListed() []Model {
	return append(flmCatalog(), Model{ID: qwen4NPU, Recipe: "flm", Size: 25.0, Labels: []string{"vision", "tool-calling", "chat"}})
}

// Mirrors tests/unit/test_npu_twin_models.py: Qwen4 on the NPU is an option
// with the other models, never under Recommended.
func TestQwen4NPUIsAnOptionOnABigNPUPCOnceLemonadeListsIt(t *testing.T) {
	big := Capacity{MemoryGB: 64, MemorySource: "AMD iGPU", DiskFreeGB: 900, NPUMemoryGB: 62.4}
	e, ok := entriesByID(BuildEntries("local", qwen4NPUListed(), big, nil, verdict(true, true, true)))[qwen4NPU]
	if !ok || !e.OnNPU() || e.Recommended == nil || e.Featured() {
		t.Fatalf("Qwen4 NPU should be a listed NPU option: %+v", e)
	}
	if !e.Selectable() || !e.NeedsDownload() {
		t.Fatalf("Qwen4 NPU should fit 62.4 GB of NPU RAM and download first: %+v", e)
	}
}

// Mirrors tests/unit/test_npu_twin_models.py: GAIA's evals haven't run on it,
// so it waits for Experimental backends, tagged Untested backend, unless the
// user already chose it.
func TestQwen4NPUWaitsForExperimentalBackends(t *testing.T) {
	big := Capacity{MemoryGB: 64, MemorySource: "AMD iGPU", DiskFreeGB: 900, NPUMemoryGB: 62.4}
	entries := BuildEntries("local", qwen4NPUListed(), big, nil, verdict(true, true, true))
	e := entriesByID(entries)[qwen4NPU]
	if !e.BackendUntested() {
		t.Fatalf("Qwen4 NPU must carry the Untested backend tag: %+v", e)
	}
	if g := entriesByID(entries)["gemma4-it-e4b-FLM"]; g.BackendUntested() {
		t.Fatalf("Gemma NPU is proven: %+v", g)
	}
	if _, ok := entriesByID(OnlyTestedEngines(entries, nil, false))[qwen4NPU]; ok {
		t.Fatal("Qwen4 NPU offered with Experimental backends off")
	}
	if _, ok := entriesByID(OnlyTestedEngines(entries, nil, false))["gemma4-it-e4b-FLM"]; !ok {
		t.Fatal("Gemma NPU must stay offered with Experimental backends off")
	}
	if _, ok := entriesByID(OnlyTestedEngines(entries, nil, true))[qwen4NPU]; !ok {
		t.Fatal("Qwen4 NPU must be offered with Experimental backends on")
	}
	if _, ok := entriesByID(OnlyTestedEngines(entries, []string{"user." + qwen4NPU}, false))[qwen4NPU]; !ok {
		t.Fatal("a Qwen4 NPU the user already chose must stay listed")
	}
}

// Lemonade before 2026.51.5 has no such model, so the pull could only fail.
func TestQwen4NPUIsNotOfferedUntilLemonadeListsIt(t *testing.T) {
	for name, models := range map[string][]Model{"backend not in": nil, "older Lemonade": flmCatalog()} {
		by := entriesByID(BuildEntries("local", models, capacityOf(t, haloNPU), nil, verdict(true, true, true)))
		if e, ok := by[qwen4NPU]; ok {
			t.Fatalf("%s: Qwen4 NPU offered though Lemonade does not list it: %+v", name, e)
		}
		if _, ok := by["gemma4-it-e4b-FLM"]; !ok {
			t.Fatalf("%s: Gemma NPU must still be offered", name)
		}
	}
}

// Lemonade lists the 25 GB the NPU loads; the model also reads 22 GB from disk,
// so GAIA's own 45 GB is what must fit, in memory and on disk.
func TestQwen4NPUIsRefusedBelowA64GBPC(t *testing.T) {
	for _, npuGB := range []float64{15.5, 32, 48} {
		c := Capacity{MemoryGB: 16, MemorySource: "AMD iGPU", DiskFreeGB: 900, NPUMemoryGB: npuGB}
		e, ok := entriesByID(BuildEntries("local", qwen4NPUListed(), c, nil, verdict(true, true, true)))[qwen4NPU]
		if !ok || e.Selectable() || e.Reason == "" {
			t.Fatalf("%.1f GB of NPU RAM: Qwen4 NPU must be refused with a reason: %+v", npuGB, e)
		}
	}
}

func TestQwen4NPUDownloadIsCheckedAt45GB(t *testing.T) {
	e := entriesByID(BuildEntries("local", qwen4NPUListed(), capacityOf(t, haloNPU), nil, verdict(true, true, true)))[qwen4NPU]
	if e.SizeGB() != 45 {
		t.Fatalf("download size = %.1f GB, want GAIA's 45, not Lemonade's 25", e.SizeGB())
	}
	short := Capacity{MemoryGB: 64, MemorySource: "AMD iGPU", DiskFreeGB: 30, NPUMemoryGB: 62.4}
	e = entriesByID(BuildEntries("local", qwen4NPUListed(), short, nil, verdict(true, true, true)))[qwen4NPU]
	if e.Selectable() {
		t.Fatalf("30 GB of free disk cannot take a 45 GB download: %+v", e)
	}
}

// #12032: a download that fits but nearly fills the drive stays selectable, with a warning.
func TestADownloadThatNearlyFillsTheDriveIsNoted(t *testing.T) {
	for _, c := range []struct {
		freeGB float64
		want   string
	}{
		{45.1, "Downloading it leaves only 100 MB free on the model drive. Free 9.9 GB to keep 10 GB spare."},
		{55, ""},
		{-1, ""},
	} {
		pc := Capacity{MemoryGB: 64, MemorySource: "AMD iGPU", DiskFreeGB: c.freeGB, NPUMemoryGB: 62.4}
		e := entriesByID(BuildEntries("local", qwen4NPUListed(), pc, nil, verdict(true, true, true)))[qwen4NPU]
		if !e.Selectable() || e.LowDisk != c.want {
			t.Errorf("%.1f GB free: selectable = %v, note = %q, want %q", c.freeGB, e.Selectable(), e.LowDisk, c.want)
		}
	}
}

func TestSmallNPULaptopIsOfferedGemmaOnly(t *testing.T) {
	by := entriesByID(BuildEntries("local", flmCatalog(), capacityOf(t, laptopNPU), nil, verdict(true, true, true)))
	if !by["gemma4-it-e4b-FLM"].Selectable() {
		t.Fatalf("Gemma NPU should fit 15.5 GB of NPU RAM: %+v", by["gemma4-it-e4b-FLM"])
	}
}

func TestNoNPUBlocksEveryFLMModelWithAReason(t *testing.T) {
	for _, e := range BuildEntries("local", flmCatalog(), capacityOf(t, npuMissing), nil, verdict(false, false, true)) {
		if !e.OnNPU() {
			continue
		}
		if e.Selectable() || e.Reason != "runs on a Ryzen AI NPU, and Lemonade reports none on this PC" {
			t.Fatalf("%s offered on a PC with no NPU: %+v", e.Model.ID, e)
		}
	}
}

// Downloaded skips the download checks, not the readiness check: on a ready
// NPU it stays selectable even when memory alone would refuse it, and the
// not-ready and unknown cases are covered in catalog_verdict_test.go.
func TestDownloadedFLMModelStaysSelectableOnAReadyNPU(t *testing.T) {
	models := flmCatalog()
	models[0].Downloaded = true
	tight := Capacity{MemoryGB: 40, MemorySource: "AMD iGPU", DiskFreeGB: 500, NPUMemoryGB: 8}
	by := entriesByID(BuildEntries("local", models, tight, nil, verdict(true, true, true)))
	if !by["qwen3.6-moe-35b-a3b-FLM"].Selectable() {
		t.Fatal("a downloaded model is never blocked by the fit check")
	}
}

// A confirmed-absent NPU is not an option to explain, so the unlisted
// recommendation is hidden. Lemonade hides FLM models until its NPU backend is
// installed; Pull installs it.
func TestAnNPURecommendationIsHiddenOnAConfirmedAbsentNPU(t *testing.T) {
	by := entriesByID(BuildEntries("local", nil, capacityOf(t, npuMissing), nil, verdict(false, false, true)))
	if e, ok := by["gemma4-it-e4b-FLM"]; ok {
		t.Fatalf("a PC with no NPU must not show the recommendation: %+v", e)
	}
}

// A ready NPU keeps the recommendation, even before Lemonade lists the model.
func TestAnNPURecommendationIsShownOnAReadyNPU(t *testing.T) {
	by := entriesByID(BuildEntries("local", nil, capacityOf(t, haloNPU), nil, verdict(true, true, true)))
	e, ok := by["gemma4-it-e4b-FLM"]
	if !ok || !e.Selectable() || !e.NeedsDownload() || e.Reason != "" {
		t.Fatalf("%s on an NPU PC without the backend: %+v", "gemma4-it-e4b-FLM", e)
	}
}

func TestSingleTurnFLMBuildsAreNotChatOptions(t *testing.T) {
	if isChatModel(Model{ID: "gemma4e-flash-e4b-FLM", Recipe: "flm", Labels: []string{"vision", "single-turn", "chat"}}) {
		t.Fatal("a single-turn model cannot hold a conversation")
	}
	if !isChatModel(Model{ID: "gemma4-it-e4b-FLM", Recipe: "flm", Labels: []string{"audio", "vision", "chat"}}) {
		t.Fatal("the NPU twin must stay a chat option")
	}
}

// The NPU model is an option the user picks, never shown as a recommendation.
func TestNPUModelIsListedWithTheOtherModelsNotRecommended(t *testing.T) {
	gpu := Model{ID: "Gemma-4-E4B-it-GGUF", Size: 5.97, Labels: []string{"chat"}}
	entries := BuildEntries("local", append([]Model{gpu}, flmCatalog()...), capacityOf(t, haloNPU), nil, verdict(true, true, true))
	seenOther := false
	for _, e := range entries {
		if e.Model.ID == "gemma4-it-e4b-FLM" {
			if e.Featured() || !seenOther {
				t.Fatalf("Gemma NPU must sit with the other models: %+v", e)
			}
			return
		}
		if !e.Featured() {
			seenOther = true
		}
	}
	t.Fatal("Gemma NPU missing")
}

// The switch check must agree with the picker: an omni NPU model is chat.
func TestDownloadedOmniNPUModelIsALocalChatModel(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"data":[`+
			`{"id":"gemma4-it-e4b-FLM","recipe":"flm","downloaded":true,"labels":["audio","vision","tool-calling","chat"]},`+
			`{"id":"Whisper-Large-v3-Turbo","recipe":"whispercpp","downloaded":true,"labels":["audio","transcription"]},`+
			`{"id":"user.custom-GGUF","recipe":"llamacpp","downloaded":true}]}`)
	}))
	defer s.Close()
	models, err := New(s.URL+"/v1").Models(context.Background(), "local")
	if err != nil {
		t.Fatal(err)
	}
	var ids []string
	for _, m := range models {
		ids = append(ids, m.ID)
	}
	if strings.Join(ids, ",") != "gemma4-it-e4b-FLM,user.custom-GGUF" {
		t.Fatalf("local chat models = %v", ids)
	}
}

func TestNPUModelPullsByNameOnly(t *testing.T) {
	// Lemonade lists *-FLM models from `flm list` as built-ins: a recipe or
	// checkpoint turns the pull into a registration that 400s (#1655).
	for _, r := range RecommendedFor("local") {
		if r.Device != "npu" {
			continue
		}
		r := r
		body := PullRequest(Entry{Model: Model{ID: r.ID, Recipe: "flm"}, Recommended: &r})
		if len(body) != 2 || body["model_name"] != r.ID || body["stream"] != true {
			t.Fatalf("%s: pull must go by name only, got %v", r.ID, body)
		}
	}
}

// Mirrors tests/unit/test_flm_models.py: a Windows Lemonade reports installed
// RAM, so the carve-out comes off; Linux's MemTotal is already without it.
func TestNPUMemoryTakesTheCarveOutOffOnlyOnWindows(t *testing.T) {
	const apu = `{"OS Version":%q,"Physical Memory":"%s","devices":{"amd_igpu":{"available":true,"vram_gb":16.0},"amd_npu":{"available":true}}}`
	for _, tc := range []struct {
		os, physical string
		want         float64
	}{
		{"Windows 11 Pro 24H2", "64.00 GB", 48},
		{"Linux-6.14.0-ubuntu-24.04", "48.00 GB", 48},
		{"Windows 11 Pro 24H2", "16.00 GB", 0},
	} {
		if got := capacityOf(t, fmt.Sprintf(apu, tc.os, tc.physical)).NPUMemoryGB; got != tc.want {
			t.Errorf("%s, %s: NPU memory %.1f GB, want %.1f", tc.os, tc.physical, got, tc.want)
		}
	}
}
