// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// ReadHarnessSetup is the features config.json asks for, and the file's path.
// A missing file or no saved mode is automatic; a malformed value is an error.
func ReadHarnessSetup() (catalog.HarnessSetup, string, error) {
	setup, _, path, err := readHarnessSetup(realHostProbe())
	return setup, path, err
}

func readHarnessSetup(p hostProbe) (catalog.HarnessSetup, []byte, string, error) {
	return readHarnessForLaunch(p, "", false)
}

func readHarnessForLaunch(p hostProbe, model string, useClaude bool) (catalog.HarnessSetup, []byte, string, error) {
	path := configPath(p)
	var raw []byte
	if path != "" {
		read := p.readConfig
		if read == nil {
			read = p.readFile
		}
		var err error
		raw, err = read(path)
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return catalog.HarnessSetup{}, nil, path, fmt.Errorf("cannot read %s: %w", path, err)
		}
	}
	setup, err := lemonade.HarnessSetup(raw, model, useClaude)
	return setup, raw, path, harnessReadError(path, err)
}

// harnessReadError says where a setup that cannot be resolved is to be fixed.
func harnessReadError(path string, err error) error {
	switch {
	case err == nil:
		return nil
	case errors.Is(err, catalog.ErrHarnessRAMEnv):
		return fmt.Errorf("%w. Set it to this PC's memory in GB, or unset it", err)
	}
	// No chat command here: this is also shown where there is no input line.
	return fmt.Errorf("%s: %w. Fix the value, or start over with `gaia config set %s full`",
		path, err, catalog.HarnessModeKey)
}

// WriteHarnessMode saves mode and clears every override.
func WriteHarnessMode(mode string) (catalog.HarnessSetup, string, error) {
	if _, err := catalog.ModeHarnessParts(mode); err != nil {
		return catalog.HarnessSetup{}, "", fmt.Errorf("unknown mode %q", mode)
	}
	return replaceHarness(mode)
}

// ClearHarnessMode makes the mode automatic again and clears every override.
func ClearHarnessMode() (catalog.HarnessSetup, string, error) {
	return replaceHarness("")
}

// replaceHarness overwrites harness_mode (removed for "") and harness_parts
// without reading what they held, so it also repairs values that cannot be read.
// A choice made here answers the one-time notice.
func replaceHarness(mode string) (catalog.HarnessSetup, string, error) {
	var out catalog.HarnessSetup
	path, err := editConfigDoc(func(doc map[string]any) error {
		if mode == "" {
			delete(doc, catalog.HarnessModeKey)
		} else {
			doc[catalog.HarnessModeKey] = mode
		}
		doc[catalog.HarnessPartsKey] = map[string]any{}
		doc[catalog.FeaturesNoticeSeenKey] = true
		var err error
		out, err = harnessSetupOf(doc)
		return err
	})
	return out, path, err
}

// WriteHarnessPart turns part on or off, storing it only when it differs from
// the mode. An automatic mode stays automatic.
func WriteHarnessPart(part string, on bool) (catalog.HarnessSetup, string, error) {
	if _, ok := catalog.HarnessPartNamed(part); !ok {
		return catalog.HarnessSetup{}, "", fmt.Errorf("unknown part %q", part)
	}
	return editHarness(func(mode string, parts map[string]any) (string, map[string]any) {
		parts[part] = on
		return mode, parts
	})
}

// ResetHarnessParts clears every override, keeping the mode.
func ResetHarnessParts() (catalog.HarnessSetup, string, error) {
	return editHarness(func(mode string, _ map[string]any) (string, map[string]any) {
		return mode, map[string]any{}
	})
}

// editHarness rewrites harness_mode and harness_parts under the config lock,
// leaving every other key as it was. Any change here answers the one-time
// notice, so features_notice_seen is set too. edit gets and returns the saved mode, ""
// for automatic, which is saved as no key. Overrides equal to the mode are dropped.
func editHarness(edit func(mode string, parts map[string]any) (string, map[string]any)) (catalog.HarnessSetup, string, error) {
	var out catalog.HarnessSetup
	path, err := editConfigDoc(func(doc map[string]any) error {
		current, err := harnessSetupOf(doc)
		if err != nil {
			return fmt.Errorf("the saved features cannot be read: %w", err)
		}
		parts := map[string]any{}
		for k, v := range current.Overrides {
			parts[k] = v
		}
		mode, parts := edit(current.SavedMode(), parts)
		if mode == "" {
			delete(doc, catalog.HarnessModeKey)
		} else {
			doc[catalog.HarnessModeKey] = mode
		}
		doc[catalog.HarnessPartsKey] = parts
		if out, err = harnessSetupOf(doc); err != nil {
			return err
		}
		clean := map[string]any{}
		for k, v := range out.Overrides {
			clean[k] = v
		}
		doc[catalog.HarnessPartsKey] = clean
		doc[catalog.FeaturesNoticeSeenKey] = true
		return nil
	})
	return out, path, err
}

