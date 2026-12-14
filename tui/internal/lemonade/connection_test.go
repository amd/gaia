// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"testing"
)

func isolatedConnection(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("GAIA_HOME", "")
	t.Setenv("LEMONADE_BASE_URL", "")
	t.Setenv("LEMONADE_API_KEY", "")
	return filepath.Join(home, ".gaia")
}

func writeEmbeddedState(t *testing.T, dir string, port int, key string) {
	t.Helper()
	dir = filepath.Join(dir, "lemonade")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(EmbeddedState{Port: port, APIKey: key})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "state.json"), body, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestEmbeddedConnectionHonorsIsolatedRuntimeAndExplicitOverrides(t *testing.T) {
	defaultDir := isolatedConnection(t)
	writeEmbeddedState(t, defaultDir, 63207, "default-instance-key")
	if ResolveBaseURL("") != "http://localhost:63207/api/v1" || mustKeyFor(t, "") != "default-instance-key" {
		t.Fatal("default embedded connection was not resolved")
	}
	dir := t.TempDir()
	t.Setenv("GAIA_HOME", dir)
	if ReadEmbedded() != nil || ResolveBaseURL("") != DefaultBaseURL || mustKeyFor(t, "") != "" {
		t.Fatal("empty isolated runtime reused the user's unrelated instance")
	}
	writeEmbeddedState(t, dir, 63208, "isolated-instance-key")
	if ResolveBaseURL("") != "http://localhost:63208/api/v1" || mustKeyFor(t, "") != "isolated-instance-key" {
		t.Fatal("GAIA_HOME was not used for the connection")
	}
	t.Setenv("LEMONADE_BASE_URL", "https://router.example/api/v1/")
	if ResolveBaseURL("") != "https://router.example/api/v1" || mustKeyFor(t, "") != "" {
		t.Fatal("explicit server did not win, or inherited the embedded key")
	}
	t.Setenv("LEMONADE_API_KEY", " explicit-key ")
	if mustKeyFor(t, "") != "explicit-key" {
		t.Fatal("explicit credential did not win")
	}
	if ResolveBaseURL("http://localhost:62300/api/v1/") != "http://localhost:62300/api/v1" {
		t.Fatal("the agent's selected server was replaced by environment discovery")
	}
}

func TestEmbeddedCredentialOnlyBelongsToRecordedEndpoint(t *testing.T) {
	dir := isolatedConnection(t)
	writeEmbeddedState(t, dir, 63207, "private-router-key")
	for _, base := range []string{
		"http://localhost:63207/api/v1", "http://127.0.0.1:63207/api/v1", "http://[::1]:63207/api/v1",
	} {
		if mustKeyFor(t, base) != "private-router-key" {
			t.Errorf("matching endpoint %q did not receive its key", base)
		}
	}
	for _, base := range []string{
		"http://localhost:13305/api/v1", "http://127.0.0.2:63207/api/v1",
		"https://localhost:63207/api/v1", "https://router.example:63207/api/v1",
		"http://localhost.attacker.example:63207/api/v1", "http://user@localhost:63207/api/v1",
		"http://localhost:63207/api/v1?key=anything", "http://localhost:63207/api/v1#other",
		"://invalid",
	} {
		if mustKeyFor(t, base) != "" {
			t.Errorf("unrelated endpoint %q received the embedded key", base)
		}
	}
}

func TestLemonadeOriginsNormalizeWithoutChangingExplicitAPIPaths(t *testing.T) {
	isolatedConnection(t)
	for _, tc := range []struct{ input, want string }{
		{"http://localhost:13305", DefaultBaseURL},
		{"http://localhost:13305/", DefaultBaseURL},
		{"https://router.example", "https://router.example/api/v1"},
		{"http://localhost:13305/api/v1/", DefaultBaseURL},
		{"http://localhost:13305/v1/", "http://localhost:13305/v1"},
		{"https://router.example/lemonade/api/v1", "https://router.example/lemonade/api/v1"},
	} {
		t.Run(tc.input, func(t *testing.T) {
			t.Setenv("LEMONADE_BASE_URL", tc.input)
			if ResolveBaseURL("") != tc.want || New("").BaseURL != tc.want || New(tc.input).BaseURL != tc.want {
				t.Fatalf("client and shared resolver disagree for %q", tc.input)
			}
		})
	}
}

