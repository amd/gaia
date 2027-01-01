// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"fmt"
	"strings"

	"github.com/amd/gaia/tui/internal/lemonade"
)

// The config.json keys that hold model ids, as in
// src/gaia/llm/retired_models.py.
var (
	retiredModelKeys = []string{
		"default_model", "last_model", "vision_model", "developer_coder_model",
		"hybrid_cheap_model", "hybrid_strong_model", "hybrid_classifier_model",
	}
	retiredProfileKeys  = []string{"run_profiles", "remote_profiles"}
	retiredPerModelKeys = []string{"context_sizes", "thinking_levels", "chat_sampling"}
)

// MoveRetiredModels points saved choices of a model its provider is removing at
// the replacement, and returns what to tell the user, "" when nothing moved.
func MoveRetiredModels() (string, error) {
	p := realHostProbe()
	raw, ok, err := readSharedConfig(p, configPath(p))
	if err != nil || !ok {
		return "", err
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return "", err
	}
	if len(moveRetired(doc)) == 0 {
		return "", nil
	}
	var moved []string
	if _, err := editConfigDoc(func(doc map[string]any) error {
		moved = moveRetired(doc)
		return nil
	}); err != nil {
		return "", err
	}
	lines := make([]string, 0, len(moved))
	for _, old := range moved {
		lines = append(lines, fmt.Sprintf("Fireworks is retiring %s, so GAIA now uses its replacement, %s.",
			strings.TrimPrefix(old, "fireworks."), strings.TrimPrefix(lemonade.Replacement(old), "fireworks.")))
	}
	return strings.Join(lines, " "), nil
}

// moveRetired edits doc in place and returns the ids that moved, each once.
func moveRetired(doc map[string]any) []string {
	var moved []string
	seen := map[string]bool{}
	note := func(old string) {
		if next := lemonade.Replacement(old); !seen[next] {
			seen[next] = true
			moved = append(moved, old)
		}
	}
	swap := func(holder map[string]any, key string) {
		old, ok := holder[key].(string)
		if !ok || lemonade.Replacement(old) == old {
			return
		}
		holder[key] = lemonade.Replacement(old)
		note(old)
	}
	for _, key := range retiredModelKeys {
		swap(doc, key)
	}
	for _, key := range retiredProfileKeys {
		profiles, _ := doc[key].(map[string]any)
		for _, profile := range profiles {
			if p, ok := profile.(map[string]any); ok {
				swap(p, "chat")
			}
		}
	}
	for _, key := range retiredPerModelKeys {
		settings, _ := doc[key].(map[string]any)
		for old, value := range settings {
			next := lemonade.Replacement(old)
			if next == old {
				continue
			}
			// A value already saved for the replacement wins.
			if _, has := settings[next]; !has {
				settings[next] = value
			}
			delete(settings, old)
			note(old)
		}
	}
	return moved
}
