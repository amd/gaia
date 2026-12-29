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
	"testing"
)

func TestLoopbackChatModelRequiresExactModelAndLocalProvider(t *testing.T) {
	if local, err := New("https://example.org/v1").LoopbackChatModel(context.Background(), "lab.Qwen4.gguf"); local || err != nil {
		t.Fatalf("remote Lemonade endpoint should be classified without a catalog request: %v, %v", local, err)
	}
	for _, tc := range []struct {
		model, provider, endpoint string
		want                      bool
	}{
		{"lab.Qwen4.gguf", "lab", "http://127.0.0.1:8012/v1", true},
		{"lab.other", "lab", "http://localhost:8012/v1", false},
		{"lab.Qwen4.gguf", "other", "http://localhost:8012/v1", false},
		{"lab.Qwen4.gguf", "lab", "https://example.org/v1", false},
		{"lab.Qwen4.gguf", "lab", "", false},
	} {
		s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			switch {
			case strings.HasSuffix(r.URL.Path, "/models"):
				fmt.Fprintf(w, `{"data":[{"id":%q,"recipe":"cloud","cloud_provider":%q}]}`, tc.model, tc.provider)
			case strings.HasSuffix(r.URL.Path, "/system-info"):
				fmt.Fprintf(w, `{"cloud":{"providers":[{"name":"lab","base_url":%q}]}}`, tc.endpoint)
			default:
				t.Errorf("unexpected request %v", r.URL)
			}
		}))
		got, err := New(s.URL+"/v1").LoopbackChatModel(context.Background(), "lab.Qwen4.gguf")
		s.Close()
		if err != nil || got != tc.want {
			t.Errorf("%+v: got %v, %v", tc, got, err)
		}
	}
}

func TestConfigureKeepsKeyOutOfInstallAndDiscoversModels(t *testing.T) {
	var calls []string
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path := strings.TrimPrefix(r.URL.Path, "/v1")
		calls = append(calls, path)
		if r.Header.Get("Authorization") != "Bearer local-key" {
			t.Error("missing Lemonade authorization")
		}
		var body map[string]any
		if r.Method == "POST" {
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Fatal(err)
			}
		}
		switch path {
		case "/install":
			if body["api_key"] != nil || body["backend"] != "cloud" || body["base_url"] != FireworksURL {
				t.Errorf("incorrect install body: %v", body)
			}
			fmt.Fprint(w, `{}`)
		case "/cloud/auth":
			if body["api_key"] != "secret-test" || body["provider"] != "fireworks" {
				t.Error("incorrect credential handoff")
			}
			fmt.Fprint(w, `{}`)
		case "/models":
			fmt.Fprint(w, `{"data":[{"id":"fireworks.chat","recipe":"cloud","downloaded":false},{"id":"local","downloaded":true},{"id":"fireworks.embed","recipe":"cloud","labels":["embeddings"]}]}`)
		}
	}))
	defer s.Close()
	t.Setenv("LEMONADE_API_KEY", "local-key")
	c := New(s.URL + "/v1")
	if err := c.Configure(context.Background(), Provider{Name: "fireworks", BaseURL: FireworksURL, Header: "Authorization", Prefix: "Bearer "}, "secret-test"); err != nil {
		t.Fatal(err)
	}
	models, err := c.Models(context.Background(), "fireworks")
	if err != nil || len(models) != 1 || models[0].ID != "fireworks.chat" {
		t.Fatalf("models=%v err=%v", models, err)
	}
	if strings.Join(calls, ",") != "/install,/cloud/auth,/models" {
		t.Fatal(calls)
	}
}

// A cloud model Lemonade has "loaded" lists context_length 4096; a local
// model's context_length is the window it is configured at.
func TestWindowIsTheProvidersForCloudAndConfiguredForLocal(t *testing.T) {
	cases := []struct {
		model Model
		want  int
	}{
		{Model{ID: "fireworks.deepseek-v4p1-flash", Recipe: "cloud", ContextLength: 4096, MaxContextWindow: 1048576}, 1048576},
		{Model{ID: "fireworks.unlisted", Recipe: "cloud", ContextLength: 4096}, 0},
		{Model{ID: "Gemma-4-E4B-it-GGUF", Recipe: "llamacpp", ContextLength: 65536, MaxContextWindow: 131072}, 65536},
	}
	for _, c := range cases {
		if got := c.model.Window(); got != c.want {
			t.Errorf("%s: Window() = %d, want %d", c.model.ID, got, c.want)
		}
	}
}

