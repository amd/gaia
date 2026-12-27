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
// is looked up from the chat model, where it runs and this PC's installed RAM
// (AutoHarnessMode), and the mode alone decides what runs. harness_modes.json is a copy of
// src/gaia/harness_modes.json, and tests/unit/test_harness_modes.py fails if
// the two drift; src/gaia/harness_modes.py is the reference for these rules.

const (
	// HarnessModeKey is the config.json key naming the mode; absent or null is automatic.
	HarnessModeKey = "harness_mode"
	// HarnessPartsKey is the config.json key holding part -> bool overrides.
	HarnessPartsKey = "harness_parts"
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

//go:embed harness_modes.json
var harnessModesJSON []byte

// autoRow is one line of the automatic lookup; an absent condition fits anything.
type autoRow struct {
	Models   []string `json:"models"`
	Device   string   `json:"device"`
	MaxRAMGB *float64 `json:"max_ram_gb"`
	Size     string   `json:"size"`
	// Plus is the parts of a larger size this row's PC has the memory for.
	Plus []string `json:"plus"`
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
	auto       []autoRow
	twins      []textTwin
	parts      []HarnessPart
	modeOrder  []string
	modes      map[string]map[string]bool
	models     map[string]modelRecord
}

// modelRecord is what was measured of one chat model.
type modelRecord struct {
	// Measured is the modes GAIA's feature tests ran at on it.
	Measured []string `json:"measured"`
	// Unreliable is mode -> part -> why ("failed_tests" or "not_tested").
	Unreliable map[string]map[string]string `json:"unreliable"`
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
		EmbedderMB int `json:"embedder_mb"`
		Auto       struct {
			Rows []autoRow `json:"rows"`
		} `json:"auto"`
		TextTwins struct {
			Models       map[string]string           `json:"models"`
			Registration map[string]TwinRegistration `json:"registration"`
		} `json:"text_twins"`
		Models struct {
			IDs map[string]modelRecord `json:"ids"`
		} `json:"models"`
		Parts []HarnessPart   `json:"parts"`
		Modes json.RawMessage `json:"modes"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return harnessModesTable{}, err
	}
	t := harnessModesTable{
		embedderMB: doc.EmbedderMB,
		auto:       doc.Auto.Rows,
		models:     doc.Models.IDs,
		parts:      doc.Parts,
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
	for model, rec := range t.models {
		for _, parts := range rec.Unreliable {
			for part := range parts {
				if !seen[part] {
					return t, fmt.Errorf("models.ids.%s names no part %q", model, part)
				}
			}
		}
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
	for i, row := range t.auto {
		if _, ok := t.modes[row.Size]; !ok {
			return t, fmt.Errorf("auto.rows[%d] names no mode %q", i, row.Size)
		}
		for _, part := range row.Plus {
			if !seen[part] {
				return t, fmt.Errorf("auto.rows[%d] names no part %q", i, part)
			}
		}
	}
	if n := len(t.auto); n == 0 || len(t.auto[n-1].Models) > 0 || t.auto[n-1].Device != "" || t.auto[n-1].MaxRAMGB != nil {
		return t, fmt.Errorf("auto.rows must end in a row that fits anything")
	}
	return t, nil
}

// HarnessModes lists the modes in the order they are offered: light, balanced, full.
func HarnessModes() []string { return append([]string(nil), harnessModes.modeOrder...) }

// HarnessParts lists every part in table order.
func HarnessParts() []HarnessPart { return append([]HarnessPart(nil), harnessModes.parts...) }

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

// autoSize is the table's row for host; RAM that can't be read is no limit.
func autoSize(host HarnessHost) autoRow {
	model := host.ChatModel
	if original, ok := VisionOriginal(model); ok {
		model = original
	}
	device := "gpu"
	if host.Cloud {
		device = "cloud"
	} else if strings.HasSuffix(strings.ToLower(strings.TrimSpace(model)), "-flm") {
		device = "npu"
	}
	fits := func(row autoRow) bool {
		if row.Device != "" && row.Device != device {
			return false
		}
		if row.MaxRAMGB != nil && (host.RAMGB == nil || *host.RAMGB > *row.MaxRAMGB) {
			return false
		}
		if len(row.Models) == 0 {
			return true
		}
		for _, m := range row.Models {
			if sameModel(model, m) {
				return true
			}
		}
		return false
	}
	for _, row := range harnessModes.auto {
		if fits(row) {
			return row
		}
	}
	return autoRow{Size: FullHarnessMode}
}

// AutoHarnessMode is the mode host runs when none is saved, and why;
// gaia.harness_modes.auto_mode.
func AutoHarnessMode(host HarnessHost) (mode, why string) {
	row := autoSize(host)
	switch {
	case host.RAMGB != nil && row.Size == autoSize(HarnessHost{RAMGB: host.RAMGB}).Size:
		return row.Size, AutoReasonRAM
	case row.Device == "cloud":
		return row.Size, AutoReasonCloud
	case len(row.Models) > 0:
		return row.Size, AutoReasonModel
	}
	return row.Size, AutoReasonUnknownRAM
}

// autoParts is every part's value in row: its mode, and what it adds.
func autoParts(row autoRow) map[string]bool {
	parts := map[string]bool{}
	for id, on := range harnessModes.modes[row.Size] {
		parts[id] = on
	}
	for _, id := range row.Plus {
		parts[id] = true
	}
	return parts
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

// DefaultChatModel is DEFAULT_MODEL_NAME in gaia.llm.lemonade_client, the
// model chat runs on when config.json names none.
const DefaultChatModel = "Gemma-4-E4B-it-GGUF"

// recordOf is what was measured of model; a text-only twin is judged as its original.
func recordOf(model string) modelRecord {
	if original, ok := VisionOriginal(model); ok {
		model = original
	}
	for id, rec := range harnessModes.models {
		if sameModel(model, id) {
			return rec
		}
	}
	return modelRecord{}
}

// HarnessSetup is the parts that run, and the overrides that moved them off the mode.
type HarnessSetup struct {
	Mode string
	// Parts is what runs: the mode, what automatic adds, then the user's switches.
	Parts map[string]bool
	// Overrides is the parts the user switched away from that.
	Overrides map[string]bool
	// ModelOff is the parts automatic left out because of the chat model, not this PC's RAM.
	ModelOff []string
	// Unreliable is the parts known not to work on Model, each with why. It
	// turns nothing off: the mode does.
	Unreliable map[string]string
	// Measured: GAIA's feature tests ran on Model in this mode.
	Measured bool
	// Model is the chat model Unreliable was judged for.
	Model string
	// Auto: nobody chose the mode; GAIA picked it for this PC and chat model.
	Auto bool
	// AutoReason is why: AutoReasonModel, AutoReasonRAM, AutoReasonCloud or AutoReasonUnknownRAM.
	AutoReason string
	// Host is what automatic judges, also kept for a chosen mode's recommendation.
	Host HarnessHost
}

// LaunchParts is what an agent is started with: Parts, plus those it leaves
// out by itself for as long as the model needs that. A choice the user made is
// passed whole.
func (s HarnessSetup) LaunchParts() map[string]bool {
	parts := make(map[string]bool, len(s.Parts))
	for id, on := range s.Parts {
		parts[id] = on
	}
	if !s.Decided() {
		for _, id := range s.ModelOff {
			parts[id] = true
		}
	}
	return parts
}

// Decided reports whether the user chose the mode or a part, so the agent is not to go by the model.
func (s HarnessSetup) Decided() bool { return !s.Auto || len(s.Overrides) > 0 }

// OffForModel reports whether automatic left part out because of the chat model.
func (s HarnessSetup) OffForModel(part string) bool {
	for _, id := range s.ModelOff {
		if id == part {
			return true
		}
	}
	return false
}

// ForModel is s with what is known of model in its mode; no part changes.
func (s HarnessSetup) ForModel(model string) HarnessSetup {
	rec := recordOf(model)
	s.Model = model
	known, ok := rec.Unreliable[s.Mode]
	if !ok {
		known = rec.Unreliable[FullHarnessMode]
	}
	s.Unreliable = known
	s.Measured = false
	for _, mode := range rec.Measured {
		s.Measured = s.Measured || mode == s.Mode
	}
	return s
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
// automatic, looked up from host. Overrides equal to the mode's value are dropped;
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
	var modelOff []string
	if auto {
		parts = autoParts(autoSize(host))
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
	if auto {
		// What it leaves out for this model on a PC of any size.
		anyPC := autoParts(autoSize(HarnessHost{ChatModel: host.ChatModel, Cloud: host.Cloud}))
		for _, p := range harnessModes.parts {
			if !anyPC[p.ID] && !parts[p.ID] {
				modelOff = append(modelOff, p.ID)
			}
		}
	}
	return HarnessSetup{Mode: mode, Parts: parts, Overrides: clean, ModelOff: modelOff,
		Auto: auto, AutoReason: reason, Host: host}, nil
}

// HarnessSetupFromConfig reads harness_mode and harness_parts out of a
// config.json document. A missing or null mode is automatic: it follows this
// PC's installed RAM and the document's chat model, which runs in the cloud
// when run_mode says so or isCloud says its id is a cloud one.
func HarnessSetupFromConfig(raw []byte, isCloud func(model string) bool) (HarnessSetup, error) {
	return HarnessSetupForLaunch(raw, isCloud, "", false)
}

// HarnessSetupForLaunch applies the explicit chat target before looking up
// Automatic. A local --model must not inherit a previous cloud session.
func HarnessSetupForLaunch(raw []byte, isCloud func(string) bool, model string, useClaude bool) (HarnessSetup, error) {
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
	if model != "" {
		last, runMode = model, ""
	}
	if last == "" {
		last = host.ChatModel
	}
	if last == "" {
		last = DefaultChatModel
	}
	host.ChatModel = last
	host.Cloud = useClaude || runMode == cloudRunMode || isCloud(last) || strings.HasPrefix(last, "claude-")
	ram, err := InstalledRAMGB()
	// A chosen mode needs no RAM figure: it only feeds the recommendation.
	if err != nil && mode == "" {
		return HarnessSetup{}, err
	}
	host.RAMGB = ram
	setup, err := ResolveHarness(mode, parts, host)
	if err != nil {
		return setup, err
	}
	return setup.ForModel(last), nil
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
	if setup.Decided() && known[GaiacppDecidedFlag] {
		flags = append(flags, GaiacppDecidedFlag)
	}
	chosen := setup.LaunchParts()
	if !known[GaiacppDecidedFlag] {
		// Older engines do not adjust their own tools when the model changes.
		chosen = setup.Parts
	}
	// Older engines combine pictures and audio in --no-media. Their
	// --no-audio-generation keeps speech on, so it cannot stand in for audio.
	combined := !chosen["pictures"] && !chosen["media"] && known["--no-media"] &&
		(!known["--no-pictures"] || !known["--no-audio-tools"])
	for _, p := range harnessModes.parts {
		if chosen[p.ID] || len(p.GaiacppFlagsWhenOff) == 0 {
			continue
		}
		switch {
		case combined && p.ID == "pictures":
			continue
		case combined && p.ID == "media":
			flags = append(flags, "--no-media")
		case known[p.GaiacppFlagsWhenOff[0]]:
			flags = append(flags, p.GaiacppFlagsWhenOff...)
		case p.ID == "pictures" && known["--no-image-generation"]:
			flags = append(flags, "--no-image-generation")
		default:
			leftOn = append(leftOn, p.ID)
		}
	}
	return flags, leftOn
}

// GaiacppDecidedFlag is gaiacpp's flag for "leave out only what the other flags name".
const GaiacppDecidedFlag = "--all-features"

// GaiacppFlags is the gaiacpp command line for setup, in part order; empty when
// automatic runs every part. On its own gaiacpp leaves out what automatic would
// for the model each turn runs on, so a choice the user made is passed as one.
func GaiacppFlags(setup HarnessSetup) []string {
	flags := []string{}
	if setup.Decided() {
		flags = append(flags, GaiacppDecidedFlag)
	}
	chosen := setup.LaunchParts()
	for _, p := range harnessModes.parts {
		if !chosen[p.ID] {
			flags = append(flags, p.GaiacppFlagsWhenOff...)
		}
	}
	return flags
}
