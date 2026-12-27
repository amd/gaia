// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

func featuresConfig(t *testing.T, body string) string {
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

func savedFeatures(t *testing.T, path string) (string, map[string]any) {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Mode  string         `json:"harness_mode"`
		Parts map[string]any `json:"harness_parts"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc.Mode, doc.Parts
}

// runFeatures submits query and returns the new transcript lines and whether the host was asked to relaunch.
func runFeatures(t *testing.T, m ChatModel, query string) (ChatModel, string, bool) {
	t.Helper()
	before := len(m.messages)
	updated, cmd := m.submit(query)
	m = updated.(ChatModel)
	var lines []string
	for _, msg := range m.messages[before:] {
		if msg.Role == RoleUser {
			t.Fatalf("%q was posted as a chat message", query)
		}
		lines = append(lines, msg.Content)
	}
	relaunch := false
	if cmd != nil {
		_, relaunch = cmd().(FeaturesChangedMsg)
	}
	return m, strings.Join(lines, "\n"), relaunch
}

func TestFeaturesListsTheModeAndEveryPart(t *testing.T) {
	featuresConfig(t, `{"harness_mode":"light","harness_parts":{"web":false}}`)
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features")
	if relaunch {
		t.Error("listing the features relaunched the agent")
	}
	for _, want := range []string{
		"Features: Light (customized). Recommended: Balanced because the chat model is Gemma 4 E4B\n",
		"Remember things across chats", "Search documents by meaning", "Look things up on the web",
		"Create pictures", "Music and speech", "Email (email)", "Helper agents", "Full-size model server (full_model_server)",
		"0.8 GB embedder", "Not used by the gaiapy agent", "changed from Light",
		"Image reading (image_reading)",
		"Add documents to your library and search them by meaning. Off: no document library, and the 0.8 GB search model is never loaded.",
		// What off does, with the window Python loads at; never a window on promises.
		"Off: a smaller model server that loads it with a 32K window at most, about 1.1 GB less memory.",
		"/features auto",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("the listing lacks %q:\n%s", want, out)
		}
	}
	if strings.Contains(out, "64K") {
		t.Errorf("the listing promises a 64K window:\n%s", out)
	}
}

// Image reading can always be switched. On a model with a text-only build off
// saves the projector; on any other it saves nothing, and the total agrees.
func TestFeaturesImageReadingSavingFollowsTheChatModel(t *testing.T) {
	for _, c := range []struct {
		model, want, total string
		lacks              string
	}{
		{"Qwen3.5-2B-GGUF",
			"Off: GAIA stops reading images, and chat uses the model's text-only build, about 1.0 GB less memory.",
			"Saves about 2.9 GB of memory", "saves no memory"},
		{"Gemma-4-E4B-it-GGUF",
			"Off: GAIA stops reading images. Gemma 4 E4B has no text-only build, so turning this off saves no memory.",
			"Saves about 1.8 GB of memory", "text-only build, about"},
	} {
		featuresConfig(t, fmt.Sprintf(`{"harness_mode":"light","default_model":%q}`, c.model))
		_, out, _ := runFeatures(t, hostedGaiaModel(t), "/features")
		for _, want := range []string{c.want, c.total} {
			if !strings.Contains(out, want) {
				t.Errorf("%s: the listing lacks %q:\n%s", c.model, want, out)
			}
		}
		if strings.Contains(out, c.lacks) || strings.Contains(out, "Not available") {
			t.Errorf("%s: the listing says %q or locks the part:\n%s", c.model, c.lacks, out)
		}
	}
}

// Features that cannot be read are repaired by choosing a mode from the chat.
func TestFeaturesModeRepairsFeaturesThatCannotBeRead(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"turbo","harness_parts":{"web":"off"}}`)
	_, out, _ := runFeatures(t, hostedGaiaModel(t), "/features")
	if !strings.Contains(out, "cannot be read") || !strings.Contains(out, "/features full") {
		t.Fatalf("out:\n%s", out)
	}
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features full")
	if mode, parts := savedFeatures(t, path); mode != "full" || len(parts) != 0 {
		t.Fatalf("saved mode=%q parts=%v out:\n%s", mode, parts, out)
	}
	if !relaunch || !strings.Contains(out, "Features set to Full.") || strings.Contains(out, "Could not save") {
		t.Fatalf("relaunch=%v out:\n%s", relaunch, out)
	}
}

