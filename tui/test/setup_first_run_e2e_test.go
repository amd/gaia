package test

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/setupapi/setupapitest"
	"github.com/amd/gaia/tui/internal/ui/root"
)

// serveSetup answers the daemon's model setup routes from api, in the status
// codes and bodies src/gaia/ui/routers/setup.py gives, and reports whether the
// path was one of them.
func serveSetup(api setupapi.API, w http.ResponseWriter, r *http.Request) bool {
	var body struct {
		setupapi.RunRequest
		ModelID    string `json:"model_id"`
		AckNoFit   bool   `json:"acknowledge_no_fit"`
		AckLowDisk bool   `json:"acknowledge_low_disk"`
		KeepTrying bool   `json:"keep_trying"`
	}
	if r.Method == http.MethodPost {
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			w.WriteHeader(http.StatusUnprocessableEntity)
			writeJSON(w, map[string]any{"detail": err.Error()})
			return true
		}
	}
	reply := func(ok int, v any, ack *setupapi.Ack, err error) bool {
		switch {
		case err != nil:
			w.WriteHeader(http.StatusServiceUnavailable)
			writeJSON(w, map[string]any{"detail": err.Error()})
		case ack != nil:
			w.WriteHeader(http.StatusConflict)
			writeJSON(w, map[string]any{"detail": ack})
		default:
			w.WriteHeader(ok)
			writeJSON(w, v)
		}
		return true
	}
	ctx := r.Context()
	status := func(ok int, ack *setupapi.Ack, err error) bool {
		if err != nil || ack != nil {
			return reply(ok, nil, ack, err)
		}
		s, err := api.Status(ctx)
		return reply(ok, s, nil, err)
	}
	switch r.Method + " " + strings.TrimPrefix(r.URL.Path, daemon.APIPrefix) {
	case "GET /setup/plan":
		p, err := api.Plan(ctx)
		return reply(http.StatusOK, p, nil, err)
	case "POST /setup/chat-model":
		p, ack, err := api.ChooseChat(ctx, body.ModelID, body.AckNoFit)
		return reply(http.StatusOK, p, ack, err)
	case "POST /setup/run":
		body.RunRequest.AcknowledgeLowDisk, body.RunRequest.KeepTrying = body.AckLowDisk, body.KeepTrying
		ack, err := api.Run(ctx, body.RunRequest)
		return status(http.StatusOK, ack, err)
	case "GET /setup/status":
		return status(http.StatusOK, nil, nil)
	case "POST /setup/models/download":
		if body.ModelID == "" {
			return reply(0, nil, nil, errors.New("model_id is required"))
		}
		ack, err := api.Download(ctx, body.ModelID, body.AckLowDisk, body.KeepTrying)
		return status(http.StatusAccepted, ack, err)
	case "GET /gpu-memory":
		g, err := api.GPU(ctx, 0)
		return reply(http.StatusOK, g, nil, err)
	}
	return false
}

// stubFirstRunCheck stands in for `gaia init --check --load --json` on a PC
// with no model, and returns what makes it answer that everything is ready.
func stubFirstRunCheck(t *testing.T, models []setupapi.CatalogEntry) (finished func()) {
	t.Helper()
	dir := t.TempDir()
	answer := func(name string, ready bool) {
		var listed []map[string]any
		for _, m := range models {
			role := "chat"
			if m.HasRole(setupapi.RoleEmbedding) {
				role = "embedding"
			}
			listed = append(listed, map[string]any{"id": m.ID, "role": role, "size_gb": m.FullSizeGB,
				"loaded": ready, "downloaded": ready})
		}
		status := map[string]any{"ready": ready, "stage": "", "reasons": []string{}, "models": listed}
		if !ready {
			status["stage"], status["reasons"] = "setup", []string{"The models are not downloaded."}
		}
		raw, err := json.Marshal(status)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, name), append(raw, '\n'), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	answer("missing.json", false)
	path, body := filepath.Join(dir, "gaia-stub.sh"),
		"#!/bin/sh\ncd \"$(dirname \"$0\")\" || exit 2\nif [ -f ready.json ]; then cat ready.json; exit 0; fi\ncat missing.json\nexit 1\n"
	if runtime.GOOS == "windows" {
		path, body = filepath.Join(dir, "gaia-stub.bat"),
			"@echo off\r\nif exist \"%~dp0ready.json\" goto ready\r\ntype \"%~dp0missing.json\"\r\nexit /b 1\r\n:ready\r\ntype \"%~dp0ready.json\"\r\nexit /b 0\r\n"
	}
	writeStub(t, path, body)
	setupCheckPath.Store(&path)
	return func() { t.Helper(); answer("ready.json", true) }
}

