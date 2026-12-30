// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"bytes"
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
	// top_k must be a JSON integer. Decoding 1.0 as a float and formatting
	// it again would silently turn a value the other clients reject into 1.
	var doc map[string]any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&doc); err != nil {
		return nil, fmt.Errorf("cannot read %s: %w", path, err)
	}
	if len(bytes.Trim(raw[decoder.InputOffset():], " \r\n\t")) != 0 {
		return nil, fmt.Errorf("cannot read %s: unexpected text after config", path)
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
			n, ok := value.(json.Number)
			if !ok {
				return nil, fmt.Errorf("invalid %s value for %s, use /sampling reset", key, model)
			}
			parsed, err := ParseSampling(key, n.String(), ThinkingOptions{})
			if err != nil {
				return nil, fmt.Errorf("invalid %s value for %s, use /sampling reset", key, model)
			}
			values[key] = parsed
		}
	}
	return values, nil
}

// ParseSampling validates one change. A nil result clears the setting.
func ParseSampling(key, value string, options ThinkingOptions) (any, error) {
	switch key {
	case "thinking":
		if value == "auto" {
			return nil, nil
		}
		if !slices.Contains(options.Levels, value) {
			return nil, fmt.Errorf("cannot save thinking %q. Choose %s or auto", value, strings.Join(options.Levels, ", "))
		}
		if options.Binary {
			return value == "on", nil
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

// ThinkingOptions distinguishes a chat-template switch from a native effort
// named "off". As in Agent UI, reported levels take precedence over built-ins.
type ThinkingOptions struct {
	Levels []string
	Binary bool
}

// RegisteredEffort mirrors the verified thinking_levels in GAIA's MODELS.
// Keep these in thinking_levels so all clients can validate the saved choice.
func RegisteredEffort(model, level string) bool {
	return slices.Contains(registeredEfforts(model), level)
}

func registeredEfforts(model string) []string {
	if SameLocalID(model, "Qwen4-35B-A3B-GGUF") || SameLocalID(model, "Qwen4-35B-A3B-Loom") {
		return []string{"low", "high", "xhigh"}
	}
	return nil
}

// ThinkingLevels limits discovery to the active model. A server without
// metadata can still use verified choices or the binary thinking switch.
func (c *Client) ThinkingLevels(ctx context.Context, model string) (ThinkingOptions, error) {
	// These small Qwen3.5 builds can exhaust their entire reply reasoning.
	for _, id := range []string{"Qwen3.5-2B-GGUF", "Qwen3.5-4B-GGUF", "Qwen3.5-2B-Text-GGUF", "Qwen3.5-4B-Text-GGUF"} {
		if SameLocalID(id, model) {
			return ThinkingOptions{Levels: []string{"off"}, Binary: true}, nil
		}
	}
	var health healthReply
	err := c.get(ctx, "/health", &health)
	if err == nil {
		for _, loaded := range health.Loaded {
			name := loaded.ModelName
			if name == "" {
				name = loaded.ID
			}
			if !SameLocalID(name, model) {
				continue
			}
			// A different loaded model's metadata must not prevent this lookup.
			var reported []any
			if len(loaded.Efforts) > 0 {
				if err = json.Unmarshal(loaded.Efforts, &reported); err != nil {
					err = fmt.Errorf("invalid thinking levels for %s: %w", model, err)
					break
				}
			}
			var levels []string
			for _, value := range reported {
				level, ok := value.(string)
				if ok && effortWord.MatchString(level) && level != "auto" && !slices.Contains(levels, level) {
					levels = append(levels, level)
				}
			}
			if slices.ContainsFunc(levels, func(v string) bool { return v != "none" && v != "off" }) {
				return ThinkingOptions{Levels: levels}, nil
			}
			break
		}
	}
	if levels := registeredEfforts(model); len(levels) > 0 {
		return ThinkingOptions{Levels: levels}, err
	}
	return ThinkingOptions{Levels: []string{"on", "off"}, Binary: true}, err
}
