// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import "testing"

// A 128 GB Strix Halo whose Lemonade reports Loom's backend in the given state.
func halo128(loomState string) string {
	return `{"Physical Memory":"128 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":64.0,"virtual_mem_gb":32.0}]},"model_storage":{"free_bytes":500e9},"recipes":{"loom":{"backends":{"hrx":{"state":"` + loomState + `"}}}}}`
}

func loomRow(entries []Entry) *Entry {
	for i := range entries {
		if entries[i].Model.ID == "Qwen4-35B-A3B-Loom" {
			return &entries[i]
		}
	}
	return nil
}

// Qwen4 on Loom may crash mid-chat, so it is offered tagged Experimental and
// kept out of "Recommended", where Qwen4 on llama.cpp leads.
func TestQwen4OnLoomIsOfferedAsExperimentalWhereLoomRuns(t *testing.T) {
	listed := []Model{
		{ID: "Qwen4-35B-A3B-Loom", Recipe: "loom", Size: 38.2},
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

// The experimental flag lives in recommended_models.json; only Qwen4 on Loom has it.
func TestOnlyQwen4OnLoomIsExperimental(t *testing.T) {
	for _, r := range recommended {
		if r.Experimental != (r.ID == "Qwen4-35B-A3B-Loom") {
			t.Errorf("%s: experimental = %v", r.ID, r.Experimental)
		}
	}
}

func TestQwen4OnLoomIsNoOptionWhereLoomCannotRun(t *testing.T) {
	listed := []Model{{ID: "Qwen4-35B-A3B-Loom", Recipe: "loom", Size: 38.2}}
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

// A 64 GB Strix Halo runs Loom, but the ~49 GB it holds leaves other apps too
// little, so the row is offered and marked tight or not fitting, never a quiet fit.
func TestQwen4OnLoomIsNoQuietFitOnA64GBStrixHalo(t *testing.T) {
	halo64 := `{"Physical Memory":"64 GB","OS Version":"Windows 11 Pro","devices":{"amd_gpu":[{"available":true,"integrated":true,"vram_gb":32.0,"virtual_mem_gb":16.0}]},"model_storage":{"free_bytes":500e9},"recipes":{"loom":{"backends":{"hrx":{"state":"installable"}}}}}`
	listed := []Model{{ID: "Qwen4-35B-A3B-Loom", Recipe: "loom", Size: 38.2}}
	row := loomRow(BuildEntries("local", listed, capacityOf(t, halo64), nil, NPUVerdict{}))
	if row == nil || (row.Fits && !row.Tight) {
		t.Fatalf("64 GB Strix Halo: %+v", row)
	}
}
