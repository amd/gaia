// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/control"
)

func TestHarnessModesTableParses(t *testing.T) {
	if got, want := HarnessModes(), []string{"light", "balanced", "full"}; !reflect.DeepEqual(got, want) {
		t.Errorf("HarnessModes() = %v, want %v", got, want)
	}
	want := []string{"memory", "document_search", "image_reading", "web", "skills", "pictures", "media", "email", "helpers", "full_model_server"}
	if got := HarnessPartIDs(); !reflect.DeepEqual(got, want) {
		t.Errorf("HarnessPartIDs() = %v, want %v", got, want)
	}
	if EmbedderMB() <= 0 {
		t.Errorf("EmbedderMB() = %d, want a measured size", EmbedderMB())
	}
	reg, ok := TextTwinRegistration("Qwen3.5-2B-Text-GGUF")
	if !ok || reg.ID != "user.Qwen3.5-2B-Text-GGUF" || reg.Recipe != "llamacpp" ||
		reg.Checkpoint != "unsloth/Qwen3.5-2B-GGUF:Qwen3.5-2B-UD-Q4_K_XL.gguf" || reg.DisplayName != "Qwen3.5 2B (text only)" {
		t.Errorf("registration = %+v ok=%v", reg, ok)
	}
	if doc, ok := HarnessPartNamed("document_search"); !ok || !doc.AppliesToHarness("gaiacpp") || !doc.LoadsEmbedder("gaiacpp") {
		t.Errorf("document_search = %+v, want it on both agents", doc)
	}
}

const validAuto = `"auto":{"rows":[{"size":"full"}]},`

func TestParseHarnessModesRefusesBrokenAutoAndTwins(t *testing.T) {
	modes := `"parts":[{"id":"memory"}],"modes":{"light":{"memory":false},"balanced":{"memory":true},"full":{"memory":true}}}`
	for name, head := range map[string]string{
		"size":         `{"auto":{"rows":[{"size":"huge"}]},`,
		"plus":         `{"auto":{"rows":[{"size":"light","plus":["paint"]},{"size":"full"}]},`,
		"no catch-all": `{"auto":{"rows":[{"max_ram_gb":16,"size":"light"}]},`,
		"registration": `{` + validAuto + `"text_twins":{"models":{"A":"user.A-Text"}},`,
	} {
		if _, err := parseHarnessModes([]byte(head + modes)); err == nil {
			t.Errorf("%s: a broken table parsed", name)
		}
	}
	if _, err := parseHarnessModes([]byte(`{` + validAuto + modes)); err != nil {
		t.Errorf("the control table did not parse: %v", err)
	}
}

func TestParseHarnessModesRefusesAModeMissingAPart(t *testing.T) {
	bad := []byte(`{` + validAuto + `"embedder_mb":1,
		"parts":[{"id":"memory"},{"id":"web"}],
		"modes":{"full":{"memory":true}}}`)
	if _, err := parseHarnessModes(bad); err == nil || !strings.Contains(err.Error(), "web") {
		t.Fatalf("parseHarnessModes = %v, want an error naming the missing part", err)
	}
}

func TestResolveHarnessDropsOverridesEqualToTheMode(t *testing.T) {
	s, err := ResolveHarness("light", map[string]any{"memory": false, "web": false, "skills": true}, HarnessHost{})
	if err != nil {
		t.Fatal(err)
	}
	if want := map[string]bool{"web": false, "skills": true}; !reflect.DeepEqual(s.Overrides, want) {
		t.Errorf("Overrides = %v, want %v", s.Overrides, want)
	}
	if s.On("web") || !s.On("skills") || s.On("memory") {
		t.Errorf("Parts = %v", s.Parts)
	}
	if !s.Customized() {
		t.Error("Customized() = false with overrides")
	}
}

func TestResolveHarnessIgnoresAnUnknownPart(t *testing.T) {
	s, err := ResolveHarness("full", map[string]any{"teleport": false}, HarnessHost{})
	if err != nil {
		t.Fatal(err)
	}
	if s.Customized() || len(s.Parts) != len(HarnessPartIDs()) {
		t.Errorf("unknown part leaked in: %+v", s)
	}
}

func TestResolveHarnessRefusesANonBool(t *testing.T) {
	if _, err := ResolveHarness("full", map[string]any{"memory": "no"}, HarnessHost{}); err == nil {
		t.Fatal("a string override was accepted")
	}
}

