// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"sort"
	"strconv"
	"strings"

	"github.com/amd/gaia/tui/internal/control"
)

// Which parts of the GAIA agent run: a mode (light, balanced, full) plus the
// parts the user switched away from it. No saved mode is automatic: the mode
// follows this PC's installed RAM, its chat model and whether that model runs
// in the cloud (AutoHarnessMode). harness_modes.json is a copy of
// src/gaia/harness_modes.json, and tests/unit/test_harness_modes.py fails if
// the two drift; src/gaia/harness_modes.py is the reference for these rules.

const (
	// HarnessModeKey is the config.json key naming the mode; absent or null is automatic.
	HarnessModeKey = "harness_mode"
	// HarnessPartsKey is the config.json key holding part -> bool overrides.
	HarnessPartsKey = "harness_parts"
	// HarnessSwitchesKey is the config.json key holding switch -> bool.
	HarnessSwitchesKey = "harness_switches"
	// HarnessRAMEnv gives the installed RAM in GB in place of what the OS reports.
	HarnessRAMEnv = "GAIA_HARNESS_RAM_GB"
	// ImageReadingPart is the part that decides between a chat model and its text-only twin.
	ImageReadingPart = "image_reading"
	// FullModelServerPart is the part that loads the chat model at its full window.
	FullModelServerPart = "full_model_server"
	// CompactContext is the largest window a chat model loads with while
	// FullModelServerPart is off; gaia.harness_modes.COMPACT_CONTEXT.
	CompactContext = 32768
	// FullHarnessMode is the mode with every part on.
	FullHarnessMode = "full"

	// Why automatic picked a mode.
	AutoReasonModel      = "model"
	AutoReasonRAM        = "ram"
	AutoReasonCloud      = "cloud"
	AutoReasonUnknownRAM = "unknown_ram"

	// FeaturesNoticeSeenKey is the config.json key set once the user has been
	// told GAIA picked a mode below full; the Agent UI shares it.
	FeaturesNoticeSeenKey = "features_notice_seen"
	// HarnessLastModeKey is the config.json key holding the mode the last
	// launch ran, automatic or chosen; absent until the first launch. The
	// Agent UI shares it, and a drop from a saved full is what the notice tells.
	HarnessLastModeKey = "harness_last_mode"
	// cloudRunMode is config.json's run_mode while chat runs in the cloud.
	cloudRunMode = "cloud"
)

// HarnessPart is one part of the agent that a mode switches on or off.
type HarnessPart struct {
	ID                  string   `json:"id"`
	SavesMB             int      `json:"saves_mb"`
	AppliesTo           []string `json:"applies_to"`
	LoadsEmbedderOn     []string `json:"loads_embedder_on"`
	GaiacppFlagsWhenOff []string `json:"gaiacpp_flags_when_off"`
}

// AppliesToHarness reports whether the part changes anything on harness (gaiapy or gaiacpp).
func (p HarnessPart) AppliesToHarness(harness string) bool {
	for _, h := range p.AppliesTo {
		if h == harness {
			return true
		}
	}
	return false
}

// LoadsEmbedder reports whether the part loads the embedding model on harness.
func (p HarnessPart) LoadsEmbedder(harness string) bool {
	for _, h := range p.LoadsEmbedderOn {
		if h == harness {
			return true
		}
	}
	return false
}

// HarnessSwitch is a feature that is off until the user turns it on; no mode sets it.
type HarnessSwitch struct {
	ID                 string   `json:"id"`
	AppliesTo          []string `json:"applies_to"`
	GaiacppFlagsWhenOn []string `json:"gaiacpp_flags_when_on"`
}

//go:embed harness_modes.json
var harnessModesJSON []byte

type harnessAuto struct {
	LightMaxRAMGB    float64  `json:"light_max_ram_gb"`
	BalancedMaxRAMGB float64  `json:"balanced_max_ram_gb"`
	LightModels      []string `json:"light_models"`
	// LightModelsMaxRAMGB is the most RAM on which a light model still means light.
	LightModelsMaxRAMGB float64 `json:"light_models_max_ram_gb"`
	// CloudMinMode is the lowest mode a PC runs while its chat model is in the cloud.
	CloudMinMode   string `json:"cloud_min_mode"`
	UnknownRAMMode string `json:"unknown_ram_mode"`
}