// The full agent's first run, through the daemon's setup: where chat runs, what
// will download, how far it is, a dropped connection that can be tried again,
// the tests, and then the chat.
func TestFirstRunSetupDownloadsTestsAndReachesChat(t *testing.T) {
	const gemma, embedder = "Gemma-4-E4B-it-GGUF", "user.embeddinggemma-300m-GGUF"
	const gemmaBytes, embedderBytes = int64(5_970_000_000), int64(330_000_000)
	fits := setupapitest.Bool(true)
	chosen, drive, hidden := gemma, "models", "This PC has a discrete GPU with its own memory."
	backend := &setupapitest.Fake{
		P: setupapi.Plan{
			Profile: "gaia", Lemonade: setupapi.LemonadeInfo{Mode: "gaia", Reachable: true},
			ChatModel: setupapi.ChatModel{ID: gemma}, RecommendedModel: &chosen,
			CapacityGB: setupapitest.Float(16), Disk: setupapi.Disk{Path: &drive, FreeGB: setupapitest.Float(412)},
			Catalog: []setupapi.CatalogEntry{
				setupapitest.Entry(gemma, []string{setupapi.RoleChat, setupapi.RoleVision}, 5.97, false, true, true, fits, 8.4, 16),
				setupapitest.Entry(embedder, []string{setupapi.RoleEmbedding}, 0.33, false, true, true, fits, 0.6, 16),
			}},
		G: &setupapi.GPU{HiddenReason: &hidden, Method: setupapi.MethodUnsupported},
		S: setupapi.Status{State: setupapi.RunIdle},
	}
	var finished func()
	tui := startLiveTUIWith(t, func(m root.FlagshipModel) root.FlagshipModel {
		newFakeDaemon(t).setup = backend
		finished = stubFirstRunCheck(t, backend.P.Catalog)
		return m
	})
	on := func(overlay, text string) {
		t.Helper()
		tui.waitFor(map[string]any{"contains": text, "state": map[string]any{"view": control.ViewPreflight, "overlay": overlay}})
	}

	tui.call(http.MethodPost, "/resize", map[string]any{"cols": 120, "rows": 40})
	on("choose-chat", "where should chat run?")
	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "choose and download the models (6.3 GB)"})
	tui.keys("enter")
	on("setup-models", "Download 6.3 GB · free on disk 412.0 GB · after 405.7 GB")
	if backend.Called("run") || backend.Called("download") {
		t.Fatalf("a download began before the plan was accepted: %v", backend.CallList())
	}

	tui.keys("enter")
	on("setup-download", "queued · 6.0 GB")
	backend.Progress(setupapi.ModelProgress{ID: embedder, State: setupapi.StateReady, BytesDone: embedderBytes, BytesTotal: embedderBytes})
	backend.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateDownloading, BytesDone: 3_000_000_000, BytesTotal: gemmaBytes})
	on("setup-download", "52% · 3.3/6.3 GB")

	dropped := setupapi.ErrNetwork
	backend.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, BytesDone: 3_000_000_000, BytesTotal: gemmaBytes,
		ErrorKind: &dropped, CanRetry: true})
	backend.SetRunError(true, "A model did not download.")
	backend.SetRunState(setupapi.RunFailed)
	on("setup-download", "reach the download server for Gemma-4-E4B-it")
	if screen := tui.screen(); !strings.Contains(screen, "r retry") {
		t.Errorf("a dropped download offers no retry:\n%s", screen)
	}

	tui.keys("r")
	on("setup-download", "[..]")
	asked := func(call string, times int) {
		t.Helper()
		for deadline := time.Now().Add(20 * time.Second); strings.Count(strings.Join(backend.CallList(), "\n"), call) < times; {
			if time.Now().After(deadline) {
				t.Fatalf("setup was not asked %d times to %q: %v", times, call, backend.CallList())
			}
			time.Sleep(10 * time.Millisecond)
		}
	}
	asked("download "+gemma, 1)
	backend.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: gemmaBytes, BytesTotal: gemmaBytes})
	// Setup goes on to its tests by itself once everything is on disk.
	on("setup-download", "Checking that the models load")
	asked("run cloud=false", 2)
	backend.SetTest(setupapi.TestRow{Job: setupapi.RoleChat, State: setupapi.TestPassed})
	on("setup-test", "Tests done: 1 of")
	finished()
	backend.SetRunState(setupapi.RunReady)
	on("setup-ready", "GAIA is ready.")

	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "Ask anything", "state": map[string]any{"view": control.ViewChat}})
	if screen := tui.screen(); !strings.Contains(screen, "Local · "+gemma) {
		t.Errorf("the chat does not say it runs on the model just set up:\n%s", screen)
	}
	tui.ask("report full access", "turn=1")
}