func harnessSetupOf(doc map[string]any) (catalog.HarnessSetup, error) {
	raw, err := json.Marshal(doc)
	if err != nil {
		return catalog.HarnessSetup{}, err
	}
	return lemonade.HarnessSetup(raw, "", false)
}

// ModelChange is a saved chat model that moved between a model and its text-only twin.
type ModelChange struct {
	Key, Was, Now string
}

// chatModelKeys are the config.json keys that name the chat model.
var chatModelKeys = []string{"default_model", "last_model"}

// chatModelChanges is what doc's saved chat models become under setup: the
// text-only twin while image reading is off, the original while it is on.
func chatModelChanges(doc map[string]any, setup catalog.HarnessSetup) []ModelChange {
	var changes []ModelChange
	for _, key := range chatModelKeys {
		was, _ := doc[key].(string)
		if strings.TrimSpace(was) == "" {
			continue
		}
		if now := catalog.ChatModelFor(setup, was); now != was {
			changes = append(changes, ModelChange{Key: key, Was: was, Now: now})
		}
	}
	return changes
}

// textTwinTimeout bounds setting up a text-only twin: one listing and, over
// weights already on disk, one registration.
const textTwinTimeout = 10 * time.Second

// ensureTextTwin registers a text-only twin the Lemonade at base ("" is the one
// GAIA talks to) has not seen yet, only over weights already downloaded, and
// does nothing for any other model. A var so tests can answer without a server.
var ensureTextTwin = func(ctx context.Context, base, model string) error {
	ctx, cancel := context.WithTimeout(ctx, textTwinTimeout)
	defer cancel()
	_, err := lemonade.New(base).EnsureTextTwin(ctx, model)
	return err
}

// StubTextTwinForTest replaces the text-only twin registration.
func StubTextTwinForTest(fn func(ctx context.Context, base, model string) error) (restore func()) {
	old := ensureTextTwin
	ensureTextTwin = fn
	return func() { ensureTextTwin = old }
}

// chatModelUnder is model as setup runs it. It moves to a text-only twin only
// once Lemonade has it registered; otherwise it stays, and the log says why.
func chatModelUnder(ctx context.Context, base string, setup catalog.HarnessSetup, model string) (string, error) {
	want := catalog.ChatModelFor(setup, model)
	if _, twin := catalog.VisionOriginal(want); want == model || !twin {
		return want, nil
	}
	if err := ensureTextTwin(ctx, base, want); err != nil {
		control.Logf("features: image reading is off, but chat stays on %s: %v", model, err)
		return model, err
	}
	return want, nil
}

// FeatureChatModel is the build of model the saved features run, on the
// Lemonade at base ("" is the one GAIA talks to): its text-only twin while
// image reading is off and the twin is registered, else model. Unreadable
// features leave it alone; the launch refuses those with the reason.
func FeatureChatModel(ctx context.Context, base, model string) string {
	if strings.TrimSpace(model) == "" {
		return model
	}
	// Pick the twin for the model about to run. The saved model may still
	// point to a previous cloud session with image reading on.
	setup, _, _, err := readHarnessForLaunch(realHostProbe(), model, false)
	if err != nil {
		return model
	}
	run, _ := chatModelUnder(ctx, base, setup, model)
	return run
}

// HeldModel is a saved chat model left on its vision build with image reading
// off, because its text-only twin could not be set up.
type HeldModel struct {
	Key, Model, Twin string
	Why              error
}

// ChatModelSync is what SyncChatModel did.
type ChatModelSync struct {
	Moved []ModelChange
	Held  []HeldModel
}