// TwinRegistration is how Lemonade is told about a text-only twin it has never
// seen: the original's weights file, with no vision projector.
type TwinRegistration struct {
	ID          string `json:"-"`
	Checkpoint  string `json:"checkpoint"`
	Recipe      string `json:"recipe"`
	DisplayName string `json:"display_name"`
}

// textTwin pairs a chat model with the same weights registered without the vision projector.
type textTwin struct {
	original, twin string
	registration   TwinRegistration
}

type harnessModesTable struct {
	embedderMB int
	auto       harnessAuto
	twins      []textTwin
	parts      []HarnessPart
	switches   []HarnessSwitch
	modeOrder  []string
	modes      map[string]map[string]bool
}

var harnessModes = func() harnessModesTable {
	t, err := parseHarnessModes(harnessModesJSON)
	if err != nil {
		panic(fmt.Sprintf("catalog: harness_modes.json is not valid: %v", err))
	}
	return t
}()

func parseHarnessModes(raw []byte) (harnessModesTable, error) {
	var doc struct {
		EmbedderMB int         `json:"embedder_mb"`
		Auto       harnessAuto `json:"auto"`
		TextTwins  struct {
			Models       map[string]string           `json:"models"`
			Registration map[string]TwinRegistration `json:"registration"`
		} `json:"text_twins"`
		Parts    []HarnessPart   `json:"parts"`
		Switches []HarnessSwitch `json:"switches"`
		Modes    json.RawMessage `json:"modes"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return harnessModesTable{}, err
	}
	t := harnessModesTable{
		embedderMB: doc.EmbedderMB,
		auto:       doc.Auto,
		parts:      doc.Parts,
		switches:   doc.Switches,
		modes:      map[string]map[string]bool{},
	}
	for original, twin := range doc.TextTwins.Models {
		if original == "" || twin == "" {
			return t, fmt.Errorf("text_twins.models has an empty model id")
		}
		reg, ok := doc.TextTwins.Registration[twin]
		if !ok || reg.Checkpoint == "" || reg.Recipe == "" || reg.DisplayName == "" {
			return t, fmt.Errorf("text_twins.registration lacks a checkpoint, recipe or display_name for %q", twin)
		}
		reg.ID = twin
		t.twins = append(t.twins, textTwin{original, twin, reg})
	}
	sort.Slice(t.twins, func(i, j int) bool { return t.twins[i].original < t.twins[j].original })
	if len(t.parts) == 0 {
		return t, fmt.Errorf("no parts")
	}
	seen := map[string]bool{}
	for _, p := range t.parts {
		if p.ID == "" || seen[p.ID] {
			return t, fmt.Errorf("part id %q is empty or repeated", p.ID)
		}
		seen[p.ID] = true
	}
	for _, s := range t.switches {
		if s.ID == "" || seen[s.ID] {
			return t, fmt.Errorf("switch id %q is empty, repeated or a part's", s.ID)
		}
		seen[s.ID] = true
	}
	if err := json.Unmarshal(doc.Modes, &t.modes); err != nil {
		return t, fmt.Errorf("modes: %w", err)
	}
	// The order modes are listed in is the order they are offered in, which a
	// Go map loses; read the keys off the token stream.
	dec := json.NewDecoder(bytes.NewReader(doc.Modes))
	if _, err := dec.Token(); err != nil {
		return t, fmt.Errorf("modes: %w", err)
	}
	for dec.More() {
		key, err := dec.Token()
		if err != nil {
			return t, fmt.Errorf("modes: %w", err)
		}
		t.modeOrder = append(t.modeOrder, key.(string))
		var skip json.RawMessage
		if err := dec.Decode(&skip); err != nil {
			return t, fmt.Errorf("modes: %w", err)
		}
	}
	for _, mode := range t.modeOrder {
		for _, p := range t.parts {
			if _, ok := t.modes[mode][p.ID]; !ok {
				return t, fmt.Errorf("mode %q does not set part %q", mode, p.ID)
			}
		}
	}
	for _, mode := range []string{"light", "balanced", "full", t.auto.UnknownRAMMode, t.auto.CloudMinMode} {
		if _, ok := t.modes[mode]; !ok {
			return t, fmt.Errorf("automatic needs the mode %q, which the table lacks", mode)
		}
	}
	if t.auto.LightMaxRAMGB <= 0 || t.auto.BalancedMaxRAMGB < t.auto.LightMaxRAMGB {
		return t, fmt.Errorf("auto.light_max_ram_gb and auto.balanced_max_ram_gb must be positive and in order")
	}
	if t.auto.LightModelsMaxRAMGB <= 0 {
		return t, fmt.Errorf("auto.light_models_max_ram_gb must be positive")
	}
	return t, nil
}

// modeRank orders modes as the table lists them, smallest first.
func (t harnessModesTable) modeRank(mode string) int {
	for i, m := range t.modeOrder {
		if m == mode {
			return i
		}
	}
	return -1
}

// HarnessModes lists the modes in the order they are offered: light, balanced, full.
func HarnessModes() []string { return append([]string(nil), harnessModes.modeOrder...) }

// HarnessParts lists every part in table order.
func HarnessParts() []HarnessPart { return append([]HarnessPart(nil), harnessModes.parts...) }

// HarnessSwitches lists every switch in table order.
func HarnessSwitches() []HarnessSwitch {
	return append([]HarnessSwitch(nil), harnessModes.switches...)
}

// HarnessPartIDs lists every part id in table order.
func HarnessPartIDs() []string {
	ids := make([]string, len(harnessModes.parts))
	for i, p := range harnessModes.parts {
		ids[i] = p.ID
	}
	return ids
}

// HarnessPartNamed is the part called id, and whether the table has it.
func HarnessPartNamed(id string) (HarnessPart, bool) {
	for _, p := range harnessModes.parts {
		if p.ID == id {
			return p, true
		}
	}
	return HarnessPart{}, false
}

// EmbedderMB is the memory the embedding model takes, measured.
func EmbedderMB() int { return harnessModes.embedderMB }

// sameModel compares model ids the way Lemonade lists them: no "user.", any case.
func sameModel(a, b string) bool {
	norm := func(s string) string {
		return strings.TrimPrefix(strings.ToLower(strings.TrimSpace(s)), "user.")
	}
	return norm(a) != "" && norm(a) == norm(b)
}

// HarnessHost is what automatic reads off this PC: RAMGB nil is RAM that could not be read.
type HarnessHost struct {
	RAMGB     *float64
	ChatModel string
	// Cloud: the chat model runs off this PC, so its RAM is not spent on it.
	Cloud bool
}

// AutoHarnessMode is the mode host runs when none is saved, and why;
// gaia.harness_modes.auto_mode.
func AutoHarnessMode(host HarnessHost) (mode, why string) {
	a := harnessModes.auto
	if host.RAMGB == nil {
		return a.UnknownRAMMode, AutoReasonUnknownRAM
	}
	ram := *host.RAMGB
	byRAM := "full"
	switch {
	case ram <= a.LightMaxRAMGB:
		byRAM = "light"
	case ram <= a.BalancedMaxRAMGB:
		byRAM = "balanced"
	}
	if host.Cloud {
		if harnessModes.modeRank(byRAM) < harnessModes.modeRank(a.CloudMinMode) {
			return a.CloudMinMode, AutoReasonCloud
		}
		return byRAM, AutoReasonRAM
	}
	if ram <= a.LightModelsMaxRAMGB && byRAM != "light" {
		for _, m := range a.LightModels {
			if sameModel(host.ChatModel, m) {
				return "light", AutoReasonModel
			}
		}
	}
	return byRAM, AutoReasonRAM
}

// ErrHarnessRAMEnv marks a GAIA_HARNESS_RAM_GB that is not a number above 0;
// its text is the variable's name, so the wrapped error names it.
var ErrHarnessRAMEnv = errors.New(HarnessRAMEnv)

// osInstalledRAMBytes is the physical RAM the OS reports; a var so tests can fake it.
var osInstalledRAMBytes = installedRAMBytes

// InstalledRAMGB is the installed RAM in GiB as the OS reports it, or nil when
// it cannot be read. GAIA_HARNESS_RAM_GB overrides it; a value that is not a
// finite number above 0 is an error.
func InstalledRAMGB() (*float64, error) {
	if raw := strings.TrimSpace(os.Getenv(HarnessRAMEnv)); raw != "" {
		v, err := strconv.ParseFloat(raw, 64)
		if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
			return nil, fmt.Errorf("%w must be a number of GB, got %q", ErrHarnessRAMEnv, raw)
		}
		if v <= 0 {
			return nil, fmt.Errorf("%w must be above 0, got %q", ErrHarnessRAMEnv, raw)
		}
		return &v, nil
	}
	total, err := osInstalledRAMBytes()
	if err == nil && total == 0 {
		err = errors.New("the OS reported 0 bytes")
	}
	if err != nil {
		control.Logf("features: cannot read this PC's installed RAM (%v); automatic features treat it as unknown", err)
		return nil, nil
	}
	gb := float64(total) / (1 << 30)
	return &gb, nil
}

// HarnessSetup is the parts that run, and the overrides that moved them off the mode.
type HarnessSetup struct {
	Mode      string
	Parts     map[string]bool
	Overrides map[string]bool
	// Auto: nobody chose the mode; GAIA picked it for this PC and chat model.
	Auto bool
	// AutoReason is why: AutoReasonModel, AutoReasonRAM, AutoReasonCloud or AutoReasonUnknownRAM.
	AutoReason string
	// Host is what automatic judges, also kept for a chosen mode's recommendation.
	Host HarnessHost
}

// SavedMode is the mode as config.json holds it: "" while it is automatic.
func (s HarnessSetup) SavedMode() string {
	if s.Auto {
		return ""
	}
	return s.Mode
}

// Customized reports whether any part differs from the mode as shipped.
func (s HarnessSetup) Customized() bool { return len(s.Overrides) > 0 }

// On reports whether part runs.
func (s HarnessSetup) On(part string) bool { return s.Parts[part] }

// NeedsEmbedder reports whether a part that is on loads the embedding model on harness.
func (s HarnessSetup) NeedsEmbedder(harness string) bool {
	for _, p := range harnessModes.parts {
		if s.On(p.ID) && p.LoadsEmbedder(harness) {
			return true
		}
	}
	return false
}

// HasTextBuild reports whether model has a text-only twin, or is one.
func HasTextBuild(model string) bool {
	_, has := TextTwin(model)
	_, is := VisionOriginal(model)
	return has || is
}

// SavedMB is the memory setup saves against every part on, on harness, as
// measured. Image reading saves nothing on a chatModel with no text-only build;
// "" is a chat model nobody named, which counts it.
func (s HarnessSetup) SavedMB(harness, chatModel string) int {
	saved := 0
	noTwin := chatModel != "" && !HasTextBuild(chatModel)
	full := HarnessSetup{Parts: map[string]bool{}}
	for _, p := range harnessModes.parts {
		full.Parts[p.ID] = true
		if !s.On(p.ID) && p.AppliesToHarness(harness) && !(p.ID == ImageReadingPart && noTwin) {
			saved += p.SavesMB
		}
	}
	if full.NeedsEmbedder(harness) && !s.NeedsEmbedder(harness) {
		saved += harnessModes.embedderMB
	}
	return saved
}

// ModeHarnessParts is every part's value in mode as shipped.
func ModeHarnessParts(mode string) (map[string]bool, error) {
	base, ok := harnessModes.modes[mode]
	if !ok {
		return nil, fmt.Errorf("%s must be one of %s, or unset for automatic, got %q",
			HarnessModeKey, strings.Join(harnessModes.modeOrder, ", "), mode)
	}
	out := make(map[string]bool, len(base))
	for _, p := range harnessModes.parts {
		out[p.ID] = base[p.ID]
	}
	return out, nil
}

// ResolveHarness is the parts mode runs once overrides are applied; mode "" is
// automatic, chosen from host. Overrides equal to the mode's value are dropped;
// a part this build does not know is ignored (a newer GAIA may have written
// it); a value that is not a bool is an error.
func ResolveHarness(mode string, overrides map[string]any, host HarnessHost) (HarnessSetup, error) {
	auto, reason := mode == "", ""
	if auto {
		mode, reason = AutoHarnessMode(host)
	}
	parts, err := ModeHarnessParts(mode)
	if err != nil {
		return HarnessSetup{}, err
	}
	clean := map[string]bool{}
	for name, raw := range overrides {
		base, known := parts[name]
		if !known {
			continue
		}
		v, ok := raw.(bool)
		if !ok {
			return HarnessSetup{}, fmt.Errorf("%s.%s must be true or false, got %v", HarnessPartsKey, name, raw)
		}
		if v != base {
			clean[name] = v
		}
	}
	for name, v := range clean {
		parts[name] = v
	}
	return HarnessSetup{Mode: mode, Parts: parts, Overrides: clean, Auto: auto, AutoReason: reason, Host: host}, nil
}

// HarnessSetupFromConfig reads harness_mode and harness_parts out of a
// config.json document. A missing or null mode is automatic: it follows this
// PC's installed RAM and the document's chat model, which runs in the cloud
// when run_mode says so or isCloud says its id is a cloud one.
func HarnessSetupFromConfig(raw []byte, isCloud func(model string) bool) (HarnessSetup, error) {
	var doc struct {
		Mode    json.RawMessage `json:"harness_mode"`
		Parts   json.RawMessage `json:"harness_parts"`
		Last    json.RawMessage `json:"last_model"`
		Default json.RawMessage `json:"default_model"`
		RunMode json.RawMessage `json:"run_mode"`
	}
	if len(bytes.TrimSpace(raw)) > 0 {
		if err := json.Unmarshal(raw, &doc); err != nil {
			return HarnessSetup{}, err
		}
	}
	var mode string
	if len(doc.Mode) > 0 && string(doc.Mode) != "null" {
		// "" is refused like any other unknown mode, as GaiaConfig.load does.
		if err := json.Unmarshal(doc.Mode, &mode); err != nil || mode == "" {
			return HarnessSetup{}, fmt.Errorf("%s must be one of %s, or unset for automatic, got %s",
				HarnessModeKey, strings.Join(harnessModes.modeOrder, ", "), string(doc.Mode))
		}
	}
	var parts map[string]any
	if len(doc.Parts) > 0 && string(doc.Parts) != "null" {
		if err := json.Unmarshal(doc.Parts, &parts); err != nil {
			return HarnessSetup{}, fmt.Errorf("%s must map part names to true or false, got %s",
				HarnessPartsKey, string(doc.Parts))
		}
	}
	var host HarnessHost
	// A model or run mode that is not a string is none.
	_ = json.Unmarshal(doc.Default, &host.ChatModel)
	// As gaia.harness_modes.current: cloud is judged on the model chat reopens on.
	var last, runMode string
	_ = json.Unmarshal(doc.Last, &last)
	_ = json.Unmarshal(doc.RunMode, &runMode)
	if last == "" {
		last = host.ChatModel
	}
	host.Cloud = runMode == cloudRunMode || (last != "" && isCloud(last))
	ram, err := InstalledRAMGB()
	// A chosen mode needs no RAM figure: it only feeds the recommendation.
	if err != nil && mode == "" {
		return HarnessSetup{}, err
	}
	host.RAMGB = ram
	return ResolveHarness(mode, parts, host)
}

// HarnessSwitchesFromConfig reads harness_switches out of a config.json
// document: every known switch, off unless the document turns it on. A switch
// this build does not know is ignored; a value that is not a bool is an error.
func HarnessSwitchesFromConfig(raw []byte) (map[string]bool, error) {
	var doc struct {
		Switches json.RawMessage `json:"harness_switches"`
	}
	if len(bytes.TrimSpace(raw)) > 0 {
		if err := json.Unmarshal(raw, &doc); err != nil {
			return nil, err
		}
	}
	var saved map[string]any
	if len(doc.Switches) > 0 && string(doc.Switches) != "null" {
		if err := json.Unmarshal(doc.Switches, &saved); err != nil {
			return nil, fmt.Errorf("%s must map switch names to true or false, got %s",
				HarnessSwitchesKey, string(doc.Switches))
		}
	}
	out := make(map[string]bool, len(harnessModes.switches))
	for _, s := range harnessModes.switches {
		out[s.ID] = false
		v, set := saved[s.ID]
		if !set {
			continue
		}
		on, ok := v.(bool)
		if !ok {
			return nil, fmt.Errorf("%s.%s must be true or false, got %v", HarnessSwitchesKey, s.ID, v)
		}
		out[s.ID] = on
	}
	return out, nil
}

// TextTwin is the text-only twin of model, and whether it has one.
func TextTwin(model string) (string, bool) {
	for _, t := range harnessModes.twins {
		if sameModel(model, t.original) {
			return t.twin, true
		}
	}
	return "", false
}

// VisionOriginal is the model that model is the text-only twin of, and whether it is one.
func VisionOriginal(model string) (string, bool) {
	for _, t := range harnessModes.twins {
		if sameModel(model, t.twin) {
			return t.original, true
		}
	}
	return "", false
}

// TextTwinRegistration is how to register model with Lemonade, when model is a text-only twin.
func TextTwinRegistration(model string) (TwinRegistration, bool) {
	for _, t := range harnessModes.twins {
		if sameModel(model, t.twin) {
			return t.registration, true
		}
	}
	return TwinRegistration{}, false
}

// ChatModelFor is model as setup runs it: its text-only twin while image reading is off.
func ChatModelFor(setup HarnessSetup, model string) string {
	if setup.On(ImageReadingPart) {
		if original, ok := VisionOriginal(model); ok {
			return original
		}
		return model
	}
	if twin, ok := TextTwin(model); ok {
		return twin
	}
	return model
}

// ContextTarget is the window the chat model is loaded with under setup, given
// the window this PC's profile pins: capped while the full model server is off.
func ContextTarget(setup HarnessSetup, profile int) int {
	if !setup.On(FullModelServerPart) && profile > CompactContext {
		return CompactContext
	}
	return profile
}

// GaiacppFlagsItTakes is GaiacppFlags for a gaiacpp whose --help lists known,
// and the parts whose flag it lacks. An older gaiacpp exits on a flag it
// doesn't know, so those parts stay on in that agent and the caller says so.
func GaiacppFlagsItTakes(setup HarnessSetup, known map[string]bool) (flags, leftOn []string) {
	flags = []string{}
	for _, p := range harnessModes.parts {
		if setup.On(p.ID) || len(p.GaiacppFlagsWhenOff) == 0 {
			continue
		}
		if known[p.GaiacppFlagsWhenOff[0]] {
			flags = append(flags, p.GaiacppFlagsWhenOff...)
		} else {
			leftOn = append(leftOn, p.ID)
		}
	}
	return flags, leftOn
}

// GaiacppFlags is the gaiacpp command line for setup, in part order; empty when every part is on.
func GaiacppFlags(setup HarnessSetup) []string {
	flags := []string{}
	for _, p := range harnessModes.parts {
		if !setup.On(p.ID) {
			flags = append(flags, p.GaiacppFlagsWhenOff...)
		}
	}
	return flags
}

// GaiacppSwitchFlags is the gaiacpp command line for the switches that are on,
// in table order. With known (the flags that gaiacpp's --help lists; nil skips
// the check), a switch whose flag it lacks is left off and returned in leftOff:
// an older gaiacpp exits on a flag it doesn't know.
func GaiacppSwitchFlags(switches, known map[string]bool) (flags, leftOff []string) {
	flags = []string{}
	for _, s := range harnessModes.switches {
		if !switches[s.ID] || len(s.GaiacppFlagsWhenOn) == 0 {
			continue
		}
		if known == nil || known[s.GaiacppFlagsWhenOn[0]] {
			flags = append(flags, s.GaiacppFlagsWhenOn...)
		} else {
			leftOff = append(leftOff, s.ID)
		}
	}
	return flags, leftOff
}
