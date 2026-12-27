// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package gateway

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
)

func press(t *testing.T, m GatewayModel, key string) (GatewayModel, tea.Cmd) {
	t.Helper()
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(key)}
	switch key {
	case "enter":
		msg = tea.KeyMsg{Type: tea.KeyEnter}
	case "down":
		msg = tea.KeyMsg{Type: tea.KeyDown}
	case "esc":
		msg = tea.KeyMsg{Type: tea.KeyEsc}
	}
	next, cmd := m.Update(msg)
	return next.(GatewayModel), cmd
}

// modelScreen is the model list with its own gateway.json and config.json.
func modelScreen(t *testing.T, config string, state State, ids ...string) (GatewayModel, string) {
	t.Helper()
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	t.Setenv("GAIA_GATEWAY_FILE", filepath.Join(dir, "gateway.json"))
	t.Setenv("GAIA_CONFIG_FILE", configPath)
	if err := os.WriteFile(configPath, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	m := New(&Client{}, nil)
	m.haveInit = true
	m.stage = stageModels
	m.state = state
	for _, id := range ids {
		m.models = append(m.models, Model{ID: id})
	}
	return m, configPath
}

func savedConfig(t *testing.T, path string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	config := map[string]any{}
	if err := json.Unmarshal(raw, &config); err != nil {
		t.Fatal(err)
	}
	return config
}

// The whole first connection: test the URL, register it with Lemonade, enter a
// token, and land on a model that agents will use.
func TestConnectingFromTheURLToAWorkingDefaultModel(t *testing.T) {
	newFakeDaemon(t)
	gatewaySrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
	}))
	t.Cleanup(gatewaySrv.Close)

	var installed map[string]any
	lem := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.Method + " " + r.URL.Path {
		case "POST /api/v1/install":
			_ = json.NewDecoder(r.Body).Decode(&installed)
			writeJSON(w, map[string]any{"auth_state": map[string]any{}})
		case "POST /api/v1/cloud/auth":
			writeJSON(w, map[string]any{"models_discovered": 1, "auth_state": map[string]any{"runtime_key_set": true}})
		case "GET /api/v1/models":
			writeJSON(w, map[string]any{"data": []any{
				map[string]any{"id": Provider + ".some-model", "recipe": "cloud", "cloud_provider": Provider},
			}})
		default:
			writeJSON(w, map[string]any{})
		}
	}))
	t.Cleanup(lem.Close)

	m, configPath := modelScreen(t, `{"theme": "dark"}`, State{BaseURL: gatewaySrv.URL})
	m.client = NewClientAt(lem.URL + "/api/v1")
	m.stage = stageURL
	m.urlInput.SetValue(gatewaySrv.URL)

	m, cmd := press(t, m, "enter")
	for i := 0; i < 2; i++ { // the probe, then the registration
		if cmd == nil {
			t.Fatalf("stopped at step %d: %q", i, m.errMsg)
		}
		var next tea.Model
		next, cmd = m.Update(cmd())
		m = next.(GatewayModel)
	}
	if m.stage != stageToken {
		t.Fatalf("stage = %d (%q), want the token step", m.stage, m.errMsg)
	}
	if installed["provider"] != Provider || installed["base_url"] != gatewaySrv.URL {
		t.Fatalf("Lemonade was asked to register %v", installed)
	}

	m.tokenInput.SetValue("secret-token")
	m, cmd = press(t, m, "enter")
	if m.tokenInput.Value() != "" || strings.Contains(m.View(), "secret-token") {
		t.Fatal("the token stayed on the screen")
	}
	next, _ := m.Update(cmd())
	next, _ = next.(GatewayModel).Update(next.(GatewayModel).fetchModels()())
	m = next.(GatewayModel)

	want := Provider + ".some-model"
	if m.ActiveModel() != want {
		t.Fatalf("active model %q (%q), want %q", m.ActiveModel(), m.errMsg, want)
	}
	config := savedConfig(t, configPath)
	if config["default_model"] != want || config["theme"] != "dark" {
		t.Fatalf("config.json = %v, want the model added and the rest kept", config)
	}
}

func TestEnterMakesTheModelUnderTheCursorTheDefault(t *testing.T) {
	m, configPath := modelScreen(t, `{"default_model": "amd.a"}`,
		State{ActiveModel: "amd.a", EnabledModels: []string{"amd.a"}}, "amd.a", "amd.b")
	m, _ = press(t, m, "down")
	m, _ = press(t, m, "enter")
	if m.ActiveModel() != "amd.b" || savedConfig(t, configPath)["default_model"] != "amd.b" {
		t.Fatalf("active %q, config %v; want amd.b in both", m.ActiveModel(), savedConfig(t, configPath))
	}
	saved, err := LoadState()
	if err != nil || saved.ActiveModel != "amd.b" || !saved.IsEnabled("amd.b") {
		t.Fatalf("gateway.json = %+v (%v)", saved, err)
	}
}

// Turning off the active model must stop agents using it, as `gaia gateway
// disable` does, and must not touch a default the user chose elsewhere.
func TestTurningOffTheActiveModelMovesTheDefault(t *testing.T) {
	cases := []struct {
		name, before string
		enabled      []string
		active, want string
	}{
		{"the next enabled model takes over", "amd.a", []string{"amd.a", "amd.b"}, "amd.b", "amd.b"},
		{"none is left", "amd.a", []string{"amd.a"}, "", ""},
		{"the default is a local model", "Local-GGUF", []string{"amd.a", "amd.b"}, "amd.b", "Local-GGUF"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			m, configPath := modelScreen(t, `{"default_model": "`+c.before+`"}`,
				State{ActiveModel: "amd.a", EnabledModels: c.enabled}, "amd.a", "amd.b")
			m, _ = press(t, m, " ")
			if m.errMsg != "" || m.ActiveModel() != c.active {
				t.Fatalf("active %q, error %q; want %q", m.ActiveModel(), m.errMsg, c.active)
			}
			if got := savedConfig(t, configPath)["default_model"]; got != c.want {
				t.Fatalf("agents still run %q, want %q", got, c.want)
			}
		})
	}
}

func TestEscLeavesTheGatewayFromEveryStep(t *testing.T) {
	for _, s := range []stage{stageURL, stageToken, stageModels} {
		m, _ := modelScreen(t, `{}`, State{})
		m.stage = s
		_, cmd := press(t, m, "esc")
		if cmd == nil {
			t.Fatalf("esc does nothing on step %d", s)
		}
		if _, ok := cmd().(CloseMsg); !ok {
			t.Fatalf("esc on step %d did not close the screen", s)
		}
	}
}
