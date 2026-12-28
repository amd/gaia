// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
)

// DeveloperModeEnv turns developer mode on ("1") or off ("0") for one launch,
// over whatever is saved. `--developer-mode` sets it.
const DeveloperModeEnv = "GAIA_DEVELOPER_MODE"

// developerModeKey is the config.json key the Developer screens of both apps
// write; src/gaia/developer_mode.py reads the same one.
const developerModeKey = "developer_mode"

// DeveloperModeConfig is developer mode as asked for, and who asked.
type DeveloperModeConfig struct {
	Enabled bool
	// Locked is true when DeveloperModeEnv decided it, so saving the switch
	// would change nothing for this launch.
	Locked bool
	Path   string
	// Err is non-nil when the setting could not be read; callers show it
	// instead of reading a failure as "off".
	Err error
}

// ReadDeveloperMode reports developer mode: the environment when set, else
// `developer_mode` in ~/.gaia/config.json. Only a JSON boolean counts, as in
// GaiaConfig.load.
func ReadDeveloperMode() DeveloperModeConfig { return readDeveloperMode(realHostProbe(), os.LookupEnv) }

func readDeveloperMode(p hostProbe, lookup func(string) (string, bool)) DeveloperModeConfig {
	path := configPath(p)
	if raw, ok := lookup(DeveloperModeEnv); ok && strings.TrimSpace(raw) != "" {
		switch strings.TrimSpace(raw) {
		case "1":
			if marker, ok := lookup("GAIA_DEVELOPER_MODE_FROM_SETTINGS"); !ok || marker != "1" {
				return DeveloperModeConfig{Enabled: true, Locked: true, Path: path}
			}
		case "0":
			return DeveloperModeConfig{Locked: true, Path: path}
		default:
			return DeveloperModeConfig{Locked: true, Path: path, Err: fmt.Errorf(
				"%s must be 1 (on) or 0 (off). Unset it to use the switch here", DeveloperModeEnv)}
		}
	}
	if path == "" {
		return DeveloperModeConfig{}
	}
	read := p.readConfig
	if read == nil {
		read = p.readFile
	}
	raw, err := read(path)
	if errors.Is(err, os.ErrNotExist) {
		return DeveloperModeConfig{Path: path}
	}
	if err != nil {
		return DeveloperModeConfig{Path: path, Err: fmt.Errorf("cannot read %s: %w", path, err)}
	}
	var cfg struct {
		DeveloperMode *bool `json:"developer_mode"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return DeveloperModeConfig{Path: path, Err: fmt.Errorf("%s is not valid JSON: %w", path, err)}
	}
	if cfg.DeveloperMode == nil {
		return DeveloperModeConfig{Path: path}
	}
	return DeveloperModeConfig{Enabled: *cfg.DeveloperMode, Path: path}
}

// WriteDeveloperMode saves the switch, leaving every other key as it was.
func WriteDeveloperMode(enabled bool) (string, error) {
	return writeConfigKeys(map[string]any{developerModeKey: enabled})
}

// The config.json keys for who does a developer-mode fix and, when that is
// GAIA, on which model; src/gaia/developer_mode.py reads the same ones.
const (
	developerCoderKey      = "developer_coder"
	developerCoderModelKey = "developer_coder_model"
)

// DeveloperCoderConfig is the saved coder choice. Empty fields mean nothing
// was saved; the Developer screen fills in the defaults and checks the values.
type DeveloperCoderConfig struct {
	Coder string
	Model string
	// Err is non-nil when the choice could not be read.
	Err error
}

// ReadDeveloperCoder reports who fixes, as ~/.gaia/config.json has it.
func ReadDeveloperCoder() DeveloperCoderConfig { return readDeveloperCoder(realHostProbe()) }

func readDeveloperCoder(p hostProbe) DeveloperCoderConfig {
	path := configPath(p)
	if path == "" {
		return DeveloperCoderConfig{}
	}
	read := p.readConfig
	if read == nil {
		read = p.readFile
	}
	raw, err := read(path)
	if errors.Is(err, os.ErrNotExist) {
		return DeveloperCoderConfig{}
	}
	if err != nil {
		return DeveloperCoderConfig{Err: fmt.Errorf("cannot read %s: %w", path, err)}
	}
	var cfg struct {
		Coder *string `json:"developer_coder"`
		Model *string `json:"developer_coder_model"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return DeveloperCoderConfig{Err: fmt.Errorf("%s is not valid JSON: %w", path, err)}
	}
	var out DeveloperCoderConfig
	if cfg.Coder != nil {
		out.Coder = *cfg.Coder
	}
	if cfg.Model != nil {
		out.Model = *cfg.Model
	}
	return out
}

// WriteDeveloperCoder saves who fixes. model is saved only when it is not
// empty, so choosing Claude Code keeps the model GAIA would use.
func WriteDeveloperCoder(coder, model string) (string, error) {
	keys := map[string]any{developerCoderKey: coder}
	if model != "" {
		keys[developerCoderModelKey] = model
	}
	return writeConfigKeys(keys)
}

// FeatureTierEnv forces one feature tier for a launch, over what is saved.
const FeatureTierEnv = "GAIA_FEATURE_TIER"

// featureTierKey is the config.json key for the forced tier;
// src/gaia/agents/base/model_features.py reads the same one.
const featureTierKey = "feature_tier"

// FeatureTierConfig is the forced feature tier: "" follows the model.
type FeatureTierConfig struct {
	Tier string
	// Locked is true when FeatureTierEnv decided it.
	Locked bool
	Err    error
}

// ReadFeatureTier reports the forced tier: the environment when set, else
// `feature_tier` in ~/.gaia/config.json.
func ReadFeatureTier() FeatureTierConfig { return readFeatureTier(realHostProbe(), os.LookupEnv) }

func readFeatureTier(p hostProbe, lookup func(string) (string, bool)) FeatureTierConfig {
	if raw, ok := lookup(FeatureTierEnv); ok && strings.TrimSpace(raw) != "" {
		return FeatureTierConfig{Tier: strings.ToLower(strings.TrimSpace(raw)), Locked: true}
	}
	path := configPath(p)
	if path == "" {
		return FeatureTierConfig{}
	}
	read := p.readConfig
	if read == nil {
		read = p.readFile
	}
	raw, err := read(path)
	if errors.Is(err, os.ErrNotExist) {
		return FeatureTierConfig{}
	}
	if err != nil {
		return FeatureTierConfig{Err: fmt.Errorf("cannot read %s: %w", path, err)}
	}
	var cfg struct {
		Tier *string `json:"feature_tier"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return FeatureTierConfig{Err: fmt.Errorf("%s is not valid JSON: %w", path, err)}
	}
	if cfg.Tier == nil {
		return FeatureTierConfig{}
	}
	return FeatureTierConfig{Tier: *cfg.Tier}
}

// WriteFeatureTier saves the forced tier; "" saves null, which follows the model.
func WriteFeatureTier(tier string) (string, error) {
	if tier == "" {
		return writeConfigKeys(map[string]any{featureTierKey: nil})
	}
	return writeConfigKeys(map[string]any{featureTierKey: tier})
}
