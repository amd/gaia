// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// fakeTwinLemonade lists models, records every call, and answers /pull and
// /load the way Lemonade does: a load of a model it has never seen is a 404.
type fakeTwinLemonade struct {
	*httptest.Server
	calls  []string
	pulls  []map[string]any
	listed []string
	// notDownloaded are listed models whose weights are not on disk.
	notDownloaded map[string]bool
	auth          []string
	pullStatus    int
}

func newFakeTwinLemonade(t *testing.T, listed ...string) *fakeTwinLemonade {
	t.Helper()
	f := &fakeTwinLemonade{listed: listed, pullStatus: http.StatusOK}
	f.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		route := r.URL.Path[strings.LastIndex(r.URL.Path, "/")+1:]
		f.calls = append(f.calls, r.Method+" "+route)
		f.auth = append(f.auth, r.Header.Get("Authorization"))
		body := map[string]any{}
		raw, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(raw, &body)
		switch route {
		case "models":
			var data []string
			for _, id := range f.listed {
				data = append(data, fmt.Sprintf(`{"id":%q,"downloaded":%v,"labels":["chat"]}`, id, !f.notDownloaded[id]))
			}
			fmt.Fprintf(w, `{"data":[%s]}`, strings.Join(data, ","))
		case "pull":
			f.pulls = append(f.pulls, body)
			if f.pullStatus != http.StatusOK {
				w.WriteHeader(f.pullStatus)
				fmt.Fprint(w, `{"error":{"message":"checkpoint not found","type":"server_error"}}`)
				return
			}
			f.listed = append(f.listed, strings.TrimPrefix(body["model_name"].(string), "user."))
			fmt.Fprint(w, `{"status":"success"}`)
		case "load":
			name, _ := body["model_name"].(string)
			for _, id := range f.listed {
				if SameLocalID(id, name) {
					fmt.Fprint(w, `{"status":"success"}`)
					return
				}
			}
			w.WriteHeader(http.StatusNotFound)
			fmt.Fprint(w, `{"error":{"message":"model not found","type":"model_not_found"}}`)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	t.Cleanup(f.Close)
	return f
}

// load is what the agent does next: the TUI itself loads nothing.
func (f *fakeTwinLemonade) load(t *testing.T, model string) int {
	t.Helper()
	resp, err := http.Post(f.URL+"/load", "application/json", strings.NewReader(fmt.Sprintf(`{"model_name":%q}`, model)))
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return resp.StatusCode
}

const twin2B = "user.Qwen3.5-2B-Text-GGUF"

// A twin Lemonade has never seen is registered with one pull carrying exactly
// the table's fields, and the load that follows is accepted.
func TestEnsureTextTwinRegistersAnUnknownTwinBeforeTheLoad(t *testing.T) {
	f := newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF")
	if code := f.load(t, twin2B); code != http.StatusNotFound {
		t.Fatalf("the fake accepted a twin it had not seen (HTTP %d)", code)
	}
	f.calls = nil
	registered, err := New(f.URL).EnsureTextTwin(context.Background(), "qwen3.5-2b-text-gguf")
	if err != nil || !registered {
		t.Fatalf("registered=%v err=%v", registered, err)
	}
	want := map[string]any{
		"model_name": twin2B,
		"checkpoint": "unsloth/Qwen3.5-2B-GGUF:Qwen3.5-2B-UD-Q4_K_XL.gguf",
		"recipe":     "llamacpp",
	}
	if len(f.pulls) != 1 || !reflect.DeepEqual(f.pulls[0], want) {
		t.Fatalf("pulls = %v, want one of exactly %v", f.pulls, want)
	}
	if code := f.load(t, twin2B); code != http.StatusOK {
		t.Fatalf("the load after registering answered HTTP %d", code)
	}
	if !reflect.DeepEqual(f.calls, []string{"GET models", "POST pull", "POST load"}) {
		t.Fatalf("calls = %v", f.calls)
	}
}

// A twin already listed (Lemonade drops the "user." prefix) is not pulled again.
func TestEnsureTextTwinLeavesAListedTwinAlone(t *testing.T) {
	f := newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF", "Qwen3.5-2B-Text-GGUF")
	registered, err := New(f.URL).EnsureTextTwin(context.Background(), twin2B)
	if err != nil || registered || len(f.pulls) != 0 {
		t.Fatalf("registered=%v err=%v pulls=%v", registered, err, f.pulls)
	}
	if !reflect.DeepEqual(f.calls, []string{"GET models"}) {
		t.Fatalf("calls = %v", f.calls)
	}
}

// Any other model never reaches Lemonade.
func TestEnsureTextTwinIgnoresAModelThatIsNotATwin(t *testing.T) {
	f := newFakeTwinLemonade(t)
	for _, model := range []string{"Qwen3.5-2B-GGUF", "Gemma-4-E4B-it-GGUF", "fireworks.glm", ""} {
		if registered, err := New(f.URL).EnsureTextTwin(context.Background(), model); err != nil || registered {
			t.Errorf("%q: registered=%v err=%v", model, registered, err)
		}
	}
	if len(f.calls) != 0 {
		t.Fatalf("calls = %v", f.calls)
	}
}

// A registration Lemonade refuses, or a server that is down, is an error naming the model and the server.
func TestEnsureTextTwinReportsAFailedRegistration(t *testing.T) {
	f := newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF")
	f.pullStatus = http.StatusInternalServerError
	_, err := New(f.URL).EnsureTextTwin(context.Background(), twin2B)
	if err == nil {
		t.Fatal("a refused registration was swallowed")
	}
	for _, want := range []string{"register", "Qwen3.5 2B (text only)", twin2B, f.URL, "HTTP 500", "checkpoint not found"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("err lacks %q: %v", want, err)
		}
	}
	if len(f.pulls) != 1 {
		t.Errorf("pulls = %v, want one attempt", f.pulls)
	}

	down := httptest.NewServer(http.NotFoundHandler())
	url := down.URL
	down.Close()
	if _, err := New(url).EnsureTextTwin(context.Background(), twin2B); err == nil ||
		!strings.Contains(err.Error(), twin2B) || !strings.Contains(err.Error(), url) {
		t.Fatalf("err = %v, want one naming the model and %s", err, url)
	}
}

