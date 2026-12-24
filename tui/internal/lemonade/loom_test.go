// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"slices"
	"strings"
	"testing"
)

const (
	loomUDQ4 = "Qwen4-35B-A3B-UD-Q4_K_XL-Loom"
	loomQ4KM = "Qwen4-35B-A3B-Loom"
)

// A 128 GB Strix Halo whose Lemonade reports Loom's backend in the given state.
func halo128(loomState string) string {
	return `{"Physical Memory":"128 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":64.0,"virtual_mem_gb":32.0}]},"model_storage":{"free_bytes":500e9},"recipes":{"loom":{"backends":{"hrx":{"state":"` + loomState + `"}}}}}`
}

func loomRow(entries []Entry) *Entry {
	for i := range entries {
		if entries[i].Model.ID == loomUDQ4 {
			return &entries[i]
		}
	}
	return nil
}

// Qwen4 on Loom may crash mid-chat, so it is offered tagged Experimental and
// kept out of "Recommended", where Qwen4 on llama.cpp leads.
func TestQwen4OnLoomIsOfferedAsExperimentalWhereLoomRuns(t *testing.T) {
	listed := []Model{
		{ID: loomUDQ4, Recipe: "loom", Size: 39.2},
		{ID: "Qwen4-35B-A3B-GGUF", Recipe: "llamacpp", Size: 37.1},
	}
	entries := BuildEntries("local", listed, capacityOf(t, halo128("installable")), nil, NPUVerdict{})
	row := loomRow(entries)
	if row == nil || !row.Fits || row.Tight {
		t.Fatalf("Qwen4 on Loom on a 128 GB Strix Halo: %+v", row)
	}
	if row.BackendUntested() {
		t.Fatal("GAIA's Loom model must not be tagged Untested backend")
	}
	if !row.Experimental() || row.Featured() {
		t.Fatalf("Qwen4 on Loom must be Experimental and not Recommended: %+v", *row)
	}
	if first := entries[0]; first.Model.ID != "Qwen4-35B-A3B-GGUF" || !first.Featured() || first.Experimental() {
		t.Fatalf("first row %+v, want Qwen4 on llama.cpp under Recommended", first)
	}
}

// The experimental flag lives in recommended_models.json; only Qwen4's Q4 Loom builds have it.
func TestOnlyQwen4sQ4LoomBuildsAreExperimental(t *testing.T) {
	for _, r := range recommended {
		if r.Experimental != (r.ID == loomUDQ4 || r.ID == loomQ4KM) {
			t.Errorf("%s: experimental = %v", r.ID, r.Experimental)
		}
	}
}

func TestQwen4OnLoomIsNoOptionWhereLoomCannotRun(t *testing.T) {
	listed := []Model{{ID: loomUDQ4, Recipe: "loom", Size: 39.2}}
	if row := loomRow(BuildEntries("local", listed, capacityOf(t, halo128("unsupported")), nil, NPUVerdict{})); row != nil {
		t.Fatalf("listed on a PC whose GPU runs no Loom backend: %+v", *row)
	}
	silent := `{"Physical Memory":"128 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":64.0,"virtual_mem_gb":32.0}]},"model_storage":{"free_bytes":500e9}}`
	if row := loomRow(BuildEntries("local", listed, capacityOf(t, silent), nil, NPUVerdict{})); row != nil {
		t.Fatalf("listed although Lemonade reports no Loom backend: %+v", *row)
	}
	if row := loomRow(BuildEntries("local", nil, capacityOf(t, halo128("installable")), nil, NPUVerdict{})); row != nil {
		t.Fatalf("listed although this Lemonade does not offer it: %+v", *row)
	}
}

// A 64 GB Strix Halo runs Loom, but the ~50 GB it is charged leaves other apps too
// little, so the row is offered and marked tight or not fitting, never a quiet fit.
func TestQwen4OnLoomIsNoQuietFitOnA64GBStrixHalo(t *testing.T) {
	halo64 := `{"Physical Memory":"64 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":32.0,"virtual_mem_gb":16.0}]},"model_storage":{"free_bytes":500e9},"recipes":{"loom":{"backends":{"hrx":{"state":"installable"}}}}}`
	listed := []Model{{ID: loomUDQ4, Recipe: "loom", Size: 39.2}}
	row := loomRow(BuildEntries("local", listed, capacityOf(t, halo64), nil, NPUVerdict{}))
	if row == nil || (row.Fits && !row.Tight) {
		t.Fatalf("64 GB Strix Halo: %+v", row)
	}
}

// Only the Q4_K_M build supports a Radeon gfx120X. Each PC is offered the one its
// GPU runs; the other stays listed once downloaded or chosen, under its own name.
func TestEachGPUIsOfferedTheLoomBuildItRuns(t *testing.T) {
	halo := strings.Replace(halo128("installable"), `"integrated":true`, `"integrated":true,"family":"gfx1151"`, 1)
	radeon := `{"Physical Memory":"128 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"family":"gfx120X","name":"AMD Radeon AI PRO R9700","vram_gb":32.0}]},"model_storage":{"free_bytes":500e9},"recipes":{"loom":{"backends":{"hrx":{"state":"installable"}}}}}`
	for name, tc := range map[string]struct {
		info       string
		downloaded string
		keep       []string
		want       string
	}{
		"Strix Halo":                   {halo, "", nil, loomUDQ4},
		"GPU family not reported":      {halo128("installable"), "", nil, loomUDQ4},
		"Radeon":                       {radeon, "", nil, loomQ4KM},
		"Strix Halo, Q4_K_M on disk":   {halo, loomQ4KM, nil, loomUDQ4 + " " + loomQ4KM},
		"Strix Halo, Q4_K_M is chosen": {halo, "", []string{loomQ4KM}, loomUDQ4 + " " + loomQ4KM},
	} {
		listed := []Model{
			{ID: loomUDQ4, Recipe: "loom", Size: 39.2, Downloaded: tc.downloaded == loomUDQ4},
			{ID: loomQ4KM, Recipe: "loom", Size: 38.2, Downloaded: tc.downloaded == loomQ4KM},
		}
		capacity := capacityOf(t, tc.info)
		rows := OnlyThisGPUsLoomBuild(BuildEntries("local", listed, capacity, nil, NPUVerdict{}), tc.keep, capacity)
		got, labels := []string{}, map[string]bool{}
		for _, e := range rows {
			if e.Model.Recipe != "loom" {
				continue
			}
			got = append(got, e.Model.ID)
			if !e.Experimental() || e.BackendUntested() || e.Featured() || labels[e.Recommended.Label] {
				t.Errorf("%s: row %+v", name, e)
			}
			labels[e.Recommended.Label] = true
		}
		slices.Sort(got)
		want := strings.Fields(tc.want)
		slices.Sort(want)
		if !slices.Equal(got, want) {
			t.Errorf("%s: offered %v, want %v", name, got, want)
		}
	}
}
