// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// removeServer lists models as {id, checkpoint, downloaded} and records deletes.
type removeServer struct {
	*httptest.Server
	deleted []string
}

func newRemoveServer(t *testing.T, models string) *removeServer {
	t.Helper()
	s := &removeServer{}
	s.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/models"):
			fmt.Fprintf(w, `{"data":%s}`, models)
		case strings.HasSuffix(r.URL.Path, "/delete"):
			var body map[string]string
			raw, _ := io.ReadAll(r.Body)
			_ = json.Unmarshal(raw, &body)
			s.deleted = append(s.deleted, body["model_name"])
			fmt.Fprint(w, `{"status":"success"}`)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(s.Close)
	return s
}

func writeRemoveConfig(t *testing.T, doc map[string]any) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "config.json")
	raw, _ := json.Marshal(doc)
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	t.Setenv("LEMONADE_API_KEY", "")
	return path
}

func readRemoveConfig(t *testing.T, path string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc
}

var addedEntry = map[string]any{
	"id": "user.Qwen3-0.6B-Q4_K_M-GGUF", "display_name": "Qwen3-0.6B Q4_K_M",
	"checkpoint": "unsloth/Qwen3-0.6B-GGUF:Qwen3-0.6B-Q4_K_M.gguf", "recipe": "llamacpp",
	"source_url": "https://huggingface.co/unsloth/Qwen3-0.6B-GGUF",
}

// It matches gaia.llm.custom_models.remove_custom_model: the download goes, the
// entry goes, a default or last pick of it is cleared, and the rest stays.
func TestRemoveCustomModelDeletesItsDownloadAndForgetsIt(t *testing.T) {
	other := map[string]any{"id": "user.Other-GGUF", "display_name": "Other", "checkpoint": "o/o:o.gguf", "recipe": "llamacpp"}
	path := writeRemoveConfig(t, map[string]any{
		"custom_models": []any{addedEntry, other},
		"last_model":    "Qwen3-0.6B-Q4_K_M-GGUF", "last_provider": "local",
		"default_model": "Gemma-4-E4B-it-GGUF", "unrelated": 7,
	})
	srv := newRemoveServer(t, `[{"id":"Qwen3-0.6B-Q4_K_M-GGUF","checkpoint":"unsloth/Qwen3-0.6B-GGUF:Qwen3-0.6B-Q4_K_M.gguf","downloaded":true}]`)

	r, err := New(srv.URL).RemoveCustomModel(context.Background(), "user.Qwen3-0.6B-Q4_K_M-GGUF")
	if err != nil {
		t.Fatal(err)
	}
	if r.ID != "user.Qwen3-0.6B-Q4_K_M-GGUF" || r.DisplayName != "Qwen3-0.6B Q4_K_M" ||
		!reflect.DeepEqual(r.Cleared, []string{"last_model"}) {
		t.Errorf("removed = %+v", r)
	}
	if !reflect.DeepEqual(srv.deleted, []string{"Qwen3-0.6B-Q4_K_M-GGUF"}) {
		t.Errorf("deleted = %q", srv.deleted)
	}
	doc := readRemoveConfig(t, path)
	if list, _ := doc["custom_models"].([]any); len(list) != 1 || list[0].(map[string]any)["id"] != "user.Other-GGUF" {
		t.Errorf("custom_models = %v", doc["custom_models"])
	}
	for _, gone := range []string{"last_model", "last_provider"} {
		if _, ok := doc[gone]; ok {
			t.Errorf("%s was kept", gone)
		}
	}
	if doc["default_model"] != "Gemma-4-E4B-it-GGUF" || doc["unrelated"] != float64(7) {
		t.Errorf("other keys changed: %v", doc)
	}
}

// A model sharing the bare name but not the checkpoint is someone else's.
func TestRemoveCustomModelNeverDeletesAnotherCheckpoint(t *testing.T) {
	path := writeRemoveConfig(t, map[string]any{"custom_models": []any{addedEntry}, "default_model": "user.Qwen3-0.6B-Q4_K_M-GGUF"})
	srv := newRemoveServer(t, `[{"id":"Qwen3-0.6B-Q4_K_M-GGUF","checkpoint":"someone/else:x.gguf","downloaded":true}]`)
	r, err := New(srv.URL).RemoveCustomModel(context.Background(), "Qwen3-0.6B-Q4_K_M-GGUF")
	if err != nil {
		t.Fatal(err)
	}
	if len(srv.deleted) != 0 {
		t.Errorf("deleted another model's files: %q", srv.deleted)
	}
	if !reflect.DeepEqual(r.Cleared, []string{"default_model"}) {
		t.Errorf("cleared = %q", r.Cleared)
	}
	if _, ok := readRemoveConfig(t, path)["custom_models"]; ok {
		t.Error("the last entry leaves no empty custom_models list behind")
	}
}

// An FLM built-in is listed before it is downloaded; there is nothing to delete then.
func TestRemoveCustomModelSkipsAnUndownloadedNPUModel(t *testing.T) {
	flm := map[string]any{"id": "qwen3-it-4b-FLM", "display_name": "Qwen3 4B NPU", "checkpoint": "FastFlowLM/Qwen3-4B-NPU2", "recipe": "flm"}
	writeRemoveConfig(t, map[string]any{"custom_models": []any{flm}})
	srv := newRemoveServer(t, `[{"id":"qwen3-it-4b-FLM","checkpoint":"FastFlowLM/Qwen3-4B-NPU2","downloaded":false}]`)
	if _, err := New(srv.URL).RemoveCustomModel(context.Background(), "qwen3-it-4b-FLM"); err != nil {
		t.Fatal(err)
	}
	if len(srv.deleted) != 0 {
		t.Errorf("deleted = %q", srv.deleted)
	}
}

func TestRemoveCustomModelRefusesAModelTheUserDidNotAdd(t *testing.T) {
	path := writeRemoveConfig(t, map[string]any{"custom_models": []any{addedEntry}, "last_model": "Gemma-4-E4B-it-GGUF"})
	srv := newRemoveServer(t, `[]`)
	_, err := New(srv.URL).RemoveCustomModel(context.Background(), "Gemma-4-E4B-it-GGUF")
	if err == nil || !strings.Contains(err.Error(), "not a model you added") {
		t.Fatalf("err = %v", err)
	}
	if readRemoveConfig(t, path)["last_model"] != "Gemma-4-E4B-it-GGUF" {
		t.Error("a refused remove changed config.json")
	}
}

// A failed delete leaves the entry, so the user can try again.
func TestRemoveCustomModelKeepsTheEntryWhenTheDeleteFails(t *testing.T) {
	path := writeRemoveConfig(t, map[string]any{"custom_models": []any{addedEntry}})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/models") {
			fmt.Fprint(w, `{"data":[{"id":"Qwen3-0.6B-Q4_K_M-GGUF","checkpoint":"unsloth/Qwen3-0.6B-GGUF:Qwen3-0.6B-Q4_K_M.gguf","downloaded":true}]}`)
			return
		}
		w.WriteHeader(http.StatusInternalServerError)
		fmt.Fprint(w, `{"error":{"message":"model is loaded","type":"server_error"}}`)
	}))
	t.Cleanup(srv.Close)
	_, err := New(srv.URL).RemoveCustomModel(context.Background(), "user.Qwen3-0.6B-Q4_K_M-GGUF")
	if err == nil || !strings.Contains(err.Error(), "still in your list") {
		t.Fatalf("err = %v", err)
	}
	if list, _ := readRemoveConfig(t, path)["custom_models"].([]any); len(list) != 1 {
		t.Error("the entry was dropped though its download was not deleted")
	}
}
