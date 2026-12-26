// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"reflect"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
)

// The notice is due only when an earlier launch ran Full, GAIA now picks less,
// and nobody was told. A first launch is recorded and not told.
func TestFeaturesNoticeDue(t *testing.T) {
	for _, c := range []struct {
		ram, config string
		due         bool
		mode        string
	}{
		// A first launch: nothing earlier ran, so there is no drop to tell.
		{"16", ``, false, "light"},
		{"16", `{}`, false, "light"},
		{"24", `{"features_notice_seen":false}`, false, "balanced"},
		{"16", `{"features_notice_seen":null}`, false, "light"},
		{"16", `{"run_mode":"cloud"}`, false, "full"},
		{"16", `{"harness_parts":{"memory":true}}`, false, "light"},
		{"16", `{"harness_last_mode":null}`, false, "light"},
		{"64", `{}`, false, "balanced"},
		// An earlier launch ran Full and GAIA now picks less for this PC.
		{"16", `{"harness_last_mode":"full"}`, true, "light"},
		{"24", `{"harness_last_mode":"full"}`, true, "balanced"},
		{"16", `{"harness_last_mode":"full","features_notice_seen":false}`, true, "light"},
		{"16", `{"harness_last_mode":"full","run_mode":"cloud"}`, false, "full"},
		// Already told, no drop, or the user chose the mode.
		{"16", `{"harness_last_mode":"full","features_notice_seen":true}`, false, "light"},
		{"16", `{"harness_last_mode":"light"}`, false, "light"},
		{"16", `{"harness_last_mode":"balanced"}`, false, "light"},
		{"64", `{"harness_last_mode":"full","last_model":"Qwen4-35B-A3B-GGUF"}`, false, "full"},
		// A small model runs less than Full on any PC.
		{"64", `{"harness_last_mode":"full"}`, true, "balanced"},
		{"16", `{"harness_last_mode":"full","harness_mode":"light"}`, false, "light"},
		{"16", `{"harness_mode":"full"}`, false, "full"},
	} {
		harnessConfig(t, c.config)
		t.Setenv(catalog.HarnessRAMEnv, c.ram)
		setup, due, err := FeaturesNoticeDue()
		if err != nil || due != c.due || setup.Mode != c.mode {
			t.Errorf("%s GB %q: due=%v mode=%s err=%v, want due=%v mode=%s", c.ram, c.config, due, setup.Mode, err, c.due, c.mode)
		}
	}
	harnessConfig(t, `{"harness_parts":{"web":1}}`)
	if _, due, err := FeaturesNoticeDue(); err == nil || due {
		t.Errorf("features that cannot be read: due=%v err=%v, want an error", due, err)
	}
}

func TestMarkFeaturesNoticeSeenKeepsOtherKeys(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "16")
	path := harnessConfig(t, `{"default_model":"Gemma-4-E4B-it-GGUF","harness_parts":{"memory":true},"custom":{"a":[1,2]}}`)
	if got, err := MarkFeaturesNoticeSeen(); err != nil || got != path {
		t.Fatalf("path=%q err=%v", got, err)
	}
	want := map[string]any{
		"default_model":        "Gemma-4-E4B-it-GGUF",
		"harness_parts":        map[string]any{"memory": true},
		"custom":               map[string]any{"a": []any{1.0, 2.0}},
		"features_notice_seen": true,
	}
	if doc := readDoc(t, path); !reflect.DeepEqual(doc, want) {
		t.Errorf("doc = %v, want %v", doc, want)
	}
	if setup, due, err := FeaturesNoticeDue(); err != nil || due || !setup.Auto {
		t.Errorf("after marking: due=%v auto=%v err=%v", due, setup.Auto, err)
	}
	// With no file yet, marking creates one holding just the key.
	fresh := harnessConfig(t, "")
	if _, err := MarkFeaturesNoticeSeen(); err != nil {
		t.Fatal(err)
	}
	if doc := readDoc(t, fresh); !reflect.DeepEqual(doc, map[string]any{"features_notice_seen": true}) {
		t.Errorf("fresh doc = %v", doc)
	}
}

// Any /features change answers the notice, including going back to automatic.
func TestEveryFeaturesWriteAnswersTheNotice(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "16")
	for name, write := range map[string]func() (catalog.HarnessSetup, string, error){
		"mode":  func() (catalog.HarnessSetup, string, error) { return WriteHarnessMode("balanced") },
		"auto":  ClearHarnessMode,
		"part":  func() (catalog.HarnessSetup, string, error) { return WriteHarnessPart("memory", true) },
		"reset": ResetHarnessParts,
	} {
		// An earlier launch ran Full, so the drop to Light is told once.
		path := harnessConfig(t, `{"full_access":true,"harness_last_mode":"full"}`)
		if _, due, err := FeaturesNoticeDue(); err != nil || !due {
			t.Fatalf("%s: test setup: due=%v err=%v", name, due, err)
		}
		if _, _, err := write(); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		doc := readDoc(t, path)
		if doc["features_notice_seen"] != true || doc["full_access"] != true {
			t.Errorf("%s: doc = %v", name, doc)
		}
		if _, due, err := FeaturesNoticeDue(); err != nil || due {
			t.Errorf("%s: the notice is still due (err=%v)", name, err)
		}
	}
}