// A twin is registered only over weights already on disk: with the original
// missing or not downloaded, nothing is pulled and the error says why.
func TestEnsureTextTwinNeverDownloads(t *testing.T) {
	for name, f := range map[string]*fakeTwinLemonade{
		"original unknown":        newFakeTwinLemonade(t, "Gemma-4-E4B-it-GGUF"),
		"original not downloaded": newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF"),
	} {
		f.notDownloaded = map[string]bool{"Qwen3.5-2B-GGUF": true}
		registered, err := New(f.URL).EnsureTextTwin(context.Background(), twin2B)
		if registered || !errors.Is(err, ErrTwinNeedsDownload) || !strings.Contains(err.Error(), "Qwen3.5-2B-GGUF is not downloaded") {
			t.Errorf("%s: registered=%v err=%v", name, registered, err)
		}
		if len(f.pulls) != 0 {
			t.Errorf("%s: pulled %v", name, f.pulls)
		}
	}
}

// The lookup and the registration both carry the key the server asks for.
func TestEnsureTextTwinSendsTheLemonadeKey(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	t.Setenv("LEMONADE_API_KEY", "twin-test-key")
	f := newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF")
	if registered, err := New(f.URL).EnsureTextTwin(context.Background(), twin2B); err != nil || !registered {
		t.Fatalf("registered=%v err=%v", registered, err)
	}
	if !reflect.DeepEqual(f.auth, []string{"Bearer twin-test-key", "Bearer twin-test-key"}) {
		t.Fatalf("Authorization headers = %q", f.auth)
	}
}

// No remedy names a chat command: these errors reach screens with no input line.
func TestTwinErrorsNameNoChatCommand(t *testing.T) {
	f := newFakeTwinLemonade(t, "Qwen3.5-2B-GGUF")
	f.pullStatus = http.StatusInternalServerError
	_, err := New(f.URL).EnsureTextTwin(context.Background(), twin2B)
	if err == nil || strings.Contains(err.Error(), "/features") || !strings.Contains(err.Error(), "gaia config set harness_parts") {
		t.Fatalf("err = %v", err)
	}
}

// Each shell gets the quoting that reaches gaia as JSON.
func TestTwinRemedyQuotesForTheShell(t *testing.T) {
	plain := `harness_parts '{"image_reading":true}'`
	if got := twinRemedy("linux"); !strings.Contains(got, plain) || strings.Contains(got, `\"`) {
		t.Errorf("linux: %s", got)
	}
	got := twinRemedy("windows")
	for _, want := range []string{
		`harness_parts '{\"image_reading\":true}'` + "` in Windows PowerShell",
		`harness_parts "{\"image_reading\":true}"` + "` in Command Prompt",
		plain + "` in PowerShell 7.3+ and Git Bash",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("windows: %q is missing from %s", want, got)
		}
	}
}

func TestLocalLabelNamesTwinsAndRecommendations(t *testing.T) {
	for id, want := range map[string]string{
		"user.Qwen3.5-2B-Text-GGUF": "Qwen3.5 2B (text only)",
		"Qwen3.5-4B-Text-GGUF":      "Qwen3.5 4B (text only)",
		"Qwen3.5-2B-GGUF":           "Qwen3.5 2B",
		"user.My-Model-GGUF":        "My-Model-GGUF",
	} {
		if got := LocalLabel(id); got != want {
			t.Errorf("LocalLabel(%q) = %q, want %q", id, got, want)
		}
	}
}
