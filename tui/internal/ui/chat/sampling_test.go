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

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/lemonade"
)

func samplingServer(t *testing.T, body string) string {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasSuffix(r.URL.Path, "/health") || body == "" {
			http.NotFound(w, r)
			return
		}
		io.WriteString(w, body)
	}))
	t.Cleanup(server.Close)
	return server.URL + "/api/v1"
}

func samplingSubmit(m ChatModel, line string) ChatModel {
	updated, cmd := m.submit(line)
	if cmd != nil {
		updated, _ = updated.(ChatModel).Update(cmd())
	}
	return updated.(ChatModel)
}

func TestSamplingPersistsAndResetsOnlyTheCurrentModel(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	const original = `{"last_model":"qwen","context_sizes":{"qwen":65536},"thinking_levels":{"USER.Qwen":"high","other":"low"},"chat_sampling":{"other":{"temperature":0.3},"USER.Qwen":{"top_k":6}}}`
	if err := os.WriteFile(path, []byte(original), 0600); err != nil {
		t.Fatal(err)
	}

	base := samplingServer(t, `{"all_models_loaded":[{"model_name":"qwen"}]}`)
	submit := func(line, want string) {
		t.Helper()
		// Start fresh each time: the answer must come from the saved file.
		m := nativeChat(t).WithExpectedModel("qwen")
		m.lemonadeBaseURL = base
		next := samplingSubmit(m, line)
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
	base = samplingServer(t, `{"all_models_loaded":[{"model_name":"qwen","reasoning_effort_levels":["medium"]}]}`)
	submit("/sampling thinking medium", "Saved")
	submit("/sampling", "thinking = medium")
	submit("/sampling thinking auto", "Saved")
	submit("/sampling", "thinking = auto")
	submit("/sampling top-k auto", "Saved")
	submit("/sampling", "top_k = auto")
	base = samplingServer(t, `{"all_models_loaded":[]}`)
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
	m.lemonadeBaseURL = samplingServer(t, `{}`)
	for _, arg := range []string{"invalid", "temperature -1", "temperature 2.1", "temperature NaN", "top_k 1.1", "top-k 2147483648", "top-p 1.1", "min-p -1", "repeat-penalty Inf", "thinking high!", "other auto", "reset now"} {
		if next := samplingSubmit(m, "/sampling "+arg); next.streaming || gateError(next) == "" {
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

func TestSamplingEditsTheExplicitRelayTargetBeforeTheDisplayCatchesUp(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	c := &relayClient{turnModel: "D"}
	m := NewChatModelForCatalogAgent(c, setupAgentID, "GAIA").WithExpectedModel("c")
	m.width, m.height = 120, 30
	next := samplingSubmit(m, "/sampling temperature 0")
	if err := gateError(next); err != "" {
		t.Fatal(err)
	}
	if values, err := lemonade.ReadSampling("D"); err != nil || values["temperature"] != 0.0 {
		t.Fatalf("explicit model has %v, %v", values, err)
	}
	if values, err := lemonade.ReadSampling("c"); err != nil || len(values) != 0 {
		t.Fatalf("changed the gate model: %v, %v", values, err)
	}
}

func TestSamplingRequiresAJSONIntegerForTopK(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	for _, value := range []string{"1.0", "1e0", "2.1", "true", `"1"`} {
		if err := os.WriteFile(path, []byte(`{"chat_sampling":{"Gufo":{"top_k":`+value+`}}}`), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := lemonade.ReadSampling("Gufo"); err == nil {
			t.Errorf("accepted top_k %s", value)
		}
	}
	if err := os.WriteFile(path, []byte(`{"chat_sampling":{"Gufo":{"top_k":0,"temperature":1e-1}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if values, err := lemonade.ReadSampling("Gufo"); err != nil || values["top_k"] != int64(0) || values["temperature"] != 0.1 {
		t.Fatalf("valid settings changed: %v, %v", values, err)
	}
}

func TestSamplingValidatesThinkingBeforeSaving(t *testing.T) {
	for _, tc := range []struct{ model, health, value, want string }{
		{"Qwen4-35B-A3B-GGUF", `{}`, "medium", ""},
		{"user.Qwen4-35B-A3B-GGUF", `{}`, "hgih", ""},
		{"Qwen4-35B-A3B-Loom", "", "high", "thinking_levels"},
		{"Qwen4-35B-A3B-GGUF", `{"all_models_loaded":[{"model_name":"Qwen4-35B-A3B-GGUF","reasoning_effort_levels":["medium","none"]}]}`, "medium", "reasoning_effort"},
		{"Qwen4-35B-A3B-GGUF", `{"all_models_loaded":[{"model_name":"Qwen4-35B-A3B-GGUF","reasoning_effort_levels":["medium","none"]}]}`, "high", ""},
		{"Gufo", `{"all_models_loaded":[{"model_name":"Other","reasoning_effort_levels":["medium"]}]}`, "medium", ""},
		{"Gufo", `{"all_models_loaded":[{"model_name":"Other","reasoning_effort_levels":1},{"id":"user.Gufo","reasoning_effort_levels":["medium"]}]}`, "medium", "reasoning_effort"},
		{"Gufo", "", "high", ""},
		{"Gufo", `{"all_models_loaded":[{"model_name":"Gufo","reasoning_effort_levels":["off","low"]}]}`, "off", "reasoning_effort"},
		{"Mystery", `{}`, "on", "enable_thinking"},
		{"Qwen3.5-2B-GGUF", `{"all_models_loaded":[{"model_name":"Qwen3.5-2B-GGUF","reasoning_effort_levels":["on","high"]}]}`, "on", ""},
		{"user.Qwen3.5-4B-Text-GGUF", "", "high", ""},
		{"Qwen3.5-4B-GGUF", "", "off", "enable_thinking"},
	} {
		t.Run(tc.model+"-"+tc.value, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "config.json")
			t.Setenv("GAIA_CONFIG_FILE", path)
			m := nativeChat(t)
			m.modelID = tc.model
			m.lemonadeBaseURL = samplingServer(t, tc.health)
			next := samplingSubmit(m, "/sampling thinking "+tc.value)
			raw, err := os.ReadFile(path)
			if tc.want == "" {
				if !os.IsNotExist(err) || !strings.Contains(gateError(next), "Choose") {
					t.Fatalf("rejected edit should give choices and no write: %q, %v, %s", gateError(next), err, raw)
				}
			} else if err != nil || !strings.Contains(string(raw), tc.want) || gateError(next) != "" {
				t.Fatalf("expected %s, got %s, %v, %s", tc.want, raw, err, gateError(next))
			}
		})
	}
}

func TestSamplingPendingChoiceCannotUndoReset(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	m := nativeChat(t)
	m.modelID = "Qwen4-35B-A3B-GGUF"
	m.lemonadeBaseURL = samplingServer(t, `{}`)
	pending, cmd := m.submit("/sampling thinking high")
	reset := samplingSubmit(pending.(ChatModel), "/sampling reset")
	reset.Update(cmd())
	values, err := lemonade.DisplaySampling(m.modelID)
	if err != nil || len(values) != 0 {
		t.Fatalf("reset lost to late discovery: %+v %v", values, err)
	}
}

func TestSamplingRelayPicksUpALaterDesktopSave(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	c := &relayClient{}
	m := NewChatModelForCatalogAgent(c, setupAgentID, "GAIA").WithExpectedModel("Gufo")
	m.width, m.height = 120, 30
	if c.TurnModel() != "" {
		t.Fatal("no overrides at launch")
	}
	if err := os.WriteFile(path, []byte(`{"last_model":"Wrong","chat_sampling":{"user.GUFO":{"temperature":0.3}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	_, cmd := m.sendQuery("hi")
	findBatchedMsg(cmd, func(msg tea.Msg) bool { _, ok := msg.(channelReadyMsg); return ok })
	if c.TurnModel() != "Gufo" {
		t.Fatalf("first message after desktop save used %q", c.TurnModel())
	}
}
