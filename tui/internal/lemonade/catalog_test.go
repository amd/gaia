// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Lemonade /system-info bodies, trimmed to the fields the fit check reads.
const (
	strixHalo128 = `{"Physical Memory":"128 GB","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":96.0,"virtual_mem_gb":15.8}],"metal":{"available":false}},"model_storage":{"free_bytes":900000000000}}`
	strixHalo64  = `{"Physical Memory":"64 GB","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":48.0,"virtual_mem_gb":7.9}]},"model_storage":{"free_bytes":900000000000}}`
	macM4        = `{"Physical Memory":"16 GB","devices":{"amd_gpu":[],"metal":{"available":true,"vram_gb":11.84}},"model_storage":{"free_bytes":19600000000}}`
	cpuOnly      = `{"Physical Memory":"32 GB","devices":{"amd_gpu":[]}}`
)

func capacityOf(t *testing.T, body string) Capacity {
	t.Helper()
	var info systemInfo
	if err := json.Unmarshal([]byte(body), &info); err != nil {
		t.Fatal(err)
	}
	c, err := capacityFrom(info)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func qwenFlash() Recommended {
	for _, r := range RecommendedFor("local") {
		if r.RegisterAs != "" {
			return r
		}
	}
	panic("no custom local recommendation")
}

func TestStrixHaloPoolIsVRAMPlusSharedMemory(t *testing.T) {
	c := capacityOf(t, strixHalo128)
	if c.MemorySource != "AMD iGPU" || c.MemoryGB < 111 || c.MemoryGB > 112 {
		t.Fatalf("capacity %+v", c)
	}
	if ok, why := c.Fit(qwenFlash().SizeGB, qwenFlash().KVCacheGB()); !ok {
		t.Fatalf("Qwen3.8 Flash must fit a 128 GB Strix Halo: %s", why)
	}
}

func TestQwenFlashDoesNotFitSmallerMachines(t *testing.T) {
	for name, body := range map[string]string{"strix halo 64": strixHalo64, "mac m4": macM4, "cpu 32": cpuOnly} {
		ok, why := capacityOf(t, body).Fit(qwenFlash().SizeGB, qwenFlash().KVCacheGB())
		if ok || !strings.Contains(why, "memory") {
			t.Errorf("%s: fits=%v reason=%q", name, ok, why)
		}
	}
}

func TestLargeDefaultFitsGPUsWithAbout42GB(t *testing.T) {
	var qwen *Recommended
	for _, r := range RecommendedFor("local") {
		if r.ID == "Qwen4-35B-A3B-GGUF" {
			r := r
			qwen = &r
		}
	}
	if qwen == nil {
		t.Fatal("Qwen4-35B-A3B-GGUF is not a local recommendation")
	}
	for name, tc := range map[string]struct {
		body string
		want bool
	}{
		"strix halo 128": {strixHalo128, true},
		"strix halo 64":  {strixHalo64, true},
		"48 GB dGPU":     {`{"Physical Memory":"64 GB","devices":{"amd_dgpu":[{"available":true,"vram_gb":48.0}]}}`, true},
		"32 GB dGPU":     {`{"Physical Memory":"64 GB","devices":{"amd_dgpu":[{"available":true,"vram_gb":32.0}]}}`, false},
		"24 GB dGPU":     {`{"Physical Memory":"64 GB","devices":{"nvidia_gpu":[{"available":true,"vram_gb":24.0}]}}`, false},
	} {
		if ok, why := capacityOf(t, tc.body).Fit(qwen.SizeGB, qwen.KVCacheGB()); ok != tc.want {
			t.Errorf("%s: fits=%v (%s), want %v", name, ok, why, tc.want)
		}
	}
}

func TestDiskIsPartOfFit(t *testing.T) {
	c := capacityOf(t, strixHalo128)
	c.DiskFreeGB = 40
	ok, why := c.Fit(qwenFlash().SizeGB, qwenFlash().KVCacheGB())
	if ok || !strings.Contains(why, "disk") {
		t.Fatalf("fits=%v reason=%q", ok, why)
	}
}

func TestNoMemoryReportedIsAnError(t *testing.T) {
	var info systemInfo
	_ = json.Unmarshal([]byte(`{"devices":{}}`), &info)
	if _, err := capacityFrom(info); err == nil {
		t.Fatal("a machine with no reported memory must not look empty")
	}
}

func TestEntriesPutRecommendationsFirstAndJudgeFit(t *testing.T) {
	models := []Model{
		{ID: "Zeta-GGUF", Size: 2, Labels: []string{"chat"}},
		{ID: "Gemma-4-E4B-it-GGUF", Size: 5.97, Downloaded: true, Labels: []string{"chat"}},
		{ID: "Huge-GGUF", Size: 200, Labels: []string{"chat"}},
		{ID: "Qwen3-Coder-Next-GGUF", Size: 48, Labels: []string{"chat", "coding"}},
	}
	entries := BuildEntries("local", models, capacityOf(t, macM4), nil, NPUVerdict{})
	if entries[0].Model.ID != "Qwen4-35B-A3B-GGUF" || entries[0].Listed || entries[0].Selectable() {
		t.Fatalf("the unlisted default should lead, unselectable on a 12 GB Mac: %+v", entries[0])
	}
	if entries[1].Model.ID != "Qwen3.8-Flash-Next-GGUF" || entries[1].Listed || entries[1].Selectable() {
		t.Fatalf("unlisted Qwen3.8 Flash should follow, unselectable on a 12 GB Mac: %+v", entries[1])
	}
	if entries[2].Model.ID != "Gemma-4-E4B-it-GGUF" || !entries[2].Selectable() {
		t.Fatalf("Gemma should follow and be selectable: %+v", entries[2])
	}
	byID := map[string]Entry{}
	for _, e := range entries {
		byID[e.Model.ID] = e
	}
	if byID["Qwen3-Coder-Next-GGUF"].Selectable() || byID["Huge-GGUF"].Selectable() {
		t.Fatal("models too big for the Mac were offered")
	}
	if !byID["Zeta-GGUF"].Selectable() || !byID["Zeta-GGUF"].NeedsDownload() {
		t.Fatal("a small model should download and be selectable")
	}
	last := entries[len(entries)-1]
	if last.Selectable() {
		t.Fatal("selectable rows must sort ahead of unselectable ones")
	}
}

func TestUnreadableMachineBlocksEveryDownload(t *testing.T) {
	models := []Model{{ID: "Tiny-GGUF", Size: 0.5, Labels: []string{"chat"}}, {ID: "Have-GGUF", Size: 9, Downloaded: true, Labels: []string{"chat"}}}
	for _, e := range BuildEntries("local", models, Capacity{}, fmt.Errorf("boom"), NPUVerdict{}) {
		if e.NeedsDownload() && e.Selectable() {
			t.Fatalf("%s downloadable without a fit check", e.Model.ID)
		}
		if e.Model.ID == "Have-GGUF" && !e.Selectable() {
			t.Fatal("an already downloaded model must stay selectable")
		}
	}
}

func TestFireworksKeepsItsSuggestionFirstAndHidesWhatTheAccountLacks(t *testing.T) {
	entries := BuildEntries("fireworks", []Model{{ID: "fireworks.z", Recipe: "cloud"}, {ID: TopRecommendation().ID, Recipe: "cloud"}}, Capacity{}, nil, NPUVerdict{})
	if len(entries) != 2 || entries[0].Model.ID != TopRecommendation().ID || !entries[0].Selectable() {
		t.Fatalf("suggested Fireworks model should lead: %+v", entries)
	}
	for _, e := range BuildEntries("fireworks", []Model{{ID: "fireworks.z", Recipe: "cloud"}}, Capacity{}, nil, NPUVerdict{}) {
		if e.Model.ID == TopRecommendation().ID {
			t.Fatal("a Fireworks model the account lacks was listed")
		}
	}
}

func TestPullRequestRegistersOnlyCustomModels(t *testing.T) {
	builtin := PullRequest(Entry{Model: Model{ID: "Gemma-4-E4B-it-GGUF"}})
	if _, ok := builtin["recipe"]; ok || builtin["model_name"] != "Gemma-4-E4B-it-GGUF" {
		t.Fatalf("built-in pull must go by name only (#1655): %v", builtin)
	}
	r := qwenFlash()
	custom := PullRequest(Entry{Model: Model{ID: r.ID}, Recommended: &r})
	if !strings.HasPrefix(custom["model_name"].(string), "user.") || custom["checkpoint"] != r.Checkpoint ||
		custom["recipe"] != "llamacpp" || custom["mmproj"] != "mmproj-F16.gguf" || custom["vision"] != true {
		t.Fatalf("custom registration incomplete: %v", custom)
	}
}

func TestPullRefusesAModelThatDoesNotFit(t *testing.T) {
	called := false
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { called = true }))
	defer s.Close()
	e := Entry{Model: Model{ID: "Huge-GGUF", Size: 200}, Listed: true, Reason: "needs ~222 GB"}
	if err := New(s.URL).Pull(context.Background(), e, nil); err == nil || called {
		t.Fatalf("pull of a non-fitting model reached Lemonade (err=%v)", err)
	}
}