func TestResolveHarnessRefusesAnUnknownMode(t *testing.T) {
	_, err := ResolveHarness("tiny", nil, HarnessHost{})
	if err == nil || !strings.Contains(err.Error(), "light, balanced, full") {
		t.Fatalf("err = %v, want one naming the modes", err)
	}
}

// No saved mode is automatic; no saved model is Gemma, which balanced suits. The
// agent leaves out the rest by itself, so nothing is passed.
func TestHarnessSetupFromConfigWithNoModeIsAutomatic(t *testing.T) {
	t.Setenv(HarnessRAMEnv, "64")
	for _, raw := range []string{"", `{}`, `{"harness_mode":null,"harness_parts":null}`} {
		s, err := HarnessSetupFromConfig([]byte(raw), noCloud)
		if err != nil {
			t.Fatalf("%q: %v", raw, err)
		}
		if s.Mode != "balanced" || !s.Auto || s.AutoReason != AutoReasonModel || s.SavedMode() != "" || len(GaiacppFlags(s)) != 0 {
			t.Errorf("%q: %+v", raw, s)
		}
	}
	chosen, err := HarnessSetupFromConfig([]byte(`{"harness_mode":"full"}`), noCloud)
	if err != nil || chosen.Auto || chosen.SavedMode() != "full" {
		t.Errorf("a chosen mode read as automatic: %+v err=%v", chosen, err)
	}
	if _, err := HarnessSetupFromConfig([]byte(`{"harness_parts":{"web":1}}`), noCloud); err == nil {
		t.Error("a number override was accepted")
	}
	// GaiaConfig.load refuses "" like any unknown mode; only a missing or null key is automatic.
	if _, err := HarnessSetupFromConfig([]byte(`{"harness_mode":""}`), noCloud); err == nil || !strings.Contains(err.Error(), HarnessModeKey) {
		t.Errorf(`harness_mode "" read as automatic (err=%v)`, err)
	}
}

// The same expectations tests/unit/test_harness_modes.py holds gaia.harness_modes to.
func TestGaiacppFlagsMatchThePythonTable(t *testing.T) {
	cases := []struct {
		mode      string
		overrides map[string]any
		want      []string
	}{
		{"light", nil, []string{"--all-features", "--no-memory", "--no-documents", "--no-vision", "--no-skills", "--no-pictures", "--no-audio-tools", "--no-email", "--max-helpers", "0", "--no-full-model-server"}},
		{"balanced", nil, []string{"--all-features", "--no-pictures", "--no-audio-tools", "--no-email", "--max-helpers", "0", "--no-full-model-server"}},
		{"full", nil, []string{"--all-features"}},
		{"full", map[string]any{"pictures": false}, []string{"--all-features", "--no-pictures"}},
		{"full", map[string]any{"media": false}, []string{"--all-features", "--no-audio-tools"}},
		{"full", map[string]any{"email": false}, []string{"--all-features", "--no-email"}},
		{"balanced", map[string]any{"media": true}, []string{"--all-features", "--no-pictures", "--no-email", "--max-helpers", "0", "--no-full-model-server"}},
		{"full", map[string]any{"web": false}, []string{"--all-features", "--no-web"}},
		{"full", map[string]any{"full_model_server": false}, []string{"--all-features", "--no-full-model-server"}},
	}
	for _, c := range cases {
		s, err := ResolveHarness(c.mode, c.overrides, HarnessHost{})
		if err != nil {
			t.Fatal(err)
		}
		if got := GaiacppFlags(s); !reflect.DeepEqual(got, c.want) {
			t.Errorf("GaiacppFlags(%s %v) = %v, want %v", c.mode, c.overrides, got, c.want)
		}
	}
}

func TestOnlyAModelAwareEngineChoosesItsOwnTools(t *testing.T) {
	ram := 8.0
	setup, err := ResolveHarness("", nil, HarnessHost{RAMGB: &ram, ChatModel: "Gemma-4-E4B-it-GGUF"})
	if err != nil {
		t.Fatal(err)
	}
	known := map[string]bool{"--no-pictures": true, "--no-audio-tools": true, "--no-media": true}
	legacy, _ := GaiacppFlagsItTakes(setup, known)
	known[GaiacppDecidedFlag] = true
	current, _ := GaiacppFlagsItTakes(setup, known)
	if !slices.Contains(legacy, "--no-pictures") || slices.Contains(current, "--no-pictures") {
		t.Errorf("expected only the older engine to need --no-pictures, got %v vs %v", legacy, current)
	}
}