func TestRecommendedModelsAreRankedAndLookedUpByID(t *testing.T) {
	if len(RecommendedModels) < 2 || TopRecommendation() != RecommendedModels[0] {
		t.Fatal("top recommendation must be the first ranked entry")
	}
	seen := map[string]bool{}
	for i, r := range RecommendedModels {
		rank, note, ok := Rank(r.ID)
		if !ok || rank != i+1 || note != r.Note || note == "" || !strings.HasPrefix(r.ID, "fireworks.") || seen[r.ID] {
			t.Fatalf("entry %d %+v: rank=%d note=%q ok=%v", i, r, rank, note, ok)
		}
		seen[r.ID] = true
	}
	if rank, note, ok := Rank("fireworks.unknown"); ok || rank != 0 || note != "" {
		t.Fatalf("unknown id resolved: rank=%d note=%q ok=%v", rank, note, ok)
	}
}

// Lemonade reports Fireworks models under either the short name or the full
// account path (the Python side handles both — see
// tests/unit/test_fireworks_catalog.py). Ranking the short form only would
// leave the long form unranked: the same silent no-op this list replaced.
func TestRankMatchesTheFullAccountPathForm(t *testing.T) {
	for i, r := range RecommendedModels {
		short := strings.TrimPrefix(r.ID, "fireworks.")
		long := "fireworks.accounts/fireworks/models/" + short
		rank, note, ok := Rank(long)
		if !ok || rank != i+1 || note != r.Note {
			t.Fatalf("%q did not rank as %s: rank=%d note=%q ok=%v", long, r.ID, rank, note, ok)
		}
	}
}

// The provider stays in the key: a gateway model sharing a Fireworks model's
// name is a different model and must not inherit its rank.
func TestRankDoesNotMatchAcrossProviders(t *testing.T) {
	short := strings.TrimPrefix(TopRecommendation().ID, "fireworks.")
	for _, id := range []string{"amd." + short, short, "amd.accounts/fireworks/models/" + short} {
		if rank, _, ok := Rank(id); ok {
			t.Fatalf("%q inherited rank %d from a Fireworks recommendation", id, rank)
		}
	}
}

func TestErrorsNeverReflectProviderBodyOrFollowRedirects(t *testing.T) {
	for _, status := range []int{301, 400, 401, 403, 404, 409, 500} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Location", "https://example.com/key")
				w.WriteHeader(status)
				fmt.Fprint(w, "secret-reflected-value")
			}))
			defer s.Close()
			err := New(s.URL).Clear(context.Background(), "fireworks")
			if err == nil || strings.Contains(err.Error(), "secret-reflected-value") {
				t.Fatalf("unsafe error %v", err)
			}
		})
	}
}

// A Lemonade without the cloud API is older than the floor; name it and the
// same remedy the Python side gives, never a version GAIA no longer accepts.
func TestNoCloudAPINamesTheFloor(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusNotFound)
	}))
	defer s.Close()
	err := New(s.URL).Clear(context.Background(), "fireworks")
	if err == nil || !strings.Contains(err.Error(), MinExternalVersion) ||
		!strings.Contains(err.Error(), "gaia daemon restart") ||
		!strings.Contains(err.Error(), "lemonade-server.ai") {
		t.Fatalf("404 error does not name the floor and the remedy: %v", err)
	}
}

