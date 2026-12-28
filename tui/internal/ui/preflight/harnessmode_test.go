// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/status"
)

func harnessConfig(t *testing.T, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "config.json")
	if body != "" {
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	return path
}

// No file is automatic on Gemma: Balanced on a 64 GB PC, Light on a 16 GB one.
func TestReadHarnessSetupWithNoFileIsAutomatic(t *testing.T) {
	harnessConfig(t, "")
	t.Setenv(catalog.HarnessRAMEnv, "64")
	s, _, err := ReadHarnessSetup()
	if err != nil || s.Mode != "balanced" || !s.Auto || s.Customized() {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
	t.Setenv(catalog.HarnessRAMEnv, "16")
	s, _, err = ReadHarnessSetup()
	if err != nil || s.Mode != "light" || !s.Auto || s.AutoReason != catalog.AutoReasonRAM {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
}

func TestFeaturesNoticeFollowsTheLaunchModel(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "16")
	harnessConfig(t, `{"harness_last_mode":"full","run_mode":"cloud","last_model":"fireworks.glm-5"}`)
	s, due, err := FeaturesNoticeForLaunch("Qwen3.5-2B-GGUF", false)
	if err != nil || !due || s.Host.Cloud || s.Mode != "light" {
		t.Fatalf("local launch: %+v, due=%v err=%v", s, due, err)
	}
	harnessConfig(t, `{"harness_last_mode":"full","default_model":"Qwen3.5-2B-GGUF"}`)
	if s, due, err = FeaturesNoticeForLaunch("", true); err != nil || due || !s.Host.Cloud || s.Mode != "full" {
		t.Fatalf("Claude launch: %+v, due=%v err=%v", s, due, err)
	}
}

func TestAutomaticRecognizesTheSavedProviderWhileEditingFeatures(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "16")
	for _, config := range []string{
		`{"last_model":"venice.some-model","last_provider":"venice"}`,
		`{"last_model":"venice.some-model","cloud_providers":[{"id":"venice"}]}`,
	} {
		harnessConfig(t, config)
		s, _, err := WriteHarnessPart("email", false)
		if err != nil || !s.Host.Cloud || s.Mode != "full" || s.On("email") || !s.Decided() {
			t.Fatalf("custom cloud: %+v, err=%v", s, err)
		}
	}
	harnessConfig(t, `{"last_model":"user.Qwen3.5-2B-Text-GGUF","last_provider":"user"}`)
	if s, _, err := ReadHarnessSetup(); err != nil || s.Host.Cloud || s.Mode != "light" {
		t.Fatalf("local model: %+v, err=%v", s, err)
	}
}

func TestReadHarnessSetupNamesABadRAMOverride(t *testing.T) {
	harnessConfig(t, "")
	t.Setenv(catalog.HarnessRAMEnv, "-4")
	_, _, err := ReadHarnessSetup()
	if err == nil || !strings.Contains(err.Error(), catalog.HarnessRAMEnv) || strings.Contains(err.Error(), "config.json") {
		t.Fatalf("err = %v, want one naming the variable and not the file", err)
	}
	if _, _, err := WriteHarnessPart("memory", true); err == nil {
		t.Error("an override was saved against a mode that could not be resolved")
	}
}

func TestReadHarnessSetupRefusesANonBoolPart(t *testing.T) {
	harnessConfig(t, `{"harness_parts":{"memory":"off"}}`)
	if _, _, err := ReadHarnessSetup(); err == nil {
		t.Fatal("a string part was read as a setting")
	}
}

// A mode clears overrides; every other key in the file survives.
func TestWriteHarnessModeClearsPartsAndKeepsOtherKeys(t *testing.T) {
	path := harnessConfig(t, `{"default_model":"Qwen3.5-2B-GGUF","harness_parts":{"web":false}}`)
	if _, _, err := WriteHarnessMode("light"); err != nil {
		t.Fatal(err)
	}
	doc := readDoc(t, path)
	if doc["harness_mode"] != "light" || !reflect.DeepEqual(doc["harness_parts"], map[string]any{}) {
		t.Errorf("doc = %v", doc)
	}
	if doc["default_model"] != "Qwen3.5-2B-GGUF" {
		t.Errorf("another key was lost: %v", doc)
	}
	if _, _, err := WriteHarnessMode("tiny"); err == nil {
		t.Error("an unknown mode was saved")
	}
}