func TestLegacyMediaFlagsOnlyApplyWhenEquivalent(t *testing.T) {
	known := map[string]bool{"--no-media": true, "--no-image-generation": true, "--no-audio-generation": true}
	for _, c := range []struct {
		off         map[string]any
		flags, left []string
	}{
		{map[string]any{"pictures": false, "media": false}, []string{"--no-media"}, nil},
		{map[string]any{"pictures": false}, []string{"--no-image-generation"}, nil},
		{map[string]any{"media": false}, []string{}, []string{"media"}},
	} {
		setup, err := ResolveHarness("full", c.off, HarnessHost{})
		if err != nil {
			t.Fatal(err)
		}
		flags, left := GaiacppFlagsItTakes(setup, known)
		if !reflect.DeepEqual(flags, c.flags) || !reflect.DeepEqual(left, c.left) {
			t.Errorf("off %v: flags %v, left on %v, want %v, %v", c.off, flags, left, c.flags, c.left)
		}
	}
}

// Light saves the compact model server, the vision projector and the embedder on both agents.
func TestSavedMBCountsTheEmbedderOnlyWhereItLoads(t *testing.T) {
	light, _ := ResolveHarness("light", nil, HarnessHost{})
	for _, harness := range []string{"gaiapy", "gaiacpp"} {
		if got, want := light.SavedMB(harness, ""), 1090+1060+EmbedderMB(); got != want {
			t.Errorf("light on %s saves %d, want %d", harness, got, want)
		}
	}
	// Memory still on keeps the embedder loaded on the Python agent only.
	memoryOn, _ := ResolveHarness("light", map[string]any{"memory": true}, HarnessHost{})
	if got := memoryOn.SavedMB("gaiapy", ""); got != 1090+1060 {
		t.Errorf("light with memory on saves %d on gaiapy, want %d", got, 1090+1060)
	}
	if got, want := memoryOn.SavedMB("gaiacpp", ""), 1090+1060+EmbedderMB(); got != want {
		t.Errorf("light with memory on saves %d on gaiacpp, want %d", got, want)
	}
}

// Image reading off saves the projector only on a model that has a text-only
// build; the cases tests/unit/test_harness_modes.py holds saved_mb to.
func TestSavedMBCountsImageReadingOnlyForAModelWithATextBuild(t *testing.T) {
	light, _ := ResolveHarness("light", nil, HarnessHost{})
	with := 1090 + 1060 + EmbedderMB()
	for model, want := range map[string]int{
		"":                          with,
		"Qwen3.5-2B-GGUF":           with,
		"user.Qwen3.5-4B-Text-GGUF": with,
		"Gemma-4-E4B-it-GGUF":       with - 1060,
		"fireworks.glm":             with - 1060,
	} {
		if got := light.SavedMB("gaiacpp", model); got != want {
			t.Errorf("light on %q saves %d, want %d", model, got, want)
		}
	}
}

// The compact model server caps the window at the figure Python loads with.
func TestContextTargetFollowsTheModelServerPart(t *testing.T) {
	light, _ := ResolveHarness("light", nil, HarnessHost{})
	full, _ := ResolveHarness("full", nil, HarnessHost{})
	for _, c := range []struct {
		setup         HarnessSetup
		profile, want int
	}{
		{full, 65536, 65536},
		{light, 65536, CompactContext},
		{light, 131072, CompactContext},
		// A profile already below the cap keeps its own window.
		{light, 16384, 16384},
	} {
		if got := ContextTarget(c.setup, c.profile); got != c.want {
			t.Errorf("ContextTarget(%s, %d) = %d, want %d", c.setup.Mode, c.profile, got, c.want)
		}
	}
}

// CompactContext is Python's COMPACT_CONTEXT, and the table's if it ever carries one.
func TestCompactContextMatchesPython(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "..", "..", "src", "gaia", "harness_modes.py"))
	if err != nil {
		t.Fatalf("cannot read the Python reference: %v", err)
	}
	m := regexp.MustCompile(`(?m)^COMPACT_CONTEXT = (\d+)\r?$`).FindSubmatch(src)
	if m == nil {
		t.Fatal("src/gaia/harness_modes.py no longer sets COMPACT_CONTEXT; update this reader")
	}
	if string(m[1]) != strconv.Itoa(CompactContext) {
		t.Errorf("CompactContext = %d, Python's COMPACT_CONTEXT = %s", CompactContext, m[1])
	}
	var doc map[string]json.RawMessage
	if err := json.Unmarshal(harnessModesJSON, &doc); err != nil {
		t.Fatal(err)
	}
	if raw, ok := doc["compact_context"]; ok && string(raw) != strconv.Itoa(CompactContext) {
		t.Errorf("harness_modes.json compact_context = %s, CompactContext = %d", raw, CompactContext)
	}
}