func TestFeaturesModeSavesClearsPartsAndRelaunches(t *testing.T) {
	path := featuresConfig(t, `{"harness_parts":{"web":false}}`)
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features light")
	mode, parts := savedFeatures(t, path)
	if mode != "light" || len(parts) != 0 {
		t.Fatalf("saved mode=%q parts=%v", mode, parts)
	}
	// The host says how it takes effect: it knows whether the daemon runs the agent.
	if !relaunch || !strings.HasSuffix(out, "Features set to Light.") || strings.Contains(out, "Restarting") {
		t.Fatalf("relaunch=%v out:\n%s", relaunch, out)
	}
}

func TestFeaturesOnOffStoresOnlyADifference(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"light"}`)
	m, _, relaunch := runFeatures(t, hostedGaiaModel(t), "/features on memory")
	if _, parts := savedFeatures(t, path); parts["memory"] != true || !relaunch {
		t.Fatalf("parts=%v relaunch=%v", parts, relaunch)
	}
	runFeatures(t, m, "/features off memory")
	if _, parts := savedFeatures(t, path); len(parts) != 0 {
		t.Fatalf("an override equal to the mode was kept: %v", parts)
	}
}

func TestFeaturesResetClearsOverrides(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"balanced","harness_parts":{"web":false}}`)
	_, _, relaunch := runFeatures(t, hostedGaiaModel(t), "/features reset")
	if mode, parts := savedFeatures(t, path); mode != "balanced" || len(parts) != 0 || !relaunch {
		t.Fatalf("mode=%q parts=%v relaunch=%v", mode, parts, relaunch)
	}
}

// Saving what already runs leaves the agent alone.
func TestFeaturesNoChangeDoesNotRelaunch(t *testing.T) {
	featuresConfig(t, `{"harness_mode":"full"}`)
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features full")
	if relaunch || !strings.Contains(out, "keeps running") {
		t.Fatalf("relaunch=%v out:\n%s", relaunch, out)
	}
}

func TestFeaturesUnknownChoicesListTheValidOnes(t *testing.T) {
	path := featuresConfig(t, "")
	for query, want := range map[string]string{
		"/features tiny":         "light, balanced, full",
		"/features off teleport": "document_search",
		"/features on":           "/features on <part>",
	} {
		updated, cmd := hostedGaiaModel(t).submit(query)
		msgs := updated.(ChatModel).messages
		last := msgs[len(msgs)-1]
		if cmd != nil || last.Role != RoleError || !strings.Contains(last.Content, want) {
			t.Errorf("%q: role=%v cmd=%v content=%q, want an error naming %q", query, last.Role, cmd != nil, last.Content, want)
		}
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Error("a refused /features wrote config.json")
	}
}

// Without a host that can relaunch, the change waits for the next start.
func TestFeaturesUnhostedSavesForNextLaunch(t *testing.T) {
	featuresConfig(t, "")
	m := gaiaTestModel(t)
	m.setupChecking = false
	_, out, relaunch := runFeatures(t, m, "/features light")
	if relaunch || !strings.Contains(out, "next time you start GAIA") {
		t.Fatalf("relaunch=%v out:\n%s", relaunch, out)
	}
}

// Media creation is now native. Only document search uses the embedder.
func TestFeaturesOnTheNativeAgentIncludesMedia(t *testing.T) {
	featuresConfig(t, "")
	m := nativeChat(t).WithAgentPrograms()
	m.setupChecking = false
	_, out, _ := runFeatures(t, m, "/features")
	for _, want := range []string{"Create pictures (pictures)", "Music and speech (media)", "transcribes recordings", "Email (email)", "grant GAIA access to your mail connector"} {
		if !strings.Contains(out, want) {
			t.Errorf("native listing lacks %q:\n%s", want, out)
		}
	}
	if strings.Contains(out, "Not used by the Fast and light agent") {
		t.Errorf("a native feature is marked unavailable:\n%s", out)
	}
	// On gaiacpp only document search loads the search model, so memory offers no such saving.
	if strings.Contains(out, "embedder") || strings.Contains(out, "Memory uses that model too") {
		t.Errorf("memory is tied to the search model on gaiacpp:\n%s", out)
	}
	if !strings.Contains(out, "the 0.8 GB search model is never loaded") {
		t.Errorf("document search does not say what off saves on gaiacpp:\n%s", out)
	}
}