// An override is stored only while it differs from the mode.
func TestWriteHarnessPartStoresOnlyADifference(t *testing.T) {
	path := harnessConfig(t, `{"harness_mode":"light"}`)
	s, _, err := WriteHarnessPart("memory", true)
	if err != nil || !s.On("memory") {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
	if got := readDoc(t, path)["harness_parts"]; !reflect.DeepEqual(got, map[string]any{"memory": true}) {
		t.Errorf("harness_parts = %v", got)
	}
	if _, _, err := WriteHarnessPart("memory", false); err != nil {
		t.Fatal(err)
	}
	if got := readDoc(t, path)["harness_parts"]; !reflect.DeepEqual(got, map[string]any{}) {
		t.Errorf("an override equal to the mode was kept: %v", got)
	}
	if _, _, err := WriteHarnessPart("teleport", false); err == nil {
		t.Error("an unknown part was saved")
	}
}

func TestResetHarnessPartsKeepsTheMode(t *testing.T) {
	path := harnessConfig(t, `{"harness_mode":"balanced","harness_parts":{"web":false,"media":true}}`)
	if _, _, err := ResetHarnessParts(); err != nil {
		t.Fatal(err)
	}
	doc := readDoc(t, path)
	if doc["harness_mode"] != "balanced" || !reflect.DeepEqual(doc["harness_parts"], map[string]any{}) {
		t.Errorf("doc = %v", doc)
	}
}

// On an automatic PC an override is relative to the mode GAIA picked, and the
// mode stays automatic: no harness_mode is written.
func TestWriteHarnessPartUnderAutomaticKeepsItAutomatic(t *testing.T) {
	path := harnessConfig(t, `{"default_model":"Gemma-4-E4B-it-GGUF"}`)
	t.Setenv(catalog.HarnessRAMEnv, "16")
	s, _, err := WriteHarnessPart("memory", true)
	if err != nil || !s.Auto || s.Mode != "light" || !s.On("memory") {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
	doc := readDoc(t, path)
	if _, saved := doc["harness_mode"]; saved {
		t.Errorf("harness_mode was written: %v", doc)
	}
	if !reflect.DeepEqual(doc["harness_parts"], map[string]any{"memory": true}) {
		t.Errorf("harness_parts = %v", doc["harness_parts"])
	}
	// Web is already on in Light, so turning it on stores nothing.
	if _, _, err := WriteHarnessPart("web", true); err != nil {
		t.Fatal(err)
	}
	if got := readDoc(t, path)["harness_parts"]; !reflect.DeepEqual(got, map[string]any{"memory": true}) {
		t.Errorf("harness_parts = %v", got)
	}
	if s, _, err = ResetHarnessParts(); err != nil || !s.Auto || s.Customized() {
		t.Fatalf("reset: setup=%+v err=%v", s, err)
	}
	if _, saved := readDoc(t, path)["harness_mode"]; saved {
		t.Error("a reset chose a mode")
	}
}

func TestClearHarnessModeMakesItAutomatic(t *testing.T) {
	path := harnessConfig(t, `{"harness_mode":"full","harness_parts":{"web":false},"last_model":"Gemma-4-E4B-it-GGUF"}`)
	t.Setenv(catalog.HarnessRAMEnv, "16")
	s, _, err := ClearHarnessMode()
	if err != nil || !s.Auto || s.Mode != "light" || s.Customized() {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
	doc := readDoc(t, path)
	if _, saved := doc["harness_mode"]; saved || !reflect.DeepEqual(doc["harness_parts"], map[string]any{}) {
		t.Errorf("doc = %v", doc)
	}
	if doc["last_model"] != "Gemma-4-E4B-it-GGUF" {
		t.Errorf("another key was lost: %v", doc)
	}
	if _, _, err := WriteHarnessMode(""); err == nil {
		t.Error("an empty mode was saved as a mode")
	}
}

// twinsRegister answers every twin registration with err and records the calls.
func twinsRegister(t *testing.T, err error) *[]string {
	t.Helper()
	var calls []string
	t.Cleanup(StubTextTwinForTest(func(_ context.Context, base, model string) error {
		calls = append(calls, base+"|"+model)
		return err
	}))
	return &calls
}

// tuiLog points the session log at a fresh directory and returns a reader of it.
func tuiLog(t *testing.T) func() string {
	t.Helper()
	t.Setenv(control.EnvHome, t.TempDir())
	control.CloseLog()
	t.Cleanup(control.CloseLog)
	return func() string {
		path, _ := control.LogPath()
		raw, _ := os.ReadFile(path)
		return string(raw)
	}
}

// Image reading off puts both saved chat models on the text-only twin; on puts them back.
func TestSyncChatModelFollowsImageReadingBothWays(t *testing.T) {
	path := harnessConfig(t, `{"harness_mode":"light","default_model":"Qwen3.5-2B-GGUF","last_model":"qwen3.5-4b-gguf","last_provider":"local"}`)
	calls := twinsRegister(t, nil)
	synced, err := SyncChatModel(context.Background())
	if err != nil || len(synced.Moved) != 2 || len(synced.Held) != 0 {
		t.Fatalf("synced=%+v err=%v", synced, err)
	}
	doc := readDoc(t, path)
	if doc["default_model"] != "user.Qwen3.5-2B-Text-GGUF" || doc["last_model"] != "user.Qwen3.5-4B-Text-GGUF" || doc["last_provider"] != "local" {
		t.Fatalf("doc = %v", doc)
	}
	if again, err := SyncChatModel(context.Background()); err != nil || len(again.Moved) != 0 {
		t.Fatalf("a second sync changed %+v (err=%v)", again, err)
	}
	if _, _, err := WriteHarnessPart("image_reading", true); err != nil {
		t.Fatal(err)
	}
	// Back to the original needs no registration: Lemonade may be down.
	*calls = nil
	t.Cleanup(StubTextTwinForTest(func(_ context.Context, _, model string) error {
		*calls = append(*calls, model)
		return errors.New("Lemonade is down")
	}))
	synced, err = SyncChatModel(context.Background())
	if err != nil || len(synced.Moved) != 2 || synced.Moved[0] != (ModelChange{"default_model", "user.Qwen3.5-2B-Text-GGUF", "Qwen3.5-2B-GGUF"}) {
		t.Fatalf("synced=%+v err=%v", synced, err)
	}
	if len(*calls) != 0 {
		t.Errorf("moving back to the original asked Lemonade to register %v", *calls)
	}
	doc = readDoc(t, path)
	if doc["default_model"] != "Qwen3.5-2B-GGUF" || doc["last_model"] != "Qwen3.5-4B-GGUF" {
		t.Fatalf("doc = %v", doc)
	}
}

// The twin is registered before config.json names it, never after.
func TestSyncChatModelRegistersTheTwinBeforeSavingIt(t *testing.T) {
	path := harnessConfig(t, `{"harness_mode":"light","default_model":"Qwen3.5-2B-GGUF"}`)
	var savedAtRegistration any
	t.Cleanup(StubTextTwinForTest(func(_ context.Context, base, model string) error {
		if base != "" || model != "user.Qwen3.5-2B-Text-GGUF" {
			t.Errorf("registered %q on %q", model, base)
		}
		savedAtRegistration = readDoc(t, path)["default_model"]
		return nil
	}))
	if _, err := SyncChatModel(context.Background()); err != nil {
		t.Fatal(err)
	}
	if savedAtRegistration != "Qwen3.5-2B-GGUF" {
		t.Errorf("config.json named %v before the twin was registered", savedAtRegistration)
	}
	if got := readDoc(t, path)["default_model"]; got != "user.Qwen3.5-2B-Text-GGUF" {
		t.Errorf("default_model = %v after a registration that worked", got)
	}
}

// A twin that cannot be set up (Lemonade down, or the weights not downloaded)
// leaves the vision model saved, reports it held, and logs why.
func TestSyncChatModelKeepsTheVisionModelWhenTheTwinCannotBeSetUp(t *testing.T) {
	for name, why := range map[string]error{
		"Lemonade down":       lemonade.ErrUnreachable,
		"weights not on disk": fmt.Errorf("Qwen3.5-2B-GGUF is not downloaded there, and %w", lemonade.ErrTwinNeedsDownload),
	} {
		body := `{"harness_mode":"light","default_model":"Qwen3.5-2B-GGUF","last_model":"Qwen3.5-2B-GGUF"}`
		path := harnessConfig(t, body)
		logged := tuiLog(t)
		twinsRegister(t, why)
		synced, err := SyncChatModel(context.Background())
		if err != nil || len(synced.Moved) != 0 || len(synced.Held) != 2 {
			t.Fatalf("%s: synced=%+v err=%v", name, synced, err)
		}
		if h := synced.Held[0]; h.Model != "Qwen3.5-2B-GGUF" || h.Twin != "user.Qwen3.5-2B-Text-GGUF" || !errors.Is(h.Why, why) {
			t.Errorf("%s: held = %+v", name, h)
		}
		if raw, _ := os.ReadFile(path); string(raw) != body {
			t.Errorf("%s: config.json was rewritten: %s", name, raw)
		}
		// Image reading is still reported off: the agent's tools stay withheld.
		if s, _, err := ReadHarnessSetup(); err != nil || s.On(catalog.ImageReadingPart) {
			t.Errorf("%s: setup=%+v err=%v", name, s, err)
		}
		if !strings.Contains(logged(), why.Error()) || !strings.Contains(logged(), "Qwen3.5-2B-GGUF") {
			t.Errorf("%s: the reason is not in the TUI log:\n%s", name, logged())
		}
	}
}

func TestAutomaticPicksTheTextTwinForTheLaunchModel(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "32")
	harnessConfig(t, `{"run_mode":"cloud","last_model":"fireworks.glm-5"}`)
	calls := twinsRegister(t, nil)
	if got := FeatureChatModel(context.Background(), "", "Qwen3.5-2B-GGUF"); got != "user.Qwen3.5-2B-Text-GGUF" {
		t.Errorf("local 2B launch inherited cloud image reading: %q", got)
	}
	// The 4B's Balanced preset still reads images on the same PC.
	harnessConfig(t, `{"last_model":"Qwen3.5-2B-GGUF"}`)
	if got := FeatureChatModel(context.Background(), "", "Qwen3.5-4B-GGUF"); got != "Qwen3.5-4B-GGUF" {
		t.Errorf("local 4B launch inherited the 2B's smaller preset: %q", got)
	}
	if !reflect.DeepEqual(*calls, []string{"|user.Qwen3.5-2B-Text-GGUF"}) {
		t.Errorf("unexpected twin registrations: %v", *calls)
	}
}

// A model chosen by hand follows the same rule, and a cloud model is never touched.
func TestFeatureChatModelFollowsTheSavedFeatures(t *testing.T) {
	harnessConfig(t, `{"harness_mode":"light"}`)
	calls := twinsRegister(t, nil)
	for model, want := range map[string]string{
		"Qwen3.5-2B-GGUF":           "user.Qwen3.5-2B-Text-GGUF",
		"user.Qwen3.5-4B-Text-GGUF": "user.Qwen3.5-4B-Text-GGUF",
		"Gemma-4-E4B-it-GGUF":       "Gemma-4-E4B-it-GGUF",
		"fireworks.glm":             "fireworks.glm",
		"claude-sonnet-4-5":         "claude-sonnet-4-5",
		"":                          "",
	} {
		if got := FeatureChatModel(context.Background(), "http://lemonade.example/api/v1", model); got != want {
			t.Errorf("FeatureChatModel(%q) = %q, want %q", model, got, want)
		}
	}
	// Only the one model that moves is registered, on the server the caller named.
	if want := []string{"http://lemonade.example/api/v1|user.Qwen3.5-2B-Text-GGUF"}; !reflect.DeepEqual(*calls, want) {
		t.Errorf("registrations = %v, want %v", *calls, want)
	}
	twinsRegister(t, lemonade.ErrUnreachable)
	if got := FeatureChatModel(context.Background(), "", "Qwen3.5-2B-GGUF"); got != "Qwen3.5-2B-GGUF" {
		t.Errorf("with Lemonade down the model became %q", got)
	}
	harnessConfig(t, `{"harness_mode":"full"}`)
	if got := FeatureChatModel(context.Background(), "", "user.Qwen3.5-2B-Text-GGUF"); got != "Qwen3.5-2B-GGUF" {
		t.Errorf("with image reading on the twin stayed %q", got)
	}
}

// A model with no twin is left alone, and the file is not rewritten.
func TestSyncChatModelLeavesAModelWithoutATwin(t *testing.T) {
	body := `{"harness_mode":"light","default_model":"Gemma-4-E4B-it-GGUF","last_model":"fireworks.glm"}`
	path := harnessConfig(t, body)
	calls := twinsRegister(t, nil)
	if synced, err := SyncChatModel(context.Background()); err != nil || len(synced.Moved) != 0 || len(synced.Held) != 0 || len(*calls) != 0 {
		t.Fatalf("synced=%+v err=%v calls=%v", synced, err, *calls)
	}
	if raw, _ := os.ReadFile(path); string(raw) != body {
		t.Errorf("config.json was rewritten: %s", raw)
	}
}

// At startup: an automatic Light PC starts on the twin, and a PC with no config keeps none.
func TestSyncChatModelAtStartup(t *testing.T) {
	path := harnessConfig(t, `{"default_model":"Qwen3.5-2B-GGUF"}`)
	t.Setenv(catalog.HarnessRAMEnv, "16")
	twinsRegister(t, nil)
	if _, err := SyncChatModel(context.Background()); err != nil {
		t.Fatal(err)
	}
	doc := readDoc(t, path)
	if doc["default_model"] != "user.Qwen3.5-2B-Text-GGUF" {
		t.Fatalf("doc = %v", doc)
	}
	if _, saved := doc["harness_mode"]; saved {
		t.Error("the sync chose a mode")
	}
	// The twin is a light model too, so the mode automatic picks does not move.
	if s, _, err := ReadHarnessSetup(); err != nil || s.Mode != "light" || !s.Auto {
		t.Fatalf("setup=%+v err=%v", s, err)
	}
	last, err := ReadLastModel()
	if err != nil || last.Set() {
		t.Fatalf("last=%+v err=%v", last, err)
	}

	missing := harnessConfig(t, "")
	if synced, err := SyncChatModel(context.Background()); err != nil || len(synced.Moved) != 0 {
		t.Fatalf("synced=%+v err=%v", synced, err)
	}
	if _, err := os.Stat(missing); !os.IsNotExist(err) {
		t.Error("a sync with nothing to change created config.json")
	}
	t.Setenv(catalog.HarnessRAMEnv, "none")
	if _, err := SyncChatModel(context.Background()); err == nil || !strings.Contains(err.Error(), catalog.HarnessRAMEnv) {
		t.Fatalf("err = %v, want one naming the variable", err)
	}
}

// The gate's model row asks for a twin Lemonade has not seen, then lets the
// listing answer: a twin that could not be set up is named only when the
// listing itself worked and lacks it.
func TestTheModelRowSetsUpATextTwinAndKeepsTheListingsOwnError(t *testing.T) {
	origList := downloadedLocalModels
	t.Cleanup(func() { downloadedLocalModels = origList })
	const twin = "user.Qwen3.5-2B-Text-GGUF"
	var order []string
	t.Cleanup(StubTextTwinForTest(func(_ context.Context, base, model string) error {
		order = append(order, "ensure "+base+" "+model)
		return nil
	}))
	downloadedLocalModels = func(context.Context) ([]lemonade.Model, error) {
		order = append(order, "list")
		return []lemonade.Model{{ID: "Qwen3.5-2B-Text-GGUF", Downloaded: true}}, nil
	}
	row := checkLocalModelDownloaded(context.Background(), "http://x", twin, Row{Key: KeyModel})
	if row.State != StateOK || !reflect.DeepEqual(order, []string{"ensure http://x " + twin, "list"}) {
		t.Fatalf("row=%+v order=%v", row, order)
	}

	refused := errors.New("could not register Qwen3.5 2B (text only) on Lemonade at http://127.0.0.1:13305/api/v1: refused")
	twinsRegister(t, refused)
	downloadedLocalModels = func(context.Context) ([]lemonade.Model, error) { return nil, nil }
	row = checkLocalModelDownloaded(context.Background(), "", twin, Row{Key: KeyModel})
	if row.State != StateFailed || row.Disposition != status.DispositionHalt ||
		!strings.Contains(row.Line, "Qwen3.5 2B (text only)") || !strings.Contains(row.Detail, "http://127.0.0.1:13305") {
		t.Fatalf("row=%+v", row)
	}

	// Lemonade down: the listing's own error is the row, not the twin's.
	downloadedLocalModels = func(context.Context) ([]lemonade.Model, error) { return nil, lemonade.ErrUnreachable }
	row = checkLocalModelDownloaded(context.Background(), "", twin, Row{Key: KeyModel})
	if row.State != StateUnknown || !strings.Contains(row.Line, "could not confirm") || row.Detail != lemonade.ErrUnreachable.Error() {
		t.Fatalf("row=%+v", row)
	}
}

// Setup's own check answers the model row; a twin that could not be registered
// first never stands in for what that check found.
func TestTheSetupCheckKeepsItsOwnErrorWhenTheTwinCannotBeRegistered(t *testing.T) {
	isolateHome(t)
	logged := tuiLog(t)
	twinsRegister(t, errors.New("could not look up the twin: Lemonade did not respond"))
	stubGaiaInit(t, func() (string, error) { return "", gaiainit.ErrNoCLI })
	l := localRunner{opts: LocalOptions{Model: "user.Qwen3.5-2B-Text-GGUF"}}
	row, _, _, _ := l.verifyModelsRow(context.Background())
	if row.Line != "could not be checked" || strings.Contains(row.Detail, "twin") || strings.Contains(row.Line, "set up") {
		t.Fatalf("the twin's error replaced the check's own: %+v", row)
	}
	if !strings.Contains(logged(), "could not look up the twin") {
		t.Errorf("the twin's error is not in the TUI log:\n%s", logged())
	}
}

// A daemon launch on a picked local twin registers it on the Lemonade the daemon reports.
func TestADaemonLaunchRegistersTheTwinOnTheDaemonsLemonade(t *testing.T) {
	origList := downloadedLocalModels
	t.Cleanup(func() { downloadedLocalModels = origList })
	downloadedLocalModels = func(context.Context) ([]lemonade.Model, error) {
		return []lemonade.Model{{ID: "Qwen3.5-2B-Text-GGUF", Downloaded: true}}, nil
	}
	calls := twinsRegister(t, nil)
	body := `{"ready":true,"lemonade":{"reachable":true,"base_url":"http://localhost:14411/api/v1",` +
		`"version":"10.10.0","min_version":"10.2.0","compatible":true},` +
		`"model":{"id":"fireworks.glm","present":true,"ctx_size":null},"hint":null}`
	cfg := testConfig()
	cfg.Model = "user.Qwen3.5-2B-Text-GGUF"
	rep := Check(context.Background(), newFake().with("GET /v1/gaia/init", 200, body), cfg)
	if row, _ := rep.Find(KeyModel); row.State != StateOK {
		t.Fatalf("model row = %+v\n%s", row, rep)
	}
	if want := []string{"http://localhost:14411/api/v1|user.Qwen3.5-2B-Text-GGUF"}; !reflect.DeepEqual(*calls, want) {
		t.Errorf("registrations = %v, want %v", *calls, want)
	}
}

// Features that cannot be read are repaired by choosing a mode, and the error says how from outside a chat.
func TestAModeOverwritesFeaturesThatCannotBeRead(t *testing.T) {
	for _, corrupt := range []string{
		`{"harness_mode":"turbo","harness_parts":{"web":"off"},"default_model":"Gemma-4-E4B-it-GGUF"}`,
		`{"harness_mode":7,"harness_parts":[1],"default_model":"Gemma-4-E4B-it-GGUF"}`,
		`{"harness_mode":"","default_model":"Gemma-4-E4B-it-GGUF"}`,
	} {
		path := harnessConfig(t, corrupt)
		_, _, err := ReadHarnessSetup()
		if err == nil || !strings.Contains(err.Error(), "gaia config set harness_mode full") || strings.Contains(err.Error(), "/features") {
			t.Fatalf("%s: err = %v, want one naming `gaia config set harness_mode full` and no chat command", corrupt, err)
		}
		if _, _, err := WriteHarnessPart("web", false); err == nil {
			t.Errorf("%s: a part was saved over features that cannot be read", corrupt)
		}
		s, _, err := WriteHarnessMode("full")
		if err != nil || s.Mode != "full" || s.Auto || s.Customized() {
			t.Fatalf("%s: WriteHarnessMode: setup=%+v err=%v", corrupt, s, err)
		}
		doc := readDoc(t, path)
		if doc["harness_mode"] != "full" || !reflect.DeepEqual(doc["harness_parts"], map[string]any{}) || doc["default_model"] != "Gemma-4-E4B-it-GGUF" {
			t.Errorf("%s: doc = %v", corrupt, doc)
		}

		harnessConfig(t, corrupt)
		if s, _, err := ClearHarnessMode(); err != nil || !s.Auto {
			t.Fatalf("%s: ClearHarnessMode: setup=%+v err=%v", corrupt, s, err)
		}
	}
}

// With the full model server off the model is loaded at 32K on purpose, so
// that window is the target: a 32 GB PC's daemon launch is not held for it.
func TestTheWindowTargetFollowsTheSavedFeatures(t *testing.T) {
	loaded := func(ctx int) string {
		return fmt.Sprintf(`{"ready":true,"lemonade":{"reachable":true,"base_url":"http://x","version":"10.10.0",`+
			`"min_version":"10.2.0","compatible":true},"model":{"id":"M","present":true,"ctx_size":%d},"hint":null}`, ctx)
	}
	check := func(ctx int) Row {
		t.Helper()
		rep := Check(context.Background(), newFake().with("GET /v1/gaia/init", 200, loaded(ctx)), testConfig())
		row, ok := rep.Find(KeyModel)
		if !ok {
			t.Fatalf("no model row:\n%s", rep)
		}
		return row
	}
	harnessConfig(t, `{}`)
	for _, ram := range []string{"16", "32"} {
		t.Setenv(catalog.HarnessRAMEnv, ram)
		if row := check(catalog.CompactContext); row.State != StateOK || row.Disposition == status.DispositionHalt {
			t.Errorf("%s GB: a model loaded at the compact window is held: %+v", ram, row)
		}
		// Short of even the compact window is still a shortfall, measured against it.
		if row := check(25037); row.State != StateUnknown || !strings.Contains(row.Line, "25037 of "+humanCtx(catalog.CompactContext)) {
			t.Errorf("%s GB: row = %+v", ram, row)
		}
	}
	t.Setenv(catalog.HarnessRAMEnv, "64")
	if row := check(catalog.CompactContext); row.State != StateUnknown || row.Disposition != status.DispositionHalt {
		t.Errorf("64 GB: a 32K load under the full model server passed: %+v", row)
	}
	harnessConfig(t, `{"harness_mode":"full","harness_parts":{"full_model_server":false}}`)
	if row := check(catalog.CompactContext); row.State != StateOK {
		t.Errorf("full_model_server off by hand: row = %+v", row)
	}
}
