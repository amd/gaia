// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

// loomServer is a Lemonade whose Loom backend starts in state, and whose
// /install answers installStatus (moving the backend to installed on 200).
func loomServer(t *testing.T, state string, installStatus int) (*httptest.Server, *[]string, *map[string]any) {
	t.Helper()
	var mu sync.Mutex
	var calls []string
	var installBody map[string]any
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		switch {
		case strings.HasSuffix(r.URL.Path, "/system-info"):
			calls = append(calls, "system-info")
			fmt.Fprintf(w, `{"recipes":{"loom":{"backends":{"hrx":{"state":%q}}}}}`, state)
		case strings.HasSuffix(r.URL.Path, "/install"):
			calls = append(calls, "install")
			_ = json.NewDecoder(r.Body).Decode(&installBody)
			if installStatus != http.StatusOK {
				http.Error(w, `{"error":"No published SHA-256 for ROCm/hrx-system@v0.3.0 (HTTP 403)"}`, installStatus)
				return
			}
			state = "installed"
			fmt.Fprint(w, `{"status":"success"}`)
		case strings.HasSuffix(r.URL.Path, "/pull"):
			calls = append(calls, "pull")
			fmt.Fprint(w, "event: complete\ndata: {\"percent\":100}\n\n")
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
		}
	}))
	return s, &calls, &installBody
}

func loomEntry() Entry {
	return Entry{Model: Model{ID: "Qwen4-35B-A3B-Loom", Recipe: "loom"}, Fits: true}
}

// Lemonade installs Loom only on first load, after the download; GAIA installs
// it first, so a refused install costs no download (#10912).
func TestPullInstallsTheLoomEngineBeforeTheDownload(t *testing.T) {
	s, calls, body := loomServer(t, "installable", http.StatusOK)
	defer s.Close()
	if err := New(s.URL).Pull(context.Background(), loomEntry(), nil); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(*calls, ","); got != "system-info,install,system-info,pull" {
		t.Fatalf("requests = %s, want the engine installed before the pull", got)
	}
	if (*body)["recipe"] != "loom" || (*body)["backend"] != "hrx" {
		t.Fatalf("install body = %v, want recipe loom, backend hrx", *body)
	}
}

func TestPullSkipsTheInstallWhenLoomIsInstalled(t *testing.T) {
	s, calls, _ := loomServer(t, "installed", http.StatusOK)
	defer s.Close()
	if err := New(s.URL).Pull(context.Background(), loomEntry(), nil); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(*calls, ","); got != "system-info,pull" {
		t.Fatalf("requests = %s", got)
	}
}

func TestPullStopsBeforeTheDownloadWhenLoomWontInstall(t *testing.T) {
	s, calls, _ := loomServer(t, "installable", http.StatusInternalServerError)
	defer s.Close()
	err := New(s.URL).Pull(context.Background(), loomEntry(), nil)
	if err == nil {
		t.Fatal("a refused engine install must fail the pull")
	}
	for _, c := range *calls {
		if c == "pull" {
			t.Fatalf("the model downloaded after its engine failed to install: %v", *calls)
		}
	}
	for _, want := range []string{"nothing was downloaded", "try again later"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error %q does not say %q", err, want)
		}
	}
}

// A llama.cpp model needs no engine install before its pull.
func TestPullOfAGGUFModelInstallsNoEngine(t *testing.T) {
	s, calls, _ := loomServer(t, "installable", http.StatusOK)
	defer s.Close()
	e := Entry{Model: Model{ID: "Qwen4-35B-A3B-GGUF", Recipe: "llamacpp"}, Fits: true}
	if err := New(s.URL).Pull(context.Background(), e, nil); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(*calls, ","); got != "pull" {
		t.Fatalf("requests = %s", got)
	}
}