func TestInvalidEmbeddedStateDoesNotInventConnection(t *testing.T) {
	dir := isolatedConnection(t)
	for _, port := range []int{0, -1, 65536} {
		writeEmbeddedState(t, dir, port, "private-router-key")
		if ReadEmbedded() != nil || ResolveBaseURL("") != DefaultBaseURL || mustKeyFor(t, "") != "" {
			t.Fatalf("invalid port %d supplied a connection", port)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "lemonade", "state.json"), []byte("{invalid"), 0o600); err != nil {
		t.Fatal(err)
	}
	if ReadEmbedded() != nil {
		t.Fatal("malformed embedded state was accepted")
	}
}

func TestCloudProviderClientUsesEmbeddedConnectionWithoutExportedCredentials(t *testing.T) {
	isolatedConnection(t)
	dir := t.TempDir()
	t.Setenv("GAIA_HOME", dir)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/system-info" || r.Header.Get("Authorization") != "Bearer isolated-router-key" {
			t.Error("provider client did not use embedded URL and credential")
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		_, _ = w.Write([]byte(`{"cloud":{"providers":[{"name":"fireworks","runtime_key_set":true}]}}`))
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	port, _ := strconv.Atoi(u.Port())
	writeEmbeddedState(t, dir, port, "isolated-router-key")
	providers, err := New("").Providers(context.Background())
	if err != nil || len(providers) != 1 || providers[0].Name != "fireworks" {
		t.Fatalf("embedded provider discovery failed: %v", err)
	}
}

// The state file exists only while GAIA's server runs, so a stopped install has
// to be recognised from the unpacked binary.
func TestEmbeddedInstalledSurvivesAStoppedServer(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("GAIA_HOME", dir)
	if EmbeddedInstalled() {
		t.Fatal("an empty GAIA_HOME reported an installed server")
	}
	dist := filepath.Join(dir, "lemonade", "dist", "2026.39.1")
	if err := os.MkdirAll(dist, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dist, "lemond.exe"), nil, 0o755); err != nil {
		t.Fatal(err)
	}
	if !EmbeddedInstalled() {
		t.Fatal("an unpacked, stopped server was not recognised")
	}
	if ReadEmbedded() != nil {
		t.Fatal("a stopped server produced connection state")
	}
}

func writeEmbeddedStateWithPID(t *testing.T, dir string, pid, port int) {
	t.Helper()
	dir = filepath.Join(dir, "lemonade")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(EmbeddedState{PID: pid, Port: port, APIKey: "k"})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "state.json"), body, 0o600); err != nil {
		t.Fatal(err)
	}
}

// A crash or reboot leaves state.json behind. Following it sent the TUI to a
// dead port while a healthy Lemonade answered on the standard one.
func TestEmbeddedStateFromADeadServerIsIgnored(t *testing.T) {
	dir := isolatedConnection(t)

	child := exec.Command(os.Args[0], "-test.run=^$")
	if err := child.Run(); err != nil {
		t.Fatalf("run child: %v", err)
	}
	writeEmbeddedStateWithPID(t, dir, child.Process.Pid, 63209)
	if ReadEmbedded() != nil || ResolveBaseURL("") != DefaultBaseURL || mustKeyFor(t, "") != "" {
		t.Fatal("a dead embedded server's record was followed")
	}

	writeEmbeddedStateWithPID(t, dir, os.Getpid(), 63209)
	if ResolveBaseURL("") != "http://localhost:63209/api/v1" {
		t.Fatal("a live embedded server's record was ignored")
	}
}

func mustKeyFor(t *testing.T, base string) string {
	t.Helper()
	key, err := APIKeyFor(context.Background(), base)
	if err != nil {
		t.Fatalf("APIKeyFor(%q): %v", base, err)
	}
	return key
}

