package test

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/ui/root"
)

// freshCatalog is what Lemonade answers on a PC that has downloaded nothing.
// It accepts only the /pull requests the real server does; keep it in step with
// _pull_problem in installer/headless/fake_model_server.py.
type freshCatalog struct {
	// step lets a pull go on from its halfway point.
	step chan struct{}
	// over ends a pull still waiting when the test does, so the server can close.
	over chan struct{}

	mu         sync.Mutex
	downloaded map[string]bool
	// failures is how many pulls still stop at that point.
	failures int
	pulls    []map[string]any
}

// freshModels are the built-ins this server lists, by the sizes the real one gives.
var freshModels = map[string]float64{"Gemma-4-E4B-it-GGUF": 5.56, "Qwen4-35B-A3B-GGUF": 37.1, ownServerModel: 3.58}

func newFreshCatalog(t *testing.T, failures int) *freshCatalog {
	f := &freshCatalog{step: make(chan struct{}), over: make(chan struct{}),
		downloaded: map[string]bool{}, failures: failures}
	t.Cleanup(func() { close(f.over) })
	return f
}

func (f *freshCatalog) has(model string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.downloaded[model]
}

func (f *freshCatalog) pullRequests() []map[string]any {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]map[string]any(nil), f.pulls...)
}

// answer serves what differs from a server whose model is already there, and
// reports whether it did.
func (f *freshCatalog) answer(w http.ResponseWriter, r *http.Request, path string) bool {
	refuse := func(status int, why string) bool {
		w.WriteHeader(status)
		json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{"message": why}})
		return true
	}
	var body map[string]any
	if r.Method == http.MethodPost {
		raw, err := io.ReadAll(r.Body)
		if err != nil {
			return refuse(http.StatusBadRequest, err.Error())
		}
		r.Body = io.NopCloser(bytes.NewReader(raw))
		if err := json.Unmarshal(raw, &body); err != nil {
			return refuse(http.StatusBadRequest, "bad JSON")
		}
	}
	entry := func(id string) map[string]any {
		return map[string]any{"id": id, "object": "model", "downloaded": f.has(id), "suggested": true,
			"labels": []string{"chat", "vision", "tool-calling"}, "size": freshModels[id], "recipe": "llamacpp",
			"checkpoint": "fake/" + id}
	}
	switch {
	case path == "/health" && !f.has(ownServerModel):
		json.NewEncoder(w).Encode(map[string]any{"status": "ok", "version": "2026.50.3", "all_models_loaded": []any{}})
	case path == "/models":
		data := []any{}
		for id := range freshModels {
			if f.has(id) || r.URL.Query().Get("show_all") == "true" {
				data = append(data, entry(id))
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"object": "list", "data": data})
	case strings.HasPrefix(path, "/models/"):
		id := strings.TrimPrefix(path, "/models/")
		if _, known := freshModels[id]; !known {
			return refuse(http.StatusNotFound, "no model "+id)
		}
		json.NewEncoder(w).Encode(entry(id))
	case path == "/system-info":
		json.NewEncoder(w).Encode(map[string]any{"Physical Memory": "64.0 GB",
			"devices": map[string]any{"cpu": map[string]any{"name": "fake CPU", "available": true},
				"nvidia_gpu": []any{map[string]any{"name": "Fake GeForce", "available": true, "vram_gb": 16.0}}},
			"model_storage": map[string]any{"path": "store", "free_bytes": 500e9, "total_bytes": 1000e9},
			"recipes": map[string]any{"llamacpp": map[string]any{"default_backend": "vulkan",
				"backends": map[string]any{"vulkan": map[string]any{"state": "installed"}}}}})
	case path == "/pull":
		model, _ := body["model_name"].(string)
		if model == "" {
			model, _ = body["model"].(string)
		}
		f.mu.Lock()
		f.pulls = append(f.pulls, body)
		f.mu.Unlock()
		if _, known := freshModels[model]; !known {
			return refuse(http.StatusBadRequest, model+" is not in the model catalog")
		}
		if body["checkpoint"] != nil || body["recipe"] != nil {
			return refuse(http.StatusBadRequest, model+" is built in: a new registration needs the user. prefix")
		}
		if body["stream"] != true {
			return refuse(http.StatusBadRequest, "this server only plays streamed pulls")
		}
		f.pull(w, r, model)
	case path == "/load" || path == "/chat/completions":
		model, _ := body["model_name"].(string)
		if model == "" {
			model, _ = body["model"].(string)
		}
		if !f.has(model) {
			return refuse(http.StatusNotFound, model+" is not downloaded")
		}
		return false
	default:
		return false
	}
	return true
}