// SyncChatModel points the saved chat model at the build the saved features
// run, and returns what changed. A model moves to its text-only twin only once
// Lemonade has the twin registered; one that could not is Held, still on its
// vision build. Nothing is written when nothing changes, so a PC with no
// config.json keeps none.
func SyncChatModel(ctx context.Context) (ChatModelSync, error) {
	var out ChatModelSync
	setup, raw, _, err := readHarnessSetup(realHostProbe())
	if err != nil {
		return out, err
	}
	doc := map[string]any{}
	if len(strings.TrimSpace(string(raw))) > 0 {
		if err := json.Unmarshal(raw, &doc); err != nil {
			return out, err
		}
	}
	// Outside the config lock: this asks Lemonade.
	ready := map[string]bool{}
	movable := false
	for _, c := range chatModelChanges(doc, setup) {
		run, why := chatModelUnder(ctx, "", setup, c.Was)
		if why != nil {
			out.Held = append(out.Held, HeldModel{Key: c.Key, Model: c.Was, Twin: c.Now, Why: why})
			continue
		}
		ready[run] = true
		movable = true
	}
	if !movable {
		return out, nil
	}
	_, err = editConfigDoc(func(doc map[string]any) error {
		// Resolved again under the lock: another GAIA may have saved since.
		setup, err := harnessSetupOf(doc)
		if err != nil {
			return err
		}
		for _, c := range chatModelChanges(doc, setup) {
			if !ready[c.Now] {
				continue
			}
			doc[c.Key] = c.Now
			out.Moved = append(out.Moved, c)
		}
		return nil
	})
	return out, err
}

// FeaturesNoticeDue reports whether the user is still to be told that GAIA
// now runs less than the Full an earlier launch ran, with the setup it
// picked: the saved last mode is full, the mode is automatic, is not full,
// and features_notice_seen is not true. A first launch has no saved last
// mode, so it is never due. It reads only; RecordHarnessLaunch saves.
func FeaturesNoticeDue() (catalog.HarnessSetup, bool, error) {
	return FeaturesNoticeForLaunch("", false)
}

// FeaturesNoticeForLaunch describes the size the launcher chose,
// including an explicit --model or --use-claude for this session.
func FeaturesNoticeForLaunch(model string, useClaude bool) (catalog.HarnessSetup, bool, error) {
	setup, raw, _, err := readHarnessForLaunch(realHostProbe(), model, useClaude)
	if err != nil {
		return setup, false, err
	}
	lastMode, seen, err := harnessNoticeState(raw)
	if err != nil {
		return setup, false, err
	}
	due := lastMode == catalog.FullHarnessMode && setup.Auto &&
		setup.Mode != catalog.FullHarnessMode && !seen
	return setup, due, nil
}

// harnessNoticeState reads from raw config.json text the mode the last launch
// ran, "" when none is saved, and whether the user has been told.
func harnessNoticeState(raw []byte) (lastMode string, seen bool, err error) {
	var doc struct {
		Seen     json.RawMessage `json:"features_notice_seen"`
		LastMode json.RawMessage `json:"harness_last_mode"`
	}
	// The caller parsed raw already, so this cannot fail on its JSON.
	if len(strings.TrimSpace(string(raw))) > 0 {
		if err := json.Unmarshal(raw, &doc); err != nil {
			return "", false, err
		}
	}
	seen = string(doc.Seen) == "true"
	if len(doc.LastMode) == 0 || string(doc.LastMode) == "null" {
		return "", seen, nil
	}
	if err := json.Unmarshal(doc.LastMode, &lastMode); err != nil {
		return "", seen, err
	}
	return lastMode, seen, nil
}

// RecordHarnessLaunch saves the mode this launch runs, so that a later drop
// from Full is told. A first launch already below Full has nothing earlier to
// have dropped from, so it counts as told; one that runs Full keeps the notice
// for a later drop. Every other key is left as it was.
func RecordHarnessLaunch(setup catalog.HarnessSetup) (string, error) {
	_, raw, _, err := readHarnessSetup(realHostProbe())
	if err != nil {
		return "", err
	}
	lastMode, _, err := harnessNoticeState(raw)
	if err != nil {
		return "", err
	}
	save := map[string]any{catalog.HarnessLastModeKey: setup.Mode}
	if lastMode == "" && setup.Mode != catalog.FullHarnessMode {
		save[catalog.FeaturesNoticeSeenKey] = true
	}
	return writeConfigKeys(save)
}

// MarkFeaturesNoticeSeen saves that the notice was shown, leaving every other key as it was.
func MarkFeaturesNoticeSeen() (string, error) {
	return writeConfigKeys(map[string]any{catalog.FeaturesNoticeSeenKey: true})
}
