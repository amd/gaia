// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

func setPolicy(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "policy.json")
	if content != "" {
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("GAIA_POLICY_FILE", path)
	return path
}

func TestPolicyPathFollowsGaiaHome(t *testing.T) {
	home := func() (string, error) { return "/home/u", nil }
	cases := []struct {
		env  map[string]string
		want string
	}{
		{map[string]string{"GAIA_POLICY_FILE": "/p/x.json", "GAIA_HOME": "/h"}, "/p/x.json"},
		// gaia_home(): GAIA_HOME wins over GAIA_CONFIG_DIR, as in Python.
		{map[string]string{"GAIA_HOME": "/h", "GAIA_CONFIG_DIR": "/c"}, filepath.Join("/h", "policy.json")},
		{map[string]string{"GAIA_CONFIG_DIR": "/c"}, filepath.Join("/c", "policy.json")},
		{map[string]string{"GAIA_HOME": "  "}, filepath.Join("/home/u", ".gaia", "policy.json")},
	}
	for _, c := range cases {
		got := PolicyPathFrom(func(k string) string { return c.env[k] }, home)
		if got != c.want {
			t.Errorf("%v: got %q, want %q", c.env, got, c.want)
		}
	}
}

func TestLocalOnlyReadsTheFileAndFailsClosed(t *testing.T) {
	cases := map[string]bool{
		"":                                   false, // no file: cloud allowed
		`{"network_policy":"cloud_allowed"}`: false,
		`{"other_key":1}`:                    false,
		`{"network_policy":"local_ai_only"}`: true,
		`{"network_policy":"offline"}`:       true,
		`{"network_policy":"sometimes"}`:     true, // unknown level: fail closed
		`{not json`:                          true,
		`{"network_policy":null}`:            true,
		`{"network_policy":1}`:               true,
		`[]`:                                 true,
		`null`:                               true,
	}
	for content, want := range cases {
		setPolicy(t, content)
		if got := LocalOnly(); got != want {
			t.Errorf("policy %q: LocalOnly() = %v, want %v", content, got, want)
		}
	}
}

// The table Python's reader runs too (tests/unit/test_local_only.py): the
// two front ends must agree on every file, or one hands out a cloud key the
// other refuses.
func TestLocalOnlyMatchesPythonOnTheSharedTable(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "local_only_policy_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var table struct {
		Cases []struct {
			Name    string  `json:"name"`
			Content *string `json:"content"`
			Build   *struct {
				Prefix string `json:"prefix"`
				Repeat string `json:"repeat"`
				Times  int    `json:"times"`
				Suffix string `json:"suffix"`
			} `json:"build"`
			LocalOnly bool `json:"local_only"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(raw, &table); err != nil {
		t.Fatal(err)
	}
	if len(table.Cases) == 0 {
		t.Fatal("the shared policy table has no cases")
	}
	for _, c := range table.Cases {
		path := filepath.Join(t.TempDir(), "policy.json")
		decode := func(s string) []byte {
			b, err := base64.StdEncoding.DecodeString(s)
			if err != nil {
				t.Fatalf("%s: %v", c.Name, err)
			}
			return b
		}
		var data []byte
		switch {
		case c.Build != nil:
			data = append(decode(c.Build.Prefix), bytes.Repeat(decode(c.Build.Repeat), c.Build.Times)...)
			data = append(data, decode(c.Build.Suffix)...)
		case c.Content != nil:
			data = decode(*c.Content)
		}
		if c.Build != nil || c.Content != nil {
			if err := os.WriteFile(path, data, 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if got := LocalOnlyAt(path); got != c.LocalOnly {
			t.Errorf("%s: LocalOnlyAt = %v, Python reads %v", c.Name, got, c.LocalOnly)
		}
	}
}

func TestLocalOnlyWithNoResolvablePolicyPathFailsClosed(t *testing.T) {
	if !LocalOnlyAt("") {
		t.Error(`LocalOnlyAt("") = false: with no home directory the user's policy can't be read, so Local only can't be confirmed off`)
	}
}

