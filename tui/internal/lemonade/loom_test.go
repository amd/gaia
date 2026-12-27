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

// An unlisted built-in needs positive evidence that installing the engine
// will reveal it. Older servers and an installed engine do not qualify.
func TestLoomHiddenUntilBackendInstallation(t *testing.T) {
	for _, tc := range []struct {
		state, tier string
		want        bool
	}{
		{"installable", "experimental", true},
		{"installable", "guest", true},
		{"installable", "core", false},
		{"installed", "experimental", false},
		{"unsupported", "experimental", false},
	} {
		info := strings.Replace(halo128(tc.state), `"state":`, `"tier":"`+tc.tier+`","state":`, 1)
		entries := BuildEntries("local", nil, capacityOf(t, info), nil, NPUVerdict{})
		row := loomRow(entries)
		if !tc.want {
			if row != nil {
				t.Errorf("%+v: offered %+v", tc, *row)
			}
			continue
		}
		if row == nil || row.Listed || row.Featured() || !row.Experimental() || !row.Selectable() || !row.NeedsDownload() {
			t.Fatalf("%+v: want a selectable experimental download, got %+v", tc, row)
		}
		body := PullRequest(*row)
		if len(body) != 2 || body["model_name"] != row.Model.ID || body["stream"] != true {
			t.Fatalf("want a pull by name only, got %v", body)
		}
		s, calls, _ := loomServer(t, "installable", http.StatusOK)
		err := New(s.URL).Pull(context.Background(), *row, nil)
		s.Close()
		if err != nil || strings.Join(*calls, ",") != "system-info,install,system-info,pull" {
			t.Fatalf("install before pull: calls %v, err %v", *calls, err)
		}
	}
}

func TestLoomCatalogConfirmsHiddenModelSupport(t *testing.T) {
	for _, tc := range []struct {
		version  string
		external bool
		want     bool
	}{
		{"2026.50.2", false, false},
		{"2026.51.5", false, false},
		{"", false, false},
		{"2026.52.0", false, true},
		{"2026.52.0~12.abc", false, true},
		{"2026.52.0", true, false},
	} {
		t.Run(fmt.Sprintf("%s/external=%t", tc.version, tc.external), func(t *testing.T) {
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch {
				case strings.HasSuffix(r.URL.Path, "/models"):
					fmt.Fprint(w, `{"data":[]}`)
				case strings.HasSuffix(r.URL.Path, "/health"):
					fmt.Fprintf(w, `{"version":%q}`, tc.version)
				default:
					http.Error(w, r.URL.Path, http.StatusNotFound)
				}
			}))
			defer s.Close()
			if tc.external {
				useConfig(t, external(s.URL, false))
			} else {
				useConfig(t, nil)
			}
			setPolicy(t, `{"network_policy":"local_ai_only"}`)
			info := strings.Replace(halo128("installable"), `"state":`, `"tier":"experimental","state":`, 1)
			rows, err := New(s.URL).Catalog(context.Background(), "local", capacityOf(t, info), nil, NPUVerdict{})
			if err != nil || (loomRow(rows) != nil) != tc.want {
				t.Fatalf("version %q, row %+v, err %v", tc.version, loomRow(rows), err)
			}
		})
	}
}

func TestLoomPullRespectsLocalOnlyAndServerOwnership(t *testing.T) {
	for _, own := range []bool{false, true} {
		s, calls, _ := loomServer(t, "installable", http.StatusOK)
		if own {
			useConfig(t, external(s.URL, false))
		} else {
			useConfig(t, nil)
		}
		setPolicy(t, `{"network_policy":"local_ai_only"}`)
		entry := loomEntry()
		entry.Listed = own
		err := New(s.URL).Pull(context.Background(), entry, nil)
		s.Close()
		want := "system-info,install,system-info,pull"
		if own {
			want = "pull"
		}
		if err != nil || strings.Join(*calls, ",") != want {
			t.Fatalf("own=%t: calls %v, err %v", own, *calls, err)
		}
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