func TestProviderURLValidation(t *testing.T) {
	for _, u := range []string{"http://gateway.example/v1", "http://localhost/v1", "https://user:secret@example.com/v1", "https://example.com/v1?key=secret", "file:///tmp/key"} {
		if validateURL(u, false) == nil {
			t.Errorf("accepted %s", u)
		}
	}
	if validateURL("https://gateway.example/v1", false) != nil {
		t.Fatal("HTTPS gateway rejected")
	}
	if validateURL("https://gateway.example/v1", true) == nil {
		t.Fatal("remote administration accepted")
	}
}
func TestLocalCatalogRecognizesOnlyLoadedLlamaCppModels(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"data":[
            {"id":"active","owned_by":"llamacpp","meta":{"n_ctx":32768}},
            {"id":"unloaded","owned_by":"llamacpp"},
            {"id":"missing","owned_by":"llamacpp","meta":{"n_ctx":4096},"downloaded":false},
            {"id":"other","owned_by":"other","meta":{"n_ctx":4096}},
            {"id":"embed","owned_by":"llamacpp","meta":{"n_ctx":4096},"labels":["embeddings"]}
        ]}`)
	}))
	defer s.Close()
	models, err := New(s.URL).Models(context.Background(), "local")
	if err != nil || len(models) != 1 || models[0].ID != "active" || !models[0].Downloaded || models[0].ContextLength != 32768 {
		t.Fatalf("models = %+v, error = %v", models, err)
	}
}

func TestLocalCatalogExcludesCloudAndNonChat(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"data":[{"id":"Gemma-4","downloaded":true},{"id":"fireworks.gemma","downloaded":true},{"id":"qwen","downloaded":false},{"id":"embed","downloaded":true,"labels":["embeddings"]}]}`)
	}))
	defer s.Close()
	models, err := New(s.URL).Models(context.Background(), "local")
	if err != nil || len(models) != 1 || models[0].ID != "Gemma-4" {
		t.Fatalf("%v %v", models, err)
	}
}

func TestAMDGatewayCustomHeaderAndRuntimeKey(t *testing.T) {
	var installed, authenticated, cleared bool
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		if r.Method == http.MethodPost {
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Error(err)
				w.WriteHeader(http.StatusBadRequest)
				return
			}
		}
		switch r.URL.Path {
		case "/api/v1/install":
			installed = body["provider"] == "amd" && body["base_url"] == "https://gateway.example/v1" && body["auth_header_name"] == "api-key" && body["auth_header_prefix"] == "" && body["wire_format"] == "openai" && body["api_key"] == nil
		case "/api/v1/cloud/auth":
			authenticated = body["provider"] == "amd" && body["api_key"] == "test-key"
		case "/api/v1/models":
			fmt.Fprint(w, `{"data":[{"id":"amd.gemma","recipe":"cloud","cloud_provider":"amd"},{"id":"fireworks.gemma","recipe":"cloud","cloud_provider":"fireworks"}]}`)
			return
		case "/api/v1/cloud/auth/amd":
			cleared = r.Method == http.MethodDelete
		default:
			t.Errorf("unexpected path: %s", r.URL.Path)
		}
		fmt.Fprint(w, `{}`)
	}))
	defer s.Close()
	c := New(s.URL)
	if err := c.Configure(context.Background(), Provider{Name: "amd", BaseURL: "https://gateway.example/v1", Header: "api-key"}, "test-key"); err != nil {
		t.Fatal(err)
	}
	models, err := c.Models(context.Background(), "amd")
	if err != nil || len(models) != 1 || models[0].ID != "amd.gemma" {
		t.Fatalf("AMD discovery failed: %v", err)
	}
	if err := c.Clear(context.Background(), "amd"); err != nil {
		t.Fatal(err)
	}
	if !installed || !authenticated || !cleared {
		t.Fatal("gateway configuration or key lifecycle failed")
	}
}

func TestSameCloudModel(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want bool
	}{
		{"fireworks.glm-5p3-flash", "fireworks.accounts/fireworks/models/glm-5p3-flash", true},
		{"amd.DeepSeek-V4.1-Flash", "amd.deepseek-v4.1-flash", true},
		{"amd.DeepSeek-V4.1-Flash", "amd.DeepSeek-V4-Flash", false},
		{"amd.glm-5p3-flash", "fireworks.glm-5p3-flash", false},
	} {
		if got := SameCloudModel(c.a, c.b); got != c.want {
			t.Errorf("SameCloudModel(%q, %q) = %v, want %v", c.a, c.b, got, c.want)
		}
	}
}