// pull streams Lemonade's progress events: halfway, then, once the test says to
// go on, either the error that stops it or the rest of the file.
func (f *freshCatalog) pull(w http.ResponseWriter, r *http.Request, model string) {
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Connection", "close")
	event := func(name string, data map[string]any) {
		raw, _ := json.Marshal(data)
		fmt.Fprintf(w, "event: %s\ndata: %s\n\n", name, raw)
		w.(http.Flusher).Flush()
	}
	size := freshModels[model] * 1e9
	progress := func(part float64) {
		event("progress", map[string]any{"file": model + ".gguf", "file_index": 1, "total_files": 1,
			"bytes_downloaded": int64(size * part), "bytes_total": int64(size), "total_download_size": int64(size),
			"percent": int(part * 100)})
	}
	progress(0.5)
	select {
	case <-f.step:
	case <-r.Context().Done():
		return
	case <-f.over:
		return
	}
	f.mu.Lock()
	fail := f.failures > 0
	if fail {
		f.failures--
	} else {
		f.downloaded[model] = true
	}
	f.mu.Unlock()
	if fail {
		event("error", map[string]any{"error": "Connection reset by peer while downloading the model file"})
		return
	}
	progress(1)
	event("complete", map[string]any{"file_index": 1, "total_files": 1, "percent": 100})
}

// A PC with Lemonade and no model: the check says what is missing, the model
// list says what fits and what each costs to download, a download that breaks
// off says why and can be tried again, and the chat opens on the new model.
func TestNativeFirstRunDownloadsAModelAndReachesChat(t *testing.T) {
	native := realNativeAgent(t)
	server := startOwnServer(t)
	server.fresh = newFreshCatalog(t, 1)
	tui := startLiveTUIWith(t, func(root.FlagshipModel) root.FlagshipModel {
		onlyNativeAgentOnPath(t, native)
		t.Chdir(t.TempDir())
		writeServerRecord(t, server)
		return nativeFlagship(t)
	})
	// goOn lets the running pull past its halfway point.
	goOn := func() {
		t.Helper()
		select {
		case server.fresh.step <- struct{}{}:
		case <-time.After(20 * time.Second):
			t.Fatal("no download is waiting to go on")
		}
	}

	tui.call(http.MethodPost, "/resize", map[string]any{"cols": 120, "rows": 40})
	tui.waitFor(map[string]any{"contains": "Gemma-4-E4B-it-GGUF is not downloaded",
		"state": map[string]any{"view": control.ViewPreflight, "blocker": "model"}})
	tui.keys("p")
	tui.waitFor(map[string]any{"contains": "On this machine", "state": map[string]any{"overlay": "provider"}})
	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "Qwen3.5 4B · download 3.6 GB"})
	for _, want := range []string{"16 GB for models (NVIDIA GPU)", "500 GB disk free", "Qwen4 35B A3B · won't fit"} {
		if screen := tui.screen(); !strings.Contains(screen, want) {
			t.Errorf("the model list does not say %q:\n%s", want, screen)
		}
	}
	if pulls := server.fresh.pullRequests(); len(pulls) != 0 {
		t.Fatalf("a download began before a model was chosen: %v", pulls)
	}

	tui.call(http.MethodPost, "/text", map[string]any{"text": ownServerModel})
	tui.waitFor(map[string]any{"contains": "1 of 1"})
	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "1.8 of 3.6 GB · 50%"})
	if screen := tui.screen(); !strings.Contains(screen, "Downloading Qwen3.5 4B") {
		t.Errorf("the progress does not name the model:\n%s", screen)
	}
	goOn()
	tui.waitFor(map[string]any{"contains": "Connection reset by peer while downloading",
		"state": map[string]any{"view": control.ViewPreflight, "overlay": "provider"}})

	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "1.8 of 3.6 GB · 50%"})
	goOn()
	tui.waitFor(map[string]any{"state": map[string]any{"view": control.ViewChat, "streaming": false}, "timeout_ms": 60000})
	tui.ask("hello", "Hello from GAIA's own server.")

	// The server refuses a built-in sent with a checkpoint or recipe, or
	// without a name, so two accepted pulls are two valid ones.
	if pulls := server.fresh.pullRequests(); len(pulls) != 2 {
		t.Errorf("want the broken-off download and its retry, got %v", pulls)
	}
	for _, model := range server.chatModels() {
		if model != ownServerModel {
			t.Errorf("the chat asked for %s, not the model just downloaded", model)
		}
	}
}
