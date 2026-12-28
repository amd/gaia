// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func noEnv(string) (string, bool) { return "", false }

func envOf(value string) func(string) (string, bool) {
	return func(k string) (string, bool) { return value, k == DeveloperModeEnv }
}

func TestDeveloperModeIsOffFromACleanHome(t *testing.T) {
	got := readDeveloperMode(probeWith(filepath.Join(t.TempDir(), "config.json")), noEnv)
	if got.Enabled || got.Locked || got.Err != nil {
		t.Fatalf("a missing config must read as off and unlocked, got %+v", got)
	}
}

func TestDeveloperModeReadsOnlyAJSONBoolean(t *testing.T) {
	for name, tc := range map[string]struct {
		body string
		on   bool
	}{
		"on":         {`{"developer_mode":true}`, true},
		"off":        {`{"developer_mode":false,"full_access":true}`, false},
		"string":     {`{"developer_mode":"true"}`, false},
		"other-keys": {`{"profile":"chat"}`, false},
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "config.json")
			if err := os.WriteFile(path, []byte(tc.body), 0o600); err != nil {
				t.Fatal(err)
			}
			if got := readDeveloperMode(probeWith(path), noEnv); got.Enabled != tc.on {
				t.Errorf("Enabled = %v, want %v", got.Enabled, tc.on)
			}
		})
	}
}

func TestDeveloperModeReportsACorruptConfig(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{not json`), 0o600); err != nil {
		t.Fatal(err)
	}
	got := readDeveloperMode(probeWith(path), noEnv)
	if got.Enabled || got.Err == nil || !strings.Contains(got.Err.Error(), "not valid JSON") {
		t.Fatalf("a corrupt config must be reported, got %+v", got)
	}
}

func TestTheEnvironmentDecidesAndLocksDeveloperMode(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"developer_mode":true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := readDeveloperMode(probeWith(path), envOf("0")); got.Enabled || !got.Locked {
		t.Fatalf("GAIA_DEVELOPER_MODE=0 must turn it off and lock it, got %+v", got)
	}
	if got := readDeveloperMode(probeWith(filepath.Join(t.TempDir(), "none.json")), envOf("1")); !got.Enabled || !got.Locked {
		t.Fatalf("GAIA_DEVELOPER_MODE=1 must turn it on and lock it, got %+v", got)
	}
	if got := readDeveloperMode(probeWith(path), envOf("private-value")); got.Err == nil || strings.Contains(got.Err.Error(), "private-value") {
		t.Fatal("a mistyped GAIA_DEVELOPER_MODE must be reported")
	}
	saved := func(key string) (string, bool) {
		return "1", key == DeveloperModeEnv || key == "GAIA_DEVELOPER_MODE_FROM_SETTINGS"
	}
	if got := readDeveloperMode(probeWith(path), saved); got.Locked || !got.Enabled {
		t.Fatal("a launch from settings must not lock the switch")
	}
	if err := os.WriteFile(path, []byte(`{"developer_mode":false}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := readDeveloperMode(probeWith(path), saved); got.Enabled || got.Locked {
		t.Fatal("opt-out must be visible before the next action")
	}
}

func TestTheCoderChoiceIsEmptyFromACleanHome(t *testing.T) {
	got := readDeveloperCoder(probeWith(filepath.Join(t.TempDir(), "config.json")))
	if got.Coder != "" || got.Model != "" || got.Err != nil {
		t.Fatalf("a missing config must read as no choice, got %+v", got)
	}
}

func TestTheCoderChoiceIsReadBack(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	body := `{"developer_coder": "claude-code", "developer_coder_model": "fireworks.deepseek-v4p1-flash"}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	got := readDeveloperCoder(probeWith(path))
	if got.Coder != "claude-code" || got.Model != "fireworks.deepseek-v4p1-flash" || got.Err != nil {
		t.Fatalf("got %+v", got)
	}
}

func TestACorruptConfigIsReportedForTheCoderChoice(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte("{nope"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := readDeveloperCoder(probeWith(path)); got.Err == nil || !strings.Contains(got.Err.Error(), "not valid JSON") {
		t.Fatalf("a corrupt config must be reported, got %+v", got)
	}
}

func TestTheFeatureTierFollowsTheModelFromACleanHome(t *testing.T) {
	got := readFeatureTier(probeWith(filepath.Join(t.TempDir(), "config.json")), noEnv)
	if got.Tier != "" || got.Locked || got.Err != nil {
		t.Fatalf("a missing config must follow the model, got %+v", got)
	}
}

func TestTheSavedFeatureTierIsReadAndTheEnvironmentOutranksIt(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"feature_tier": "full"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := readFeatureTier(probeWith(path), noEnv); got.Tier != "full" || got.Locked {
		t.Fatalf("got %+v", got)
	}
	env := func(k string) (string, bool) { return "Compact", k == FeatureTierEnv }
	if got := readFeatureTier(probeWith(path), env); got.Tier != "compact" || !got.Locked {
		t.Fatalf("the environment must decide and lock it, got %+v", got)
	}
}
