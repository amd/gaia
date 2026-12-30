// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/lemonade"
)

func TestSamplingPersistsAndResetsOnlyTheCurrentModel(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	const original = `{"last_model":"qwen","context_sizes":{"qwen":65536},"thinking_levels":{"USER.Qwen":"high","other":"low"},"chat_sampling":{"other":{"temperature":0.3},"USER.Qwen":{"top_k":6}}}`
	if err := os.WriteFile(path, []byte(original), 0600); err != nil {
		t.Fatal(err)
	}

	submit := func(line, want string) {
		t.Helper()
		// Start fresh each time: the answer must come from the saved file.
		m := nativeChat(t).WithExpectedModel("qwen")
		updated, _ := m.submit(line)
		next := updated.(ChatModel)
		if sentToModel(next) || len(next.messages) == 0 || !strings.Contains(next.messages[len(next.messages)-1].Content, want) {
			t.Fatalf("%s wanted %q, got %+v", line, want, next.messages)
		}
	}
	submit("/sampling", "thinking = high")
	submit("/SAMPLING temperature 0", "Saved")
	submit("/sampling top-k 0", "Saved")
	submit("/sampling top_p 1", "Saved")
	submit("/sampling min_p 0.05", "Saved")
	submit("/sampling repeat_penalty 1.25", "Saved")
	submit("/sampling show", "temperature = 0 · top_p = 1 · top_k = 0 · min_p = 0.05 · repeat_penalty = 1.25")
	submit("/sampling thinking off", "Saved")
	submit("/sampling", "thinking = off")
	submit("/sampling thinking medium", "Saved")
	submit("/sampling", "thinking = medium")
	submit("/sampling thinking auto", "Saved")
	submit("/sampling", "thinking = auto")
	submit("/sampling top-k auto", "Saved")
	submit("/sampling", "top_k = auto")
	submit("/sampling thinking on", "Saved")
	submit("/sampling", "thinking = on")
	submit("/sampling reset", "Restored")
	submit("/sampling", "temperature = auto")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc["last_model"] != "qwen" || doc["context_sizes"].(map[string]any)["qwen"] != 65536.0 ||
		len(doc["thinking_levels"].(map[string]any)) != 1 || doc["thinking_levels"].(map[string]any)["other"] != "low" ||
		len(doc["chat_sampling"].(map[string]any)) != 1 {
		t.Fatalf("wrong config after reset: %s", raw)
	}
	other, err := lemonade.ReadSampling("other")
	if err != nil || other["temperature"] != 0.3 {
		t.Fatalf("changed another model: %+v %v", other, err)
	}
}

func TestSamplingRejectsInvalidCommandsAndUnavailableModels(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	m := nativeChat(t)
	m.modelID = "Qwen4-35B-A3B-Gufo"
	for _, arg := range []string{"invalid", "temperature -1", "temperature 2.1", "temperature NaN", "top_k 1.1", "top-k 2147483648", "top-p 1.1", "min-p -1", "repeat-penalty Inf", "thinking high!", "other auto", "reset now"} {
		updated, _ := m.submit("/sampling " + arg)
		if next := updated.(ChatModel); next.streaming || gateError(next) == "" {
			t.Fatalf("accepted %q", arg)
		}
	}
	m.modelRemote = true
	for _, other := range []ChatModel{m, pythonChat(t)} {
		if other.availableCommandSet()[samplingCommand] {
			t.Fatal("offered an unsupported control")
		}
		updated, _ := other.submit("/sampling temperature 0")
		if next := updated.(ChatModel); next.streaming || gateError(next) == "" {
			t.Fatal("unsupported command sent")
		}
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("unexpected configuration file: %v", err)
	}
	if err := os.WriteFile(path, []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	m.modelRemote = false
	updated, _ := m.submit("/sampling reset")
	if gateError(updated.(ChatModel)) == "" {
		t.Fatal("overwrote corrupt config")
	}
}

func TestSamplingLevelsReadsTheActiveModelsLemonadeEntry(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasSuffix(r.URL.Path, "/health") {
			http.NotFound(w, r)
			return
		}
		io.WriteString(w, `{"all_models_loaded":[{"model_name":"Other","reasoning_effort_levels":["high"]},{"model_name":"user.GUFO","reasoning_effort_levels":["none","low",3,"invalid level","medium","xhigh","none"]}]}`)
	}))
	defer server.Close()
	m := nativeChat(t)
	m.modelID = "gufo"
	m.lemonadeBaseURL = server.URL + "/api/v1"
	_, cmd := m.submit("/sampling levels")
	if cmd == nil {
		t.Fatal("missing Lemonade query")
	}
	updated, _ := m.Update(cmd())
	next := updated.(ChatModel)
	if len(next.messages) == 0 || !strings.Contains(next.messages[len(next.messages)-1].Content, "none, low, medium, xhigh or auto") {
		t.Fatalf("wrong levels: %+v", next.messages)
	}
}

func TestSamplingBindsASaveToTheDisplayedRelayModel(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	c := &relayClient{}
	m := NewChatModelForCatalogAgent(c, setupAgentID, "GAIA").WithExpectedModel("Qwen4-35B-A3B-Gufo")
	m.width, m.height = 120, 30
	updated, _ := m.submit("/sampling temperature 0.2")
	if c.TurnModel() != "Qwen4-35B-A3B-Gufo" || gateError(updated.(ChatModel)) != "" {
		t.Fatalf("wrong relay model: %q, %s", c.TurnModel(), gateError(updated.(ChatModel)))
	}
}

func TestSamplingRestartUsesGateModelAndRespectsExplicitRelayTarget(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	if err := os.WriteFile(path, []byte(`{"default_model":"A","last_model":"B","chat_sampling":{"USER.C":{"temperature":0},"B":{"temperature":1}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ gate, explicit, want string }{
		{"c", "", "c"},  // already saved, pin the model the gate loaded
		{"c", "D", "D"}, // a caller's choice wins
		{"A", "", ""},   // no saved overrides, leave the default alone
		{"", "", ""},    // no gate model, never guess from last_model
	} {
		c := &relayClient{turnModel: tc.explicit}
		NewChatModelForCatalogAgent(c, setupAgentID, "GAIA").WithExpectedModel(tc.gate)
		if c.TurnModel() != tc.want {
			t.Errorf("gate %q explicit %q: got %q, want %q", tc.gate, tc.explicit, c.TurnModel(), tc.want)
		}
	}
}