// GAIA's own server, stopped: another Lemonade may hold the standard port, and
// it is not the one this install was set up with.
func TestStoppedOwnServerResolvesToItsLastPortNotTheStandardOne(t *testing.T) {
	dir := isolatedConnection(t)
	lemonadeDir := filepath.Join(dir, "lemonade")
	if err := os.MkdirAll(filepath.Join(lemonadeDir, "dist", "v1"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(lemonadeDir, "last_port.json"), []byte(`{"port": 53237}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := ResolveBaseURL(""); got != DefaultBaseURL {
		t.Fatalf("a PC without GAIA's own server resolved %q", got)
	}
	if err := os.WriteFile(filepath.Join(lemonadeDir, "dist", "v1", "lemond.exe"), nil, 0o700); err != nil {
		t.Fatal(err)
	}
	if got := ResolveBaseURL(""); got != "http://localhost:53237/api/v1" {
		t.Fatalf("stopped own server resolved %q", got)
	}
	if key := mustKeyFor(t, ""); key != "" {
		t.Fatalf("a key was sent to a stopped server's address: %q", key)
	}
	t.Setenv("LEMONADE_BASE_URL", "http://localhost:13305")
	if got := ResolveBaseURL(""); got != DefaultBaseURL {
		t.Fatalf("the user's own server was not used: %q", got)
	}
}

func TestDisplayURLHidesTheSignInPart(t *testing.T) {
	cases := map[string]string{
		"http://user:pw-example@127.0.0.1:13305/api/v1": "http://***@127.0.0.1:13305/api/v1",
		"https://user@host/v1":                          "https://***@host/v1",
		"http://localhost:13305/api/v1":                 "http://localhost:13305/api/v1",
		"":                                              "",
	}
	for in, want := range cases {
		if got := DisplayURL(in); got != want {
			t.Errorf("DisplayURL(%q) = %q, want %q", DisplayURL(in), got, want)
		}
	}
}

func TestSignInHiddenSpotsOnlyAMaskedAddress(t *testing.T) {
	if !SignInHidden("http://***@127.0.0.1:13305/api/v1") {
		t.Error("a masked address was not spotted")
	}
	for _, base := range []string{"http://user:pw-example@127.0.0.1:13305/api/v1", "http://localhost:13305/api/v1", ""} {
		if SignInHidden(base) {
			t.Errorf("%q was taken for a masked address", DisplayURL(base))
		}
	}
}

func TestEmbeddedDirExpandsTildeInGaiaHome(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Fatalf("UserHomeDir: %v", err)
	}
	t.Setenv("GAIA_HOME", "~/gaia-elsewhere")
	got, ok := embeddedDir()
	if want := filepath.Join(home, "gaia-elsewhere", "lemonade"); !ok || got != want {
		t.Errorf("embeddedDir() = %q, %v; want %q", got, ok, want)
	}
}

// A LEMONADE_BASE_URL the user chose is theirs to start (#10620): starting the
// PC's Lemonade or GAIA's own only helps when it names the address they answer on.
func TestUnstartableEnvURL(t *testing.T) {
	cases := []struct {
		env  string
		want bool
	}{
		{"", false},
		{"http://localhost:13305/api/v1", false},
		{"http://127.0.0.1:13305", false},
		{"http://[::1]:13305/api/v1/", false},
		{"http://localhost:63207/api/v1", false},
		{"http://127.0.0.1:1/api/v1", true},
		{"http://localhost:8000/api/v1", true},
		{"http://localhost:13305/api/v0", false},
		{"https://localhost:13305/api/v1", true},
		{"http://192.168.1.50:13305/api/v1", true},
	}
	for _, tc := range cases {
		t.Run(tc.env, func(t *testing.T) {
			dir := isolatedConnection(t)
			t.Setenv("GAIA_LEMONADE_EMBEDDED", "")
			writeEmbeddedState(t, dir, 63207, "k")
			t.Setenv("LEMONADE_BASE_URL", tc.env)
			got := UnstartableEnvURL()
			if (got != "") != tc.want {
				t.Fatalf("UnstartableEnvURL() = %q, want unstartable=%v", got, tc.want)
			}
			if tc.want && got != normalizeBaseURL(tc.env) {
				t.Errorf("got %q, want the configured address %q", got, normalizeBaseURL(tc.env))
			}
		})
	}

	// GAIA's own credentials file exports its server's address: that one is GAIA's to start.
	isolatedConnection(t)
	t.Setenv("LEMONADE_BASE_URL", "http://127.0.0.1:1/api/v1")
	t.Setenv("GAIA_LEMONADE_EMBEDDED", "1")
	if got := UnstartableEnvURL(); got != "" {
		t.Errorf("GAIA's own exported address was treated as the user's: %q", got)
	}
}
