// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"fmt"

	"github.com/amd/gaia/tui/internal/lemonade"
)

// WriteSampling changes one override or resets only this model, under the
// same read-modify-write lock as Agent UI. Other settings stay untouched.
func WriteSampling(model, key, value string, options lemonade.ThinkingOptions) error {
	var setting any
	reset := key == "reset" && value == ""
	if !reset {
		var err error
		setting, err = lemonade.ParseSampling(key, value, options)
		if err != nil {
			return err
		}
	}
	_, err := editConfigDoc(func(doc map[string]any) error {
		samples, id, err := lemonade.SettingsFor(doc, lemonade.SamplingKey, model)
		if err != nil {
			return err
		}
		vals := map[string]any{}
		if entry, exists := samples[id]; exists && !reset {
			vals, exists = entry.(map[string]any)
			if !exists {
				return fmt.Errorf("invalid %s for %s in config.json, use /sampling reset", lemonade.SamplingKey, id)
			}
		}
		if reset || key == "thinking" {
			levels, name, err := lemonade.SettingsFor(doc, lemonade.ThinkingLevelsKey, model)
			if err != nil {
				return err
			}
			delete(levels, name)
			if len(levels) == 0 {
				delete(doc, lemonade.ThinkingLevelsKey)
			}
			delete(vals, "reasoning_effort")
			delete(vals, "enable_thinking")
			if _, ok := setting.(bool); ok {
				vals["enable_thinking"] = setting
			} else if setting != nil && lemonade.RegisteredEffort(model, value) {
				levels[model] = value
				doc[lemonade.ThinkingLevelsKey] = levels
			} else if setting != nil {
				vals["reasoning_effort"] = setting
			}
		} else if setting == nil {
			delete(vals, key)
		} else {
			vals[key] = setting
		}
		if len(vals) == 0 {
			delete(samples, id)
		} else {
			samples[id] = vals
		}
		if len(samples) == 0 {
			delete(doc, lemonade.SamplingKey)
		} else {
			doc[lemonade.SamplingKey] = samples
		}
		return nil
	})
	return err
}