func TestPullStreamsProgressAndSendsRegistration(t *testing.T) {
	var body map[string]any
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasSuffix(r.URL.Path, "/pull") {
			t.Errorf("path %s", r.URL.Path)
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		fmt.Fprint(w, "event: progress\ndata: {\"file_index\":1,\"total_files\":3,\"bytes_downloaded\":1000000000,\"bytes_total\":4000000000,\"percent\":25}\n\n")
		fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
	}))
	defer s.Close()
	r := qwenFlash()
	e := Entry{Model: Model{ID: r.ID}, Recommended: &r, Fits: true}
	var seen []PullProgress
	if err := New(s.URL).Pull(context.Background(), e, func(p PullProgress) { seen = append(seen, p) }); err != nil {
		t.Fatal(err)
	}
	if len(seen) != 1 || seen[0].Percent != 25 || body["checkpoint"] != r.Checkpoint {
		t.Fatalf("progress=%v body=%v", seen, body)
	}
}

func TestPullStreamErrorsAreReported(t *testing.T) {
	for name, stream := range map[string]string{
		"error event": "event: error\ndata: {\"error\":\"disk full\"}\n\n",
		"truncated":   "event: progress\ndata: {\"percent\":10}\n\n",
	} {
		err := readPullStream(strings.NewReader(stream), "X", nil)
		if err == nil {
			t.Errorf("%s: no error", name)
		}
		if name == "error event" && !strings.Contains(err.Error(), "disk full") {
			t.Errorf("error lost the server's reason: %v", err)
		}
	}
}