func TestEvidenceFollowsTheRankedEntryInEitherIDForm(t *testing.T) {
	for _, r := range RecommendedModels {
		long := "fireworks.accounts/fireworks/models/" + strings.TrimPrefix(r.ID, "fireworks.")
		if Evidence(r.ID) != r.Evidence || Evidence(long) != r.Evidence {
			t.Fatalf("%s: evidence %q / %q, want %q", r.ID, Evidence(r.ID), Evidence(long), r.Evidence)
		}
	}
	if Evidence("fireworks.unknown") != "" || Evidence("amd."+strings.TrimPrefix(RecommendedModels[0].ID, "fireworks.")) != "" {
		t.Fatal("evidence must be empty for an unranked id or another provider")
	}
}

// Every figure a "Measured:" line shows must still be the published one. A
// number nobody can trace back to a run is an assertion wearing a measurement's
// clothes, so an edit to either side has to touch both.
func TestEvidenceIsTranscribed(t *testing.T) {
	for _, r := range RecommendedModels {
		src, ok := EvidenceSource[r.ID]
		if (r.Evidence != "") != ok {
			t.Fatalf("%s: evidence %q but source present=%v — a shown figure needs a source, and an unshown one needs none", r.ID, r.Evidence, ok)
		}
		if !ok {
			continue
		}
		for _, cell := range []string{src.Passed, src.Quality, src.Cost} {
			if !strings.Contains(r.Evidence, cell) {
				t.Fatalf("%s: evidence %q dropped published cell %q", r.ID, r.Evidence, cell)
			}
		}
	}
	for id := range EvidenceSource {
		if _, _, ok := Rank(id); !ok {
			t.Fatalf("%s is sourced but no longer ranked", id)
		}
	}
}

// The picker groups and labels Fireworks rows from recommended_models.json but
// ranks them from RecommendedModels; the two must name the same models in the
// same order, or the ★ group and the #rank labels disagree.
func TestFireworksRecommendationsMatchTheRanking(t *testing.T) {
	listed := RecommendedFor("fireworks")
	if len(listed) != len(RecommendedModels) {
		t.Fatalf("recommended_models.json lists %d Fireworks models, the ranking %d", len(listed), len(RecommendedModels))
	}
	for i, r := range RecommendedModels {
		if listed[i].ID != r.ID {
			t.Fatalf("Fireworks entry %d is %s in recommended_models.json but %s in the ranking", i, listed[i].ID, r.ID)
		}
	}
}

// AMD's gateway 401s a bearer token; registering one left users with an
// authenticated-looking provider that discovered zero models.
func TestConfigureRefusesABearerHeaderForAMDsGateway(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Errorf("nothing may reach Lemonade, got %s %s", r.Method, r.URL.Path)
	}))
	defer s.Close()
	c := New(s.URL)
	bearer := Provider{Name: "amd", BaseURL: AMDGatewayURL, Header: "Authorization", Prefix: "Bearer "}
	if err := c.Configure(context.Background(), bearer, "test-key"); err == nil ||
		!strings.Contains(err.Error(), AMDGatewayAuthHeader) {
		t.Fatalf("err = %v, want a refusal naming %s", err, AMDGatewayAuthHeader)
	}
}

func TestIsAMDGateway(t *testing.T) {
	for base, want := range map[string]bool{
		AMDGatewayURL:                        true,
		"https://LLM-API.amd.com/other/v1":   true,
		"https://gateway.example/v1":         false,
		"https://llm-api.amd.com.evil.io/v1": false,
		"":                                   false,
	} {
		if got := IsAMDGateway(base); got != want {
			t.Errorf("IsAMDGateway(%q) = %v, want %v", base, got, want)
		}
	}
}