// With no saved mode, /features says the mode was chosen automatically, and why.
func TestFeaturesSaysWhyAutomaticPickedTheMode(t *testing.T) {
	for _, c := range []struct {
		ram, config, want string
	}{
		{"16", `{}`, "Features: Light, chosen automatically for this PC (16 GB of memory)"},
		{"15.9", `{"default_model":"Gemma-4-E4B-it-GGUF"}`, "Features: Light, chosen automatically for this PC (16 GB of memory)"},
		{"31.8", `{}`, "Features: Balanced, chosen automatically for this PC (32 GB of memory)"},
		{"64", `{}`, "Features: Balanced, chosen automatically because the chat model is Gemma 4 E4B\n"},
		{"64", `{"last_model":"Qwen4-35B-A3B-GGUF"}`, "Features: Full, chosen automatically for this PC (64 GB of memory)"},
		{"32", `{"default_model":"Qwen3.5-2B-GGUF"}`, "Features: Light, chosen automatically because the chat model is Qwen3.5 2B\n"},
		{"24", `{"default_model":"user.Qwen3.5-2B-Text-GGUF"}`, "Features: Light, chosen automatically because the chat model is Qwen3.5 2B (text only)"},
		{"64", `{"default_model":"Qwen3.5-2B-GGUF"}`, "Features: Light, chosen automatically because the chat model is Qwen3.5 2B\n"},
		{"16", `{"default_model":"Qwen3.5-2B-GGUF"}`, "Features: Light, chosen automatically for this PC (16 GB of memory)"},
		{"16", `{"run_mode":"cloud"}`, "Features: Full, chosen automatically because the chat model runs in the cloud\n"},
		{"8", `{"last_model":"fireworks.glm-5"}`, "Features: Full, chosen automatically because the chat model runs in the cloud\n"},
		{"24", `{"run_mode":"cloud"}`, "Features: Full, chosen automatically because the chat model runs in the cloud\n"},
		{"64", `{"run_mode":"cloud"}`, "Features: Full, chosen automatically for this PC (64 GB of memory)"},
		{"16", `{"harness_mode":"light","run_mode":"cloud"}`, "Features: Light. Recommended: Full because the chat model runs in the cloud\n"},
		{"16", `{"harness_mode":"balanced","run_mode":"cloud"}`, "Features: Balanced. Recommended: Full because the chat model runs in the cloud\n"},
		{"16", `{"harness_parts":{"memory":true}}`, "Features: Light (customized), chosen automatically for this PC (16 GB of memory)"},
		{"16", `{"harness_mode":"light"}`, "Features: Light\n"},
		{"64", `{"harness_mode":"light"}`, "Features: Light. Recommended: Balanced because the chat model is Gemma 4 E4B\n"},
		{"32", `{"harness_mode":"full","default_model":"Qwen3.5-2B-GGUF"}`, "Features: Full. Recommended: Light because the chat model is Qwen3.5 2B\n"},
		{"64", `{"harness_mode":"full","default_model":"Qwen4-35B-A3B-GGUF"}`, "Features: Full\n"},
	} {
		featuresConfig(t, c.config)
		t.Setenv("GAIA_HARNESS_RAM_GB", c.ram)
		_, out, _ := runFeatures(t, hostedGaiaModel(t), "/features")
		if !strings.Contains(out, c.want) {
			t.Errorf("%s GB %s: the listing lacks %q:\n%s", c.ram, c.config, c.want, strings.SplitN(out, "\n", 2)[0])
		}
	}
}