func TestCatalogListsUndownloadedChatModelsOnly(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"data":[
			{"id":"Gemma-4-E4B-it-GGUF","downloaded":true,"labels":["chat"],"size":5.97},
			{"id":"Qwen3-Coder-Next-GGUF","downloaded":false,"labels":["chat","coding"],"size":48},
			{"id":"LMX-Omni","recipe":"collection.omni","labels":["chat"]},
			{"id":"Whisper-Base","labels":["transcription"]},
			{"id":"embeddinggemma-300m-GGUF","labels":["custom","embeddings"]},
			{"id":"fireworks.glm","recipe":"cloud","labels":["chat"]}]}`)
	}))
	defer s.Close()
	entries, err := New(s.URL).Catalog(context.Background(), "local", capacityOf(t, strixHalo128), nil, NPUVerdict{})
	if err != nil {
		t.Fatal(err)
	}
	listed := map[string]bool{}
	for _, e := range entries {
		if e.Listed {
			listed[e.Model.ID] = true
		}
	}
	if !listed["Gemma-4-E4B-it-GGUF"] || !listed["Qwen3-Coder-Next-GGUF"] || len(listed) != 2 {
		t.Fatalf("listed %v", listed)
	}
}

func TestRecommendedBuiltinMissingFromLemonadeIsUnavailableNotTooBig(t *testing.T) {
	for _, e := range BuildEntries("local", nil, capacityOf(t, strixHalo128), nil, NPUVerdict{}) {
		if e.Model.ID != "Qwen3-Coder-Next-GGUF" {
			continue
		}
		if !e.Unavailable() || e.Selectable() || !strings.Contains(e.Reason, "does not offer") {
			t.Fatalf("missing built-in misreported: %+v", e)
		}
		return
	}
	t.Fatal("Qwen3 Coder Next recommendation missing")
}

func fixtureCapacity(t *testing.T, name string, physical string) (Capacity, error) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "hardware", name))
	if err != nil {
		t.Fatal(err)
	}
	var info systemInfo
	if err := json.Unmarshal(raw, &info); err != nil {
		t.Fatal(err)
	}
	if physical != "" {
		info.PhysicalMemory = physical
	}
	return capacityFrom(info)
}

func TestRealLemonadeReportsMatchThePythonRule(t *testing.T) {
	c, err := fixtureCapacity(t, "lemonade11_amd_igpu_linux.json", "")
	if err != nil || c.MemorySource != "AMD iGPU" || c.MemoryGB < 62.9 || c.MemoryGB > 63.1 {
		t.Fatalf("linux strix halo: %+v %v", c, err)
	}
	if c, err = fixtureCapacity(t, "lemonade11_metal_macos.json", ""); err != nil || c.MemorySource != "Apple GPU" {
		t.Fatalf("macos: %+v %v", c, err)
	}
	// A GPU without reported memory must not be judged on a big system RAM.
	if c, err = fixtureCapacity(t, "lemonade11_amd_dgpu_windows.json", "128 GB"); err == nil {
		t.Fatalf("judged a VRAM-less GPU on system RAM: %+v", c)
	}
}

func TestUnknownFitIsLabelledAsSuch(t *testing.T) {
	for _, e := range BuildEntries("local", []Model{{ID: "Tiny-GGUF", Size: 1, Labels: []string{"chat"}}}, Capacity{}, fmt.Errorf("boom"), NPUVerdict{}) {
		if e.Model.ID == "Tiny-GGUF" && (!e.FitUnknown || e.Selectable()) {
			t.Fatalf("%+v", e)
		}
	}
}

// The gateway picker opens on its first row, so the default is whatever leads.
func TestGatewayPickerLeadsWithDeepSeekV41Flash(t *testing.T) {
	models := []Model{
		{ID: "amd.Claude-Haiku-4.5", Recipe: "cloud"},
		{ID: "amd.DeepSeek-V4-Flash", Recipe: "cloud"},
		{ID: "amd.DeepSeek-V4.1-Flash", Recipe: "cloud"},
	}
	entries := BuildEntries("amd", models, Capacity{}, nil, NPUVerdict{})
	if len(entries) != 3 || entries[0].Model.ID != "amd.DeepSeek-V4.1-Flash" ||
		entries[0].Recommended == nil || !entries[0].Selectable() {
		t.Fatalf("first gateway row = %+v, want a selectable recommended DeepSeek-V4.1-Flash", entries[0])
	}
	for _, e := range entries[1:] {
		if e.Recommended != nil {
			t.Errorf("%s must not be recommended", e.Model.ID)
		}
	}
}

func npuEntry(entries []Entry, id string) *Entry {
	for i := range entries {
		if entries[i].Model.ID == id {
			return &entries[i]
		}
	}
	return nil
}

func TestAColdNPUPCIsOfferedGemmaBeforeLemonadeListsIt(t *testing.T) {
	entries := BuildEntries("local", nil, Capacity{MemoryGB: 8, DiskFreeGB: 500, NPUMemoryGB: 32}, nil, verdict(true, true, true))
	e := npuEntry(entries, "gemma4-it-e4b-FLM")
	if e == nil || !e.Selectable() || e.Listed || e.Featured() {
		t.Fatalf("cold NPU row: %+v", e)
	}
}

func TestAPCWithoutAnNPUDropsTheUnlistedNPURecommendation(t *testing.T) {
	entries := BuildEntries("local", nil, Capacity{MemoryGB: 64, DiskFreeGB: 500}, nil, verdict(false, false, true))
	if e := npuEntry(entries, "gemma4-it-e4b-FLM"); e != nil {
		t.Fatalf("a PC with no NPU must drop the unlisted recommendation: %+v", e)
	}
}

// #7975: every FLM build on the PC was offered, though only the ladder is proven.
func TestOnlyProvenNPUModelsAreOffered(t *testing.T) {
	flm := func(id string) Model {
		return Model{ID: id, Recipe: "flm", Downloaded: true, Labels: []string{"chat"}}
	}
	models := []Model{flm("gemma4-it-e4b-FLM"), flm("lfm2-1.2b-FLM"), flm("qwen3.5-4b-FLM"),
		{ID: "Tiny-GGUF", Downloaded: true, Labels: []string{"chat"}}}
	entries := BuildEntries("local", models, Capacity{MemoryGB: 64, DiskFreeGB: 500, NPUMemoryGB: 32}, nil, verdict(true, true, true))

	kept := OnlyProvenNPU(entries, []string{"QWEN3.5-4B-FLM"})

	for id, want := range map[string]bool{
		"gemma4-it-e4b-FLM": true, "lfm2-1.2b-FLM": false, "qwen3.5-4b-FLM": true, "Tiny-GGUF": true,
	} {
		if got := npuEntry(kept, id) != nil; got != want {
			t.Errorf("%s offered = %v, want %v", id, got, want)
		}
	}
}

func TestAnFLMModelIsJudgedOnSystemRAM(t *testing.T) {
	entries := BuildEntries("local", nil, Capacity{MemoryGB: 2, DiskFreeGB: 500, NPUMemoryGB: 32}, nil, verdict(true, true, true))
	if e := npuEntry(entries, "gemma4-it-e4b-FLM"); e == nil || !e.Fits {
		t.Fatalf("a small GPU pool must not refuse an NPU model: %+v", e)
	}
}

func TestChatLabelWinsOverAudioAndSingleTurnLoses(t *testing.T) {
	if !isChatModel(Model{ID: "gemma4-it-e4b-FLM", Labels: []string{"audio", "chat"}}) {
		t.Fatal("an omni FLM model is a chat model")
	}
	if isChatModel(Model{ID: "gemma4e-flash-e4b-FLM", Labels: []string{"chat", "single-turn"}}) {
		t.Fatal("a single-turn build cannot hold a conversation")
	}
}

// flmServer is Lemonade 2026.50.3's FLM backend: a plain install leaves it
// in afterPlain (the real one can answer success and keep an older FLM); a
// forced one leaves it in afterForce, or fails with forceErr. A pull 400s
// unless FLM is installed.
type flmServer struct {
	state, afterPlain, afterForce, forceErr string
	installs                                []map[string]any
	pulls                                   int
}

func (f *flmServer) handler(t *testing.T) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/system-info"):
			fmt.Fprintf(w, `{"recipes":{"flm":{"backends":{"npu":{"state":%q,"version":"v1.0.7",`+
				`"release_url":"https://github.com/ROCm/FastFlowLM/releases/tag/v1.0.14"}}}}}`, f.state)
		case strings.HasSuffix(r.URL.Path, "/install"):
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			f.installs = append(f.installs, body)
			if body["force"] == true {
				if f.forceErr != "" {
					w.WriteHeader(http.StatusInternalServerError)
					// The shape Lemonade 2026.50.3 sends for a failed install.
					fmt.Fprintf(w, `{"error":%q}`, f.forceErr)
					return
				}
				f.state = f.afterForce
			} else {
				f.state = f.afterPlain
			}
			fmt.Fprint(w, `{"status":"success"}`)
		case strings.HasSuffix(r.URL.Path, "/pull"):
			f.pulls++
			if f.state != "installed" {
				w.WriteHeader(http.StatusBadRequest)
				fmt.Fprint(w, `{"error":{"message":"the model name must include the user namespace"}}`)
				return
			}
			fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
		}
	}
}

func pullNPU(t *testing.T, f *flmServer) error {
	t.Helper()
	s := httptest.NewServer(f.handler(t))
	defer s.Close()
	rec := Recommended{ID: "gemma4-it-e4b-FLM", Provider: "local", Device: "npu"}
	e := Entry{Model: Model{ID: rec.ID}, Recommended: &rec, Fits: true}
	return New(s.URL).Pull(context.Background(), e, nil)
}

func TestADeferredNPUUpdateIsForcedSoTheModelDownloads(t *testing.T) {
	f := &flmServer{state: "update_required", afterPlain: "update_required", afterForce: "installed"}
	if err := pullNPU(t, f); err != nil {
		t.Fatal(err)
	}
	if len(f.installs) != 2 || f.installs[0]["force"] != nil || f.installs[1]["force"] != true {
		t.Fatalf("want a plain install then a forced one: %v", f.installs)
	}
	if f.pulls != 1 {
		t.Fatalf("pulls = %d", f.pulls)
	}
}

func TestAnNPUUpdateThatTakesIsNotForced(t *testing.T) {
	f := &flmServer{state: "update_required", afterPlain: "installed"}
	if err := pullNPU(t, f); err != nil {
		t.Fatal(err)
	}
	if len(f.installs) != 1 {
		t.Fatalf("installs: %v", f.installs)
	}
}

func TestAnNPURuntimeStillStaleSaysWhyWithoutPulling(t *testing.T) {
	f := &flmServer{state: "update_required", afterPlain: "update_required", afterForce: "update_required"}
	err := pullNPU(t, f)
	if err == nil || !strings.Contains(err.Error(), "couldn't update it") ||
		!strings.Contains(err.Error(), "releases/tag/v1.0.14") || strings.Contains(err.Error(), "namespace") {
		t.Fatalf("err = %v", err)
	}
	if f.pulls != 0 || len(f.installs) != 2 {
		t.Fatalf("pulls = %d, installs = %v", f.pulls, f.installs)
	}
}

func TestAForcedNPUDownloadFailureNamesTheRealError(t *testing.T) {
	f := &flmServer{state: "update_required", afterPlain: "update_required",
		forceErr: "Failed to download flm.exe - Couldn't connect to server (CURL code: 7)"}
	err := pullNPU(t, f)
	if err == nil || !strings.Contains(err.Error(), "CURL code: 7") {
		t.Fatalf("err = %v", err)
	}
	if f.pulls != 0 {
		t.Fatal("pull after a failed install")
	}
}

func TestAColdPullInstallsTheBackendFirstThenGoesByName(t *testing.T) {
	var order []string
	var install, pull map[string]any
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/system-info"):
			fmt.Fprint(w, `{"recipes":{"flm":{"backends":{"npu":{"state":"installed"}}}}}`)
		case strings.HasSuffix(r.URL.Path, "/install"):
			order = append(order, "install")
			_ = json.NewDecoder(r.Body).Decode(&install)
			fmt.Fprint(w, `{"status":"success"}`)
		case strings.HasSuffix(r.URL.Path, "/pull"):
			order = append(order, "pull")
			_ = json.NewDecoder(r.Body).Decode(&pull)
			fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
		}
	}))
	defer s.Close()
	rec := Recommended{ID: "gemma4-it-e4b-FLM", Provider: "local", Device: "npu"}
	e := Entry{Model: Model{ID: rec.ID}, Recommended: &rec, Fits: true}
	if err := New(s.URL).Pull(context.Background(), e, nil); err != nil {
		t.Fatal(err)
	}
	if strings.Join(order, ",") != "install,pull" {
		t.Fatalf("order: %v", order)
	}
	if install["recipe"] != "flm" || install["backend"] != "npu" {
		t.Fatalf("install body: %v", install)
	}
	if _, ok := pull["recipe"]; ok || pull["model_name"] != rec.ID {
		t.Fatalf("built-in pull must go by name only (#1655): %v", pull)
	}
}

func TestAListedFLMModelSkipsTheInstall(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/install") {
			t.Error("the backend is in: Lemonade already lists the model")
		}
		fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
	}))
	defer s.Close()
	e := Entry{Model: Model{ID: "gemma4-it-e4b-FLM", Recipe: "flm"}, Listed: true, Fits: true}
	if err := New(s.URL).Pull(context.Background(), e, nil); err != nil {
		t.Fatal(err)
	}
}

func TestAFailedBackendInstallStopsThePull(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/pull") {
			t.Error("pull after a failed install")
		}
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer s.Close()
	rec := Recommended{ID: "gemma4-it-e4b-FLM", Provider: "local", Device: "npu"}
	e := Entry{Model: Model{ID: rec.ID}, Recommended: &rec, Fits: true}
	if err := New(s.URL).Pull(context.Background(), e, nil); err == nil || !strings.Contains(err.Error(), "NPU backend") {
		t.Fatalf("err = %v", err)
	}
}

func TestAnAddedFLMRowSurvivesAPCWithoutAnNPU(t *testing.T) {
	rec := Recommended{ID: "qwen3.5-4b-FLM", Provider: "local", Device: "npu", Custom: true, SizeGB: 5}
	entries := BuildEntries("local", nil, Capacity{MemoryGB: 64, DiskFreeGB: 500}, nil, NPUVerdict{}, rec)
	e := npuEntry(entries, rec.ID)
	if e == nil || e.Fits {
		t.Fatalf("an added row must stay, so it can be removed, and must not fit: %+v", e)
	}
}

func TestTheBackendInstallIsNotBoundByTheShortClientTimeout(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/install"):
			time.Sleep(150 * time.Millisecond)
			fmt.Fprint(w, `{"status":"success"}`)
		case strings.HasSuffix(r.URL.Path, "/system-info"):
			fmt.Fprint(w, `{"recipes":{"flm":{"backends":{"npu":{"state":"installed"}}}}}`)
		default:
			fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
		}
	}))
	defer s.Close()
	c := New(s.URL)
	c.HTTP.Timeout = 50 * time.Millisecond
	rec := Recommended{ID: "gemma4-it-e4b-FLM", Provider: "local", Device: "npu"}
	e := Entry{Model: Model{ID: rec.ID}, Recommended: &rec, Fits: true}
	if err := c.Pull(context.Background(), e, nil); err != nil {
		t.Fatal(err)
	}
}