func TestRequestClassifiesCloud404(t *testing.T) {
	cases := []struct {
		name    string
		body    string
		want    []string
		notWant []string
	}{
		{
			name:    "unregistered provider",
			body:    `{"error":{"message":"Cloud provider 'amd' is not installed. Call POST /v1/install first.","type":"invalid_request"}}`,
			want:    []string{"registered for this provider yet", "Connect it again from this panel"},
			notWant: []string{"older than", "gaia gateway install"},
		},
		{
			name:    "detail wins over not_found type",
			body:    `{"error":{"message":"Cloud provider 'amd' is not installed. Call POST /v1/install first.","type":"not_found"}}`,
			want:    []string{"Connect it again from this panel"},
			notWant: []string{"older than", "gaia gateway install"},
		},
		{
			name:    "old server with not_found type",
			body:    `{"error":{"message":"not found","type":"not_found"}}`,
			want:    []string{"older than", MinExternalVersion, UpgradeHint},
			notWant: []string{"gaia gateway install", "Connect it again from this panel"},
		},
		{
			name:    "old server with no type",
			body:    `{"error":{"message":"missing"}}`,
			want:    []string{"older than", MinExternalVersion},
			notWant: []string{"gaia gateway install", "Connect it again from this panel"},
		},
		{
			name:    "other error keeps Lemonade's detail",
			body:    `{"error":{"message":"provider is misconfigured","type":"invalid_request"}}`,
			want:    []string{"provider is misconfigured"},
			notWant: []string{"older than", "gaia gateway install", "Connect it again from this panel"},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("LEMONADE_API_KEY", "local-key")
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(http.StatusNotFound)
				fmt.Fprint(w, tc.body)
			}))
			defer s.Close()
			err := New(s.URL).request(context.Background(), http.MethodPost, "/cloud/auth", map[string]string{"provider": "amd"}, nil)
			if err == nil {
				t.Fatal("expected an error")
			}
			for _, want := range tc.want {
				if !strings.Contains(err.Error(), want) {
					t.Errorf("error %q does not contain %q", err, want)
				}
			}
			for _, notWant := range tc.notWant {
				if strings.Contains(err.Error(), notWant) {
					t.Errorf("error %q unexpectedly contains %q", err, notWant)
				}
			}
		})
	}
}

func TestInstall404KeepsTheVersionHint(t *testing.T) {
	t.Setenv("LEMONADE_API_KEY", "local-key")
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusNotFound)
		fmt.Fprint(w, `{"error":{"message":"Cloud provider 'amd' is not installed.","type":"invalid_request"}}`)
	}))
	defer s.Close()
	err := New(s.URL).request(context.Background(), http.MethodPost, "/install", map[string]any{"backend": "cloud"}, nil)
	if err == nil || !strings.Contains(err.Error(), "older than") ||
		strings.Contains(err.Error(), "gaia gateway install") ||
		strings.Contains(err.Error(), "Connect it again from this panel") {
		t.Fatalf("install 404 should keep the version hint: %v", err)
	}
}

func TestClearClassifiesTheDelete404(t *testing.T) {
	cases := []struct {
		name        string
		body        string
		wantCleared bool
		wantError   string
	}{
		{
			name:        "unregistered provider",
			body:        `{"error":{"message":"Cloud provider 'fireworks' is not installed. Call POST /v1/install first.","type":"invalid_request"}}`,
			wantCleared: true,
		},
		{
			name:      "old server",
			body:      `{"error":{"message":"not found","type":"not_found"}}`,
			wantError: "older than",
		},
		{
			name:      "other error",
			body:      `{"error":{"message":"provider is misconfigured","type":"invalid_request"}}`,
			wantError: "provider is misconfigured",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("LEMONADE_API_KEY", "local-key")
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodDelete ||
					!strings.HasSuffix(r.URL.Path, "/cloud/auth/fireworks") {
					t.Errorf("unexpected %s %s", r.Method, r.URL.Path)
				}
				w.WriteHeader(http.StatusNotFound)
				fmt.Fprint(w, tc.body)
			}))
			defer s.Close()
			err := New(s.URL).Clear(context.Background(), "fireworks")
			if tc.wantCleared {
				if err != nil {
					t.Fatalf("an unregistered provider should clear: %v", err)
				}
				return
			}
			if err == nil || !strings.Contains(err.Error(), tc.wantError) {
				t.Fatalf("expected %q, got %v", tc.wantError, err)
			}
		})
	}
}