func TestLocalOnlyRefusesCloudSetupButNotRemoval(t *testing.T) {
	setPolicy(t, `{"network_policy":"local_ai_only"}`)
	for _, req := range [][2]string{{"POST", "/install"}, {"POST", "/cloud/auth"}} {
		err := RefuseRequest(req[0], req[1])
		if err == nil || !strings.Contains(err.Error(), "Local only is on") ||
			!strings.Contains(err.Error(), "network_policy cloud_allowed") {
			t.Errorf("%v: %v", req, err)
		}
	}
	for _, req := range [][2]string{{"DELETE", "/cloud/auth/fireworks"}, {"GET", "/models"}, {"POST", "/load"}} {
		if err := RefuseRequest(req[0], req[1]); err != nil {
			t.Errorf("%v refused under Local only: %v", req, err)
		}
	}
}

func TestLocalOnlyAllowsOnlyKnownLocalInstallerBodies(t *testing.T) {
	useConfig(t, nil)
	setPolicy(t, `{"network_policy":"local_ai_only"}`)
	for _, body := range []any{
		map[string]any{"backend": "cloud", "provider": "example"},
		map[string]any{"recipe": "loom", "backend": "hrx", "provider": "example"},
		localBackendInstall{Recipe: "loom", Backend: "cloud"},
		localBackendInstall{Recipe: "unknown", Backend: "anything"},
	} {
		if err := refuseRequestWithBody("POST", "/install", body); err == nil {
			t.Fatalf("unexpected install permission for %v", body)
		}
	}
	for _, body := range []localBackendInstall{{Recipe: "loom", Backend: "hrx"}, {Recipe: "flm", Backend: "npu"}} {
		if err := refuseRequestWithBody("POST", "/install", body); err != nil {
			t.Fatalf("local install refused: %v", err)
		}
	}
	useConfig(t, external("http://localhost:13305", false))
	if err := refuseRequestWithBody("POST", "/install", localBackendInstall{Recipe: "loom", Backend: "hrx"}); err == nil {
		t.Fatal("local backend install allowed on the user's own server")
	}
}

func TestConfigureSendsNothingUnderLocalOnly(t *testing.T) {
	setPolicy(t, `{"network_policy":"local_ai_only"}`)
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			hits.Add(1)
		}
		w.Write([]byte(`{}`))
	}))
	defer srv.Close()

	t.Setenv("LEMONADE_API_KEY", "local-key")
	c := New(srv.URL + "/v1")
	p := Provider{Name: "fireworks", BaseURL: FireworksURL, Header: "Authorization", Prefix: "Bearer "}
	err := c.Configure(context.Background(), p, "fw_secret_key")
	if err == nil || !strings.Contains(err.Error(), "Local only is on") {
		t.Fatalf("Configure: %v", err)
	}
	if strings.Contains(err.Error(), "fw_secret_key") {
		t.Error("the key was echoed in the error")
	}
	if n := hits.Load(); n != 0 {
		t.Errorf("%d POSTs reached Lemonade under Local only", n)
	}
}

