// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package providers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/setupapi/setupapitest"
)

// The catalog reads the plan's verdict, with the server's words for each
// problem, and a plan that cannot be read is unknown rather than absent.
func TestTheCatalogReadsThePlansVerdict(t *testing.T) {
	plan := setupapi.Plan{NPU: &setupapi.NPU{
		Present: true,
		Problems: []setupapi.NPUProblem{{
			Code:  "memlock",
			Title: "Locked-memory limit is too low.",
			Fix:   "Raise the limit.",
		}},
	}}
	got := npuVerdict(readSetupPlan(context.Background(), &setupapitest.Fake{P: plan}))
	want := lemonade.NPUVerdict{Present: true, Known: true, Reasons: []string{"Locked-memory limit is too low. Raise the limit"}}
	if !got.Known || got.Present != want.Present || got.Ready != want.Ready || len(got.Reasons) != 1 || got.Reasons[0] != want.Reasons[0] {
		t.Fatalf("got %+v", got)
	}
}

// An unreadable plan must not read as an absent NPU: the verdict it produces
// says unknown, and the memory rule keeps a model that fits selectable.
func TestAnUnreadablePlanIsUnknownNotAbsent(t *testing.T) {
	got := npuVerdict(readSetupPlan(context.Background(), &setupapitest.Fake{PlanErr: errors.New("daemon down")}))
	if got.Known {
		t.Fatal("a plan that failed to read is not known")
	}
	models := []lemonade.Model{{ID: "gemma4-it-e4b-FLM", Recipe: "flm", Size: 9.1, Labels: []string{"chat"}}}
	var row *lemonade.Entry
	entries := lemonade.BuildEntries("local", models, lemonade.Capacity{MemoryGB: 96, DiskFreeGB: 500, NPUMemoryGB: 64}, nil, got)
	for i, e := range entries {
		if e.Model.ID == "gemma4-it-e4b-FLM" {
			row = &entries[i]
		}
	}
	if row == nil || !row.Selectable() {
		t.Fatalf("an unread plan must keep the memory verdict: %+v", row)
	}
	if strings.Contains(row.Reason, "reports none") {
		t.Fatalf("an unread plan must not claim absence, got %q", row.Reason)
	}
}

// A daemon older than v0.25.4 sends no "npu" field. That is unknown, not
// absent, so a downloaded FLM model stays selectable where memory permits.
func TestAnOlderPlanWithoutAnNPUFieldLeavesADownloadedFLMModelSelectable(t *testing.T) {
	var plan setupapi.Plan
	if err := json.Unmarshal([]byte(`{"catalog":[],"models":[]}`), &plan); err != nil {
		t.Fatalf("decode a plan from an older daemon: %v", err)
	}
	if plan.NPU != nil {
		t.Fatal("an older daemon's plan must leave the NPU unknown")
	}
	got := npuVerdict(readSetupPlan(context.Background(), &setupapitest.Fake{P: plan}))
	if got.Known {
		t.Fatal("a missing npu field is not a known verdict")
	}
	models := []lemonade.Model{{ID: "gemma4-it-e4b-FLM", Recipe: "flm", Downloaded: true, Labels: []string{"chat"}}}
	entries := lemonade.BuildEntries("local", models, lemonade.Capacity{MemoryGB: 96, DiskFreeGB: 500, NPUMemoryGB: 64}, nil, got)
	var row *lemonade.Entry
	for i, e := range entries {
		if e.Model.ID == "gemma4-it-e4b-FLM" {
			row = &entries[i]
		}
	}
	if row == nil || !row.Selectable() {
		t.Fatalf("a downloaded FLM model must stay selectable on an older daemon: %+v", row)
	}
}

func TestProviderShowsMemoryLeftForModels(t *testing.T) {
	for ram, want := range map[float64]string{16: "6.4 GB", 8: "0.0 GB"} {
		c := lemonade.Capacity{MemoryGB: 9, MemorySource: "AMD iGPU", InstalledRAMGB: ram}
		if got := modelMemoryLine(c); got != "This PC: "+want+" for models (AMD iGPU)" {
			t.Errorf("on %.0f GB RAM: %s", ram, got)
		}
	}
}

func TestProviderUsesThePlansFloorFitBeforeAndAfterDownload(t *testing.T) {
	const id = "Qwen3.5-2B-GGUF"
	pool := lemonade.Capacity{MemoryGB: 9, MemorySource: "AMD iGPU", InstalledRAMGB: 16, DiskFreeGB: 500}
	plan := setupapi.Plan{Catalog: []setupapi.CatalogEntry{{
		ID: id, Fits: setupapitest.Bool(true), Tight: true,
	}}}
	for _, installed := range []bool{false, true} {
		models := []lemonade.Model{{ID: id, Recipe: "llamacpp", Downloaded: installed}}
		rows := lemonade.BuildEntries("local", models, pool, nil, lemonade.NPUVerdict{})
		applyFloorFit(rows, plan)
		found := false
		for _, row := range rows {
			if row.Model.ID == id {
				found = true
				if !row.Tight || !row.Selectable() || row.Featured() || !strings.Contains(entryStatus(row), "tight") {
					t.Fatalf("expected a selectable tight model, got %+v", row)
				}
			}
		}
		if !found {
			t.Fatal("the local floor model disappeared")
		}
	}
}

func TestProviderPlanCannotOverruleADiskShortfall(t *testing.T) {
	const id = "Qwen3.5-2B-GGUF"
	pool := lemonade.Capacity{MemoryGB: 9, MemorySource: "AMD iGPU", InstalledRAMGB: 16, DiskFreeGB: 0}
	rows := lemonade.BuildEntries("local", []lemonade.Model{{ID: id, Recipe: "llamacpp"}}, pool, nil, lemonade.NPUVerdict{})
	applyFloorFit(rows, setupapi.Plan{Catalog: []setupapi.CatalogEntry{{
		ID: id, Fits: setupapitest.Bool(true), Tight: true,
	}}})
	for _, row := range rows {
		if row.Model.ID == id {
			if row.Selectable() || row.Tight || !strings.Contains(row.Reason, "disk") {
				t.Fatalf("lost local disk verdict: %+v", row)
			}
			return
		}
	}
	t.Fatal("the local floor model disappeared")
}

// A cloud catalog never needs the NPU verdict, so it must not read the plan or
// attach to the daemon for it.
func TestCloudCatalogDoesNotReadTheNPUPlan(t *testing.T) {
	reads := 0
	restore := newSetupAPI
	t.Cleanup(func() { newSetupAPI = restore })
	newSetupAPI = func() setupapi.API {
		reads++
		return &setupapitest.Fake{}
	}
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"data":[]}`)
	}))
	defer s.Close()
	loadCatalog(context.Background(), lemonade.New(s.URL), "fireworks")
	if reads != 0 {
		t.Fatalf("read the NPU plan %d times for a cloud catalog", reads)
	}
}