func TestFeaturesSaysWhenTheMemoryCouldNotBeRead(t *testing.T) {
	setup, err := catalog.ResolveHarness("", nil, catalog.HarnessHost{})
	if err != nil {
		t.Fatal(err)
	}
	if got, want := featuresHead(setup), "Full, chosen automatically (could not read this PC's memory)"; got != want {
		t.Errorf("head = %q, want %q", got, want)
	}
}

func TestFeaturesNamesABadRAMOverride(t *testing.T) {
	path := featuresConfig(t, "")
	t.Setenv("GAIA_HARNESS_RAM_GB", "lots")
	for _, query := range []string{"/features", "/features on memory"} {
		updated, cmd := hostedGaiaModel(t).submit(query)
		msgs := updated.(ChatModel).messages
		last := msgs[len(msgs)-1]
		if cmd != nil || last.Role != RoleError || !strings.Contains(last.Content, "GAIA_HARNESS_RAM_GB") {
			t.Errorf("%q: role=%v content=%q", query, last.Role, last.Content)
		}
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Error("a refused /features wrote config.json")
	}
}

func savedDoc(t *testing.T, path string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	return doc
}

// /features auto forgets the chosen mode and the overrides.
func TestFeaturesAutoClearsTheModeAndParts(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"full","harness_parts":{"web":false}}`)
	t.Setenv("GAIA_HARNESS_RAM_GB", "16")
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features auto")
	doc := savedDoc(t, path)
	if _, saved := doc["harness_mode"]; saved || len(doc["harness_parts"].(map[string]any)) != 0 {
		t.Fatalf("doc = %v", doc)
	}
	if !relaunch || !strings.Contains(out, "Features are automatic: Light, chosen automatically for this PC (16 GB of memory).") {
		t.Fatalf("relaunch=%v out:\n%s", relaunch, out)
	}
}

// An override on an automatic PC is stored against the mode GAIA picked, and it stays automatic.
func TestFeaturesOnOffUnderAutomaticKeepsItAutomatic(t *testing.T) {
	path := featuresConfig(t, `{}`)
	t.Setenv("GAIA_HARNESS_RAM_GB", "16")
	m, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features on memory")
	doc := savedDoc(t, path)
	if _, saved := doc["harness_mode"]; saved || doc["harness_parts"].(map[string]any)["memory"] != true || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
	if !strings.Contains(out, "Features: Light (customized), chosen automatically for this PC (16 GB of memory)") {
		t.Fatalf("out:\n%s", out)
	}
	_, _, relaunch = runFeatures(t, m, "/features off web")
	doc = savedDoc(t, path)
	parts := doc["harness_parts"].(map[string]any)
	if _, saved := doc["harness_mode"]; saved || parts["web"] != false || parts["memory"] != true || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
}

// twinsRegister answers every text-only twin registration with err.
func twinsRegister(t *testing.T, err error) {
	t.Helper()
	t.Cleanup(preflight.StubTextTwinForTest(func(context.Context, string, string) error { return err }))
}

// Turning image reading off moves the saved chat model to its text-only twin
// before the agent restarts, and back on returns it.
func TestFeaturesImageReadingSwitchesTheChatModel(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"full","default_model":"Qwen3.5-2B-GGUF","last_model":"Qwen3.5-2B-GGUF","last_provider":"local"}`)
	twinsRegister(t, nil)
	m, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features off image_reading")
	doc := savedDoc(t, path)
	if doc["default_model"] != "user.Qwen3.5-2B-Text-GGUF" || doc["last_model"] != "user.Qwen3.5-2B-Text-GGUF" || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
	if strings.Count(out, "The chat model is now Qwen3.5 2B (text only) (user.Qwen3.5-2B-Text-GGUF)") != 1 || strings.Contains(out, "Not available for") {
		t.Fatalf("out:\n%s", out)
	}
	_, out, relaunch = runFeatures(t, m, "/features on image-reading")
	doc = savedDoc(t, path)
	if doc["default_model"] != "Qwen3.5-2B-GGUF" || doc["last_model"] != "Qwen3.5-2B-GGUF" || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
	if !strings.Contains(out, "The chat model is now Qwen3.5 2B (Qwen3.5-2B-GGUF), which reads pictures.") {
		t.Fatalf("out:\n%s", out)
	}
}

