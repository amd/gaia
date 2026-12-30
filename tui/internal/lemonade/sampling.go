// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"github.com/amd/gaia/tui/internal/filelock"
)

const (
	SamplingKey       = "chat_sampling"
	ThinkingLevelsKey = "thinking_levels"
)

// The native sidecar accepts one lower-case word of up to 32 characters.
var effortWord = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`)

// Sampling is the selected model's saved overrides. Absent fields inherit
// the model's defaults. A numeric zero is a deliberate override.
type Sampling map[string]any

// SettingsFor finds a saved entry even if Lemonade added or stripped user.
// Refuse ambiguous edits rather than discard one of two spellings.
func SettingsFor(doc map[string]any, key, model string) (map[string]any, string, error) {
	raw, ok := doc[key]
	if !ok {
		return map[string]any{}, model, nil
	}
	entries, ok := raw.(map[string]any)
	if !ok {
		return nil, "", fmt.Errorf("%s must map model ids to settings in config.json", key)
	}
	var found string
	for id := range entries {
		if SameLocalID(strings.TrimSpace(id), model) {
			if found != "" {
				return nil, "", fmt.Errorf("multiple entries for %s in %s in config.json", model, key)
			}
			found = id
		}
	}
	if found == "" {
		found = model
	}
	return entries, found, nil
}

// ReadSampling returns just the explicit chat overrides for a relay request.
// The sidecar validates thinking_levels against its own model registry.
func ReadSampling(model string) (Sampling, error) {
	return readSampling(model, false)
}

// DisplaySampling includes the registered level for /sampling show.
func DisplaySampling(model string) (Sampling, error) {
	return readSampling(model, true)
}

func readSampling(model string, display bool) (Sampling, error) {
	path := ConfigPath()
	if path == "" {
		return nil, fmt.Errorf("cannot locate ~/.gaia/config.json (no home directory)")
	}
	raw, err := filelock.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return Sampling{}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read %s: %w", path, err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("cannot read %s: %w", path, err)
	}
	samples, id, err := SettingsFor(doc, SamplingKey, model)
	if err != nil {
		return nil, err
	}
	values := Sampling{}
	if entry, exists := samples[id]; exists {
		data, ok := entry.(map[string]any)
		if !ok {
			return nil, fmt.Errorf("invalid %s for %s in config.json", SamplingKey, id)
		}
		values = data
	}
	levels, id, err := SettingsFor(doc, ThinkingLevelsKey, model)
	if err != nil {
		return nil, err
	}
	if level, exists := levels[id]; exists {
		if values["reasoning_effort"] != nil || values["enable_thinking"] != nil {
			return nil, fmt.Errorf("conflicting thinking settings for %s, use /sampling thinking auto", model)
		}
		if display {
			values["reasoning_effort"] = level
		}
	}
	for key, value := range values {
		switch key {
		case "enable_thinking":
			if _, ok := value.(bool); !ok || values["reasoning_effort"] != nil {
				return nil, fmt.Errorf("invalid thinking switch for %s, use /sampling reset", model)
			}
		case "reasoning_effort":
			if level, ok := value.(string); !ok || !effortWord.MatchString(level) || level == "auto" {
				return nil, fmt.Errorf("invalid thinking level for %s, use /sampling reset", model)
			}
		default:
			n, ok := value.(float64)
			if !ok {
				return nil, fmt.Errorf("invalid %s value for %s, use /sampling reset", key, model)
			}
			if _, err := ParseSampling(key, strconv.FormatFloat(n, 'f', -1, 64)); err != nil || key == "thinking" {
				return nil, fmt.Errorf("invalid %s value for %s, use /sampling reset", key, model)
			}
		}
	}
	return values, nil
}

// ParseSampling validates one change. A nil result clears the setting.
func ParseSampling(key, value string) (any, error) {
	switch key {
	case "thinking":
		switch value {
		case "auto":
			return nil, nil
		case "on", "off":
			return value == "on", nil
		}
		if !effortWord.MatchString(value) {
			return nil, fmt.Errorf("choose on, off, auto or a thinking level the model supports")
		}
		return value, nil
	case "temperature", "top_p", "top_k", "min_p", "repeat_penalty":
	default:
		return nil, fmt.Errorf("unknown setting %q, use /sampling to list the choices", key)
	}
	if value == "auto" {
		return nil, nil
	}
	if key == "top_k" {
		n, err := strconv.ParseInt(value, 10, 32)
		if err != nil || n < 0 {
			return nil, fmt.Errorf("top_k must be an integer from 0 to %d", math.MaxInt32)
		}
		return n, nil
	}
	max := map[string]float64{"temperature": 2, "top_p": 1, "min_p": 1}
	n, err := strconv.ParseFloat(value, 64)
	if err != nil || n < 0 || math.IsNaN(n) || math.IsInf(n, 0) {
		return nil, fmt.Errorf("%s must be a finite, non-negative number", key)
	}
	if limit, ok := max[key]; ok && n > limit {
		return nil, fmt.Errorf("%s must be between 0 and %g", key, limit)
	}
	return n, nil
}

// ThinkingLevels reads only this loaded model's native choices, never those
// of an unrelated model sharing the same Lemonade server.
func (c *Client) ThinkingLevels(ctx context.Context, model string) ([]string, error) {
	var health healthReply
	if err := c.get(ctx, "/health", &health); err != nil {
		return nil, err
	}
	for _, loaded := range health.Loaded {
		if !SameLocalID(loaded.ModelName, model) {
			continue
		}
		var levels []string
		for _, value := range loaded.Efforts {
			level, ok := value.(string)
			if ok && effortWord.MatchString(level) && level != "auto" && !slices.Contains(levels, level) {
				levels = append(levels, level)
			}
		}
		return levels, nil
	}
	return nil, fmt.Errorf("%s is not loaded. Send a message first, then use /sampling levels", model)
}