func TestPolicyPathExpandsTheHomeDirectory(t *testing.T) {
	home := func() (string, error) { return "/home/u", nil }
	env := map[string]string{"GAIA_POLICY_FILE": "~/custom/policy.json"}
	got := PolicyPathFrom(func(k string) string { return env[k] }, home)
	if want := filepath.Join("/home/u", "custom", "policy.json"); got != want {
		t.Errorf("got %q, want %q", got, want)
	}
	env = map[string]string{"GAIA_HOME": "~/gaia-home"}
	got = PolicyPathFrom(func(k string) string { return env[k] }, home)
	if want := filepath.Join("/home/u", "gaia-home", "policy.json"); got != want {
		t.Errorf("got %q, want %q", got, want)
	}
	env = map[string]string{"GAIA_HOME": "~/$UNSET_DIR"}
	got = PolicyPathFrom(func(k string) string { return env[k] }, home)
	if want := filepath.Join("/home/u", "$UNSET_DIR", "policy.json"); got != want {
		t.Errorf("undefined var: got %q, want %q", got, want)
	}
	env = map[string]string{"GAIA_CONFIG_DIR": "~/$SUB", "SUB": "cfg"}
	got = PolicyPathFrom(func(k string) string { return env[k] }, home)
	if want := filepath.Join("/home/u", "cfg", "policy.json"); got != want {
		t.Errorf("GAIA_CONFIG_DIR var: got %q, want %q", got, want)
	}
	env = map[string]string{"GAIA_HOME": "$TILDE_VAL", "TILDE_VAL": "~/sub"}
	got = PolicyPathFrom(func(k string) string { return env[k] }, home)
	if want := filepath.Join("~", "sub", "policy.json"); got != want {
		t.Errorf("tilde in var: got %q, want %q", got, want)
	}
}

func TestPolicyFileTildeIsCleanedAndUnresolvedHomeKeptVerbatim(t *testing.T) {
	home := func() (string, error) { return "/home/u", nil }
	env := map[string]string{"GAIA_POLICY_FILE": "~"}
	if got, want := PolicyPathFrom(func(k string) string { return env[k] }, home), filepath.Clean("/home/u"); got != want {
		t.Errorf("bare ~: got %q, want %q", got, want)
	}
	env = map[string]string{"GAIA_POLICY_FILE": "~//nested/./policy.json"}
	if got, want := PolicyPathFrom(func(k string) string { return env[k] }, home), filepath.Join("/home/u", "nested", "policy.json"); got != want {
		t.Errorf("unclean tilde path: got %q, want %q", got, want)
	}
	noHome := func() (string, error) { return "", errors.New("no home") }
	env = map[string]string{"GAIA_POLICY_FILE": "~/custom/policy.json"}
	if got := PolicyPathFrom(func(k string) string { return env[k] }, noHome); got != "~/custom/policy.json" {
		t.Errorf("unresolved home must leave the value as written, got %q", got)
	}
	env = map[string]string{"GAIA_POLICY_FILE": "./rel/../policy.json"}
	if got := PolicyPathFrom(func(k string) string { return env[k] }, home); got != "./rel/../policy.json" {
		t.Errorf("a path without ~ must pass through untouched, got %q", got)
	}
}

func TestPolicyPathFromLookupDistinguishesEmptyFromUnset(t *testing.T) {
	home := func() (string, error) { return "/home/u", nil }
	env := map[string]string{
		"GAIA_HOME": "~/$EMPTY/g",
		"EMPTY":     "",
	}
	lookup := func(k string) (string, bool) {
		v, ok := env[k]
		return v, ok
	}
	if got, want := PolicyPathFromLookup(lookup, home), filepath.Join("/home/u", "g", "policy.json"); filepath.Clean(got) != want {
		t.Errorf("empty-defined var: got %q, want %q", got, want)
	}

	env["GAIA_HOME"] = "~/$UNSET_VAR/g"
	if got, want := PolicyPathFromLookup(lookup, home), filepath.Join("/home/u", "$UNSET_VAR", "g", "policy.json"); filepath.Clean(got) != want {
		t.Errorf("unset var: got %q, want %q", got, want)
	}

	userHome, err := os.UserHomeDir()
	if err != nil {
		t.Fatalf("UserHomeDir: %v", err)
	}
	t.Setenv("GAIA_POLICY_FILE", "")
	t.Setenv("GAIA_CONFIG_DIR", "")
	t.Setenv("GAIA_EMPTY_POLICY_9099", "")
	t.Setenv("GAIA_HOME", "~/$GAIA_EMPTY_POLICY_9099/pol")
	if got, want := PolicyPath(), filepath.Join(userHome, "pol", "policy.json"); filepath.Clean(got) != want {
		t.Errorf("PolicyPath() with empty var: got %q, want %q", got, want)
	}
}