// A chat model with no text-only build keeps its id; image reading still
// switches off, and the listing says that saves no memory.
func TestFeaturesImageReadingSaysWhenTheModelHasNoTwin(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"full","default_model":"Gemma-4-E4B-it-GGUF"}`)
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features off image_reading")
	doc := savedDoc(t, path)
	if doc["default_model"] != "Gemma-4-E4B-it-GGUF" || doc["harness_parts"].(map[string]any)["image_reading"] != false || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
	if !strings.Contains(out, "Gemma 4 E4B has no text-only build, so turning this off saves no memory.") ||
		strings.Contains(out, "Not available") || strings.Contains(out, "The chat model is now") || strings.Contains(out, "Saves about") {
		t.Fatalf("out:\n%s", out)
	}
}

// With Lemonade down the twin cannot be registered: the features are saved,
// the vision model stays, and the chat says so instead of naming a twin.
func TestFeaturesImageReadingKeepsTheVisionModelWhenTheTwinCannotBeSetUp(t *testing.T) {
	path := featuresConfig(t, `{"harness_mode":"full","default_model":"Qwen3.5-2B-GGUF"}`)
	twinsRegister(t, lemonade.ErrUnreachable)
	_, out, relaunch := runFeatures(t, hostedGaiaModel(t), "/features off image_reading")
	doc := savedDoc(t, path)
	if doc["default_model"] != "Qwen3.5-2B-GGUF" || doc["harness_parts"].(map[string]any)["image_reading"] != false || !relaunch {
		t.Fatalf("doc=%v relaunch=%v", doc, relaunch)
	}
	if !strings.Contains(out, "the chat model stays Qwen3.5 2B (Qwen3.5-2B-GGUF)") ||
		!strings.Contains(out, lemonade.ErrUnreachable.Error()) || strings.Contains(out, "The chat model is now") {
		t.Fatalf("out:\n%s", out)
	}
}

// A model picked or typed mid-session runs as the saved features run it: with
// image reading off, `/model` on a vision build switches to its text-only twin.
func TestAModelChosenMidSessionFollowsTheSavedFeatures(t *testing.T) {
	featuresConfig(t, `{"harness_mode":"light"}`)
	twinsRegister(t, nil)
	for typed, want := range map[string]string{
		"/model Qwen3.5-2B-GGUF":     "/model user.Qwen3.5-2B-Text-GGUF",
		"/model Gemma-4-E4B-it-GGUF": "/model Gemma-4-E4B-it-GGUF",
		"/model fireworks.glm":       "/model fireworks.glm",
	} {
		m := hostedGaiaModel(t)
		updated, _ := m.submit(typed)
		m = updated.(ChatModel)
		if got := modelCommandPrefix + " " + m.switchTarget; got != want {
			t.Errorf("%q switched with %q, want %q", typed, got, want)
		}
	}
	// With image reading on, the same pick is left as typed.
	featuresConfig(t, `{"harness_mode":"full"}`)
	updated, _ := hostedGaiaModel(t).submit("/model Qwen3.5-2B-GGUF")
	if got := updated.(ChatModel).switchTarget; got != "Qwen3.5-2B-GGUF" {
		t.Errorf("with image reading on the pick became %q", got)
	}
}

// Every part automatic leaves off says why, and a larger model has them all.
func TestFeaturesSaysWhyAutomaticLeftAPartOff(t *testing.T) {
	const model = "Not offered on Gemma 4 E4B. A larger chat model gets it."
	featuresConfig(t, `{"default_model":"Gemma-4-E4B-it-GGUF"}`)
	_, out, _ := runFeatures(t, nativeChat(t), "/features")
	for _, want := range []string{
		"GAIA has not measured Gemma 4 E4B at this size yet, so this is a default.",
		model + " This model did not pass GAIA's tests for it. /features on pictures turns it on anyway.",
		model + " This model has not been tested for it yet. /features on helpers turns it on anyway.",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("the listing lacks %q:\n%s", want, out)
		}
	}
	for _, c := range []struct{ ram, config string }{
		{"16", `{}`}, {"24", `{"last_model":"unlisted"}`}, {"64", `{}`}, {"64", `{"last_model":"Qwen3.5-2B-GGUF"}`},
	} {
		featuresConfig(t, c.config)
		t.Setenv("GAIA_HARNESS_RAM_GB", c.ram)
		setup, _, err := preflight.ReadHarnessSetup()
		if err != nil {
			t.Fatal(err)
		}
		for _, harness := range []string{catalog.NativeAgentBinary, catalog.PythonAgentChoice} {
			for _, p := range catalog.HarnessParts() {
				if !setup.On(p.ID) && p.AppliesToHarness(harness) && featureNote(p, setup, harness) == "" {
					t.Errorf("%s GB %s: %s is off on %s without a message", c.ram, c.config, p.ID, harness)
				}
			}
		}
	}
	featuresConfig(t, `{"last_model":"Qwen4-35B-A3B-GGUF"}`)
	if _, out, _ := runFeatures(t, nativeChat(t), "/features"); strings.Contains(out, "larger chat model") {
		t.Errorf("a larger model is limited:\n%s", out)
	}
}

// A part or a size chosen by hand is respected, and what the model isn't good at is named.
func TestFeaturesRespectsAChoiceAndSaysWhatIsNotReliable(t *testing.T) {
	path := featuresConfig(t, `{"default_model":"Gemma-4-E4B-it-GGUF"}`)
	_, out, _ := runFeatures(t, nativeChat(t), "/features on pictures")
	if saved, _ := os.ReadFile(path); !strings.Contains(string(saved), `"pictures"`) {
		t.Errorf("the choice was not saved: %s", saved)
	}
	if !strings.Contains(out, "Create pictures is now on. Not reliable on Gemma 4 E4B. This model did not pass GAIA's tests for it.") {
		t.Errorf("no warning:\n%s", out)
	}
	_, out, _ = runFeatures(t, nativeChat(t), "/features full")
	if !strings.Contains(out, "Features set to Full. Not reliable on Gemma 4 E4B: picture creation, email, helper agents.") {
		t.Errorf("no warning for the size:\n%s", out)
	}
}

// Switching the chat model re-evaluates automatic, says what changed and why
// in one line, and restarts an agent that was started with other features.
func TestAModelSwitchSaysWhatItChangedInTheFeatures(t *testing.T) {
	for _, c := range []struct {
		ram, from, to, want string
		restart             bool
	}{
		{"64", "Qwen4-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF",
			"Features: Balanced because the chat model is Gemma 4 E4B; now off: picture creation, email, helper agents. See /features.", false},
		{"64", "Gemma-4-E4B-it-GGUF", "Qwen4-35B-A3B-GGUF",
			"Features: Full for this PC (64 GB of memory); now on: picture creation, email, helper agents. See /features.", false},
		{"16", "Gemma-4-E4B-it-GGUF", "fireworks.glm-5",
			"Features: Full because the chat model runs in the cloud; now on: memory, document search, image reading, skills, picture creation, audio, email, helper agents, full-size model server. See /features.", true},
		{"64", "Gemma-4-E4B-it-GGUF", "Qwen3.5-4B-GGUF", "", false},
	} {
		path := featuresConfig(t, fmt.Sprintf(`{"last_model":%q}`, c.from))
		t.Setenv("GAIA_HARNESS_RAM_GB", c.ram)
		m := nativeChat(t).WithAgentPrograms()
		m.saveModel = func(_, model string) error {
			return os.WriteFile(path, []byte(fmt.Sprintf(`{"last_model":%q}`, model)), 0o600)
		}
		before := len(m.messages)
		m.rememberModel(savedChoice{provider: "local", model: c.to})
		got := ""
		if len(m.messages) > before {
			got = m.messages[len(m.messages)-1].Content
		}
		if got != c.want || len(m.messages) > before+1 || m.featuresRestart != c.restart {
			t.Errorf("%s -> %s on %s GB: restart=%v, said %q\nwant restart=%v %q", c.from, c.to, c.ram, m.featuresRestart, got, c.restart, c.want)
		}
	}
}