// noCloud and fireworksIsCloud stand in for lemonade's cloud-id rule, which this package cannot import.
func noCloud(string) bool { return false }

func fireworksIsCloud(model string) bool { return strings.HasPrefix(model, "fireworks.") }

// tests/fixtures/harness_auto_cases.json is what Python's lookup gives, written
// by util/sync_harness_modes.py: every model in the table, on each size of PC.
func TestAutomaticMatchesPythonForEveryModel(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "harness_auto_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Model      string   `json:"model"`
		Cloud      bool     `json:"cloud"`
		RAMGB      *float64 `json:"ram_gb"`
		Mode       string   `json:"mode"`
		Why        string   `json:"why"`
		Off        []string `json:"off"`
		ModelOff   []string `json:"model_off"`
		Unreliable []string `json:"unreliable"`
		Measured   bool     `json:"measured"`
		Flags      []string `json:"gaiacpp_flags"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) == 0 {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	for _, c := range cases {
		s, err := ResolveHarness("", nil, HarnessHost{RAMGB: c.RAMGB, ChatModel: c.Model, Cloud: c.Cloud})
		if err != nil {
			t.Fatal(err)
		}
		s = s.ForModel(c.Model)
		off, unreliable := []string{}, []string{}
		for _, id := range HarnessPartIDs() {
			if !s.On(id) {
				off = append(off, id)
			}
			if s.Unreliable[id] != "" {
				unreliable = append(unreliable, id)
			}
		}
		sort.Strings(unreliable)
		got := fmt.Sprint(s.Mode, s.AutoReason, off, s.ModelOff, unreliable, s.Measured, GaiacppFlags(s))
		want := fmt.Sprint(c.Mode, c.Why, c.Off, c.ModelOff, c.Unreliable, c.Measured, c.Flags)
		if got != want {
			t.Errorf("%s (cloud=%v, ram=%v):\n got %s\nwant %s", c.Model, c.Cloud, c.RAMGB, got, want)
		}
	}
}

// Cloud is the saved run mode, or the id of the model chat reopens on: last_model, else default_model.
func TestHarnessSetupFromConfigReadsWhereChatRuns(t *testing.T) {
	t.Setenv(HarnessRAMEnv, "16")
	for _, c := range []struct {
		raw       string
		cloud     bool
		mode, why string
	}{
		{`{"default_model":"Gemma-4-E4B-it-GGUF"}`, false, "light", "ram"},
		{`{"run_mode":"local","default_model":"Gemma-4-E4B-it-GGUF"}`, false, "light", "ram"},
		{`{"run_mode":"cloud","default_model":"Gemma-4-E4B-it-GGUF"}`, true, "full", "cloud"},
		{`{"last_model":"fireworks.glm-5","default_model":"Gemma-4-E4B-it-GGUF"}`, true, "full", "cloud"},
		{`{"default_model":"fireworks.glm-5"}`, true, "full", "cloud"},
		{`{"last_model":"claude-opus-5-6"}`, true, "full", "cloud"},
		{`{"last_model":"Gemma-4-E4B-it-GGUF","default_model":"fireworks.glm-5"}`, false, "light", "ram"},
		{`{"run_mode":7,"last_model":7}`, false, "light", "ram"},
	} {
		s, err := HarnessSetupFromConfig([]byte(c.raw), fireworksIsCloud)
		if err != nil || s.Host.Cloud != c.cloud || s.Mode != c.mode || s.AutoReason != c.why {
			t.Errorf("%s: cloud=%v %s/%s err=%v, want cloud=%v %s/%s", c.raw, s.Host.Cloud, s.Mode, s.AutoReason, err, c.cloud, c.mode, c.why)
		}
	}
	// Automatic judges the model chat runs on, not the saved default.
	t.Setenv(HarnessRAMEnv, "24")
	s, err := HarnessSetupFromConfig([]byte(`{"last_model":"Qwen3.5-2B-GGUF","default_model":"Gemma-4-E4B-it-GGUF"}`), fireworksIsCloud)
	if err != nil || s.Mode != "light" || s.AutoReason != AutoReasonModel {
		t.Errorf("a 2B last_model on 24 GB = %s/%s err=%v, want light/model", s.Mode, s.AutoReason, err)
	}
}

func TestInstalledRAMGBHonoursTheOverride(t *testing.T) {
	t.Setenv(HarnessRAMEnv, " 15.9 ")
	if got, err := InstalledRAMGB(); err != nil || got == nil || *got != 15.9 {
		t.Fatalf("got %v err=%v, want 15.9", got, err)
	}
	for _, bad := range []string{"lots", "0", "-8", "NaN", "inf", "+Inf", "-inf", "1e999"} {
		t.Setenv(HarnessRAMEnv, bad)
		_, err := InstalledRAMGB()
		if err == nil || !errors.Is(err, ErrHarnessRAMEnv) || !strings.Contains(err.Error(), HarnessRAMEnv) {
			t.Errorf("%s=%q: err = %v, want one naming the variable", HarnessRAMEnv, bad, err)
		}
		if _, err := HarnessSetupFromConfig(nil, noCloud); err == nil {
			t.Errorf("%s=%q: automatic resolved anyway", HarnessRAMEnv, bad)
		}
		// A chosen mode never reads the RAM.
		if _, err := HarnessSetupFromConfig([]byte(`{"harness_mode":"light"}`), noCloud); err != nil {
			t.Errorf("%s=%q broke a chosen mode: %v", HarnessRAMEnv, bad, err)
		}
	}
}

// Without the override the figure is the OS's; unreadable RAM is unknown, not an error.
func TestInstalledRAMGBReadsTheOS(t *testing.T) {
	t.Setenv(HarnessRAMEnv, "")
	got, err := InstalledRAMGB()
	if err != nil || got == nil || *got < 0.5 || *got > 16384 {
		t.Fatalf("this PC's RAM read as %v (err=%v)", got, err)
	}
	t.Logf("this PC reports %.1f GiB", *got)
	orig := osInstalledRAMBytes
	t.Cleanup(func() { osInstalledRAMBytes = orig })
	osInstalledRAMBytes = func() (uint64, error) { return 16 << 30, nil }
	if got, _ := InstalledRAMGB(); got == nil || *got != 16 {
		t.Errorf("16 GiB read as %v", got)
	}
	t.Setenv(control.EnvHome, t.TempDir())
	control.CloseLog()
	t.Cleanup(control.CloseLog)
	osInstalledRAMBytes = func() (uint64, error) { return 0, errors.New("sysinfo: permission denied") }
	got, err = InstalledRAMGB()
	if got != nil || err != nil {
		t.Fatalf("unreadable RAM = %v, %v; want unknown", got, err)
	}
	logPath, _ := control.LogPath()
	if logged, _ := os.ReadFile(logPath); !strings.Contains(string(logged), "sysinfo: permission denied") {
		t.Errorf("the OS error is not in the TUI log:\n%s", logged)
	}
	s, err := HarnessSetupFromConfig([]byte(`{"last_model":"unlisted"}`), noCloud)
	if err != nil || s.Mode != "full" || s.AutoReason != AutoReasonUnknownRAM {
		t.Errorf("setup with unknown RAM = %+v err=%v", s, err)
	}
}

// An automatic Light PC: 16 GB, or up to 32 GB when the chat model is the 2B.
func TestAutomaticLightResolvesFromRAMAndModel(t *testing.T) {
	t.Setenv(HarnessRAMEnv, "16")
	// The agent already leaves out pictures, email and helpers for this model.
	want := []string{"--no-memory", "--no-documents", "--no-vision", "--no-skills", "--no-audio-tools", "--no-full-model-server"}
	s, err := HarnessSetupFromConfig([]byte(`{"default_model":"Gemma-4-E4B-it-GGUF"}`), noCloud)
	if err != nil || s.Mode != "light" || !s.Auto || s.AutoReason != AutoReasonRAM || *s.Host.RAMGB != 16 {
		t.Fatalf("setup = %+v err=%v", s, err)
	}
	if got := GaiacppFlags(s); !reflect.DeepEqual(got, want) {
		t.Errorf("flags = %v, want %v", got, want)
	}
	t.Setenv(HarnessRAMEnv, "32")
	s, err = HarnessSetupFromConfig([]byte(`{"default_model":"Qwen3.5-2B-GGUF","harness_parts":{"memory":true,"web":true}}`), noCloud)
	if err != nil || s.Mode != "light" || s.AutoReason != AutoReasonModel || s.Host.ChatModel != "Qwen3.5-2B-GGUF" {
		t.Fatalf("setup = %+v err=%v", s, err)
	}
	t.Setenv(HarnessRAMEnv, "64")
	if big, err := HarnessSetupFromConfig([]byte(`{"default_model":"Qwen3.5-2B-GGUF"}`), noCloud); err != nil || big.Mode != "light" || !big.On(ImageReadingPart) || big.On("memory") || big.AutoReason != AutoReasonModel {
		t.Fatalf("the 2B on 64 GB = %+v err=%v, want light with image reading", big, err)
	}
	// Overrides are relative to the mode automatic picked.
	if !reflect.DeepEqual(s.Overrides, map[string]bool{"memory": true}) || !s.Auto {
		t.Errorf("overrides = %v auto=%v", s.Overrides, s.Auto)
	}
}

func TestTextTwinsMapBothWays(t *testing.T) {
	if twin, ok := TextTwin("qwen3.5-2b-gguf"); !ok || twin != "user.Qwen3.5-2B-Text-GGUF" {
		t.Errorf("TextTwin = %q %v", twin, ok)
	}
	if orig, ok := VisionOriginal("Qwen3.5-4B-Text-GGUF"); !ok || orig != "Qwen3.5-4B-GGUF" {
		t.Errorf("VisionOriginal = %q %v", orig, ok)
	}
	if _, ok := TextTwin("Gemma-4-E4B-it-GGUF"); ok {
		t.Error("Gemma has a twin")
	}
	if _, ok := TextTwin(""); ok {
		t.Error("no model has a twin")
	}
	light, _ := ResolveHarness("light", nil, HarnessHost{})
	full, _ := ResolveHarness("full", nil, HarnessHost{})
	for _, c := range []struct {
		setup       HarnessSetup
		model, want string
	}{
		{light, "Qwen3.5-2B-GGUF", "user.Qwen3.5-2B-Text-GGUF"},
		{light, "user.Qwen3.5-2B-Text-GGUF", "user.Qwen3.5-2B-Text-GGUF"},
		{light, "Gemma-4-E4B-it-GGUF", "Gemma-4-E4B-it-GGUF"},
		{full, "user.Qwen3.5-4B-Text-GGUF", "Qwen3.5-4B-GGUF"},
		{full, "Qwen3.5-4B-GGUF", "Qwen3.5-4B-GGUF"},
		{full, "", ""},
	} {
		if got := ChatModelFor(c.setup, c.model); got != c.want {
			t.Errorf("ChatModelFor(%s, %q) = %q, want %q", c.setup.Mode, c.model, got, c.want)
		}
	}
}

// The size alone decides: a part known not to work on the model is reported,
// and still runs when the user asks for it.
func TestAChosenSizeRunsWhateverTheModelAndSaysWhatIsUnreliable(t *testing.T) {
	t.Setenv(HarnessRAMEnv, "128")
	for _, model := range []string{"Gemma-4-E4B-it-GGUF", "gemma4-it-e4b-FLM", "user.Qwen3.5-4B-Text-GGUF", ""} {
		s, err := HarnessSetupFromConfig([]byte(fmt.Sprintf(`{"last_model":%q,"harness_mode":"full"}`, model)), noCloud)
		if err != nil {
			t.Fatal(err)
		}
		if !s.On("pictures") || s.Unreliable["pictures"] == "" || s.OffForModel("pictures") {
			t.Errorf("%q: pictures on=%v unreliable=%q", model, s.On("pictures"), s.Unreliable["pictures"])
		}
		if flags := GaiacppFlags(s); !reflect.DeepEqual(flags, []string{"--all-features"}) {
			t.Errorf("%q: flags = %v, want --all-features", model, flags)
		}
	}
}

func TestParseHarnessModesRefusesARecordOfAPartItLacks(t *testing.T) {
	raw := strings.Replace(string(harnessModesJSON), `"pictures": "failed_tests"`, `"paintings": "failed_tests"`, 1)
	if _, err := parseHarnessModes([]byte(raw)); err == nil || !strings.Contains(err.Error(), "paintings") {
		t.Errorf("parseHarnessModes = %v, want an error naming the part", err)
	}
}
