// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"

	"github.com/amd/gaia/tui/internal/filelock"
)

// CustomRemoved is what RemoveCustomModel did, in `gaia model remove --json`'s shape.
type CustomRemoved struct {
	ID          string   `json:"removed"`
	DisplayName string   `json:"display_name"`
	Cleared     []string `json:"cleared"`
}

// RemoveCustomModel forgets a model the user added from a link and deletes its
// download, as gaia.llm.custom_models.remove_custom_model does, so it works
// where only gaia-cli and gaiacpp are installed. A model that was the default
// or the last one picked stops being either.
func (c *Client) RemoveCustomModel(ctx context.Context, id string) (CustomRemoved, error) {
	path := ConfigPath()
	if path == "" {
		return CustomRemoved{}, fmt.Errorf("could not find GAIA's config folder: no home directory, " +
			"and none of GAIA_CONFIG_FILE, GAIA_CONFIG_DIR or GAIA_HOME is set")
	}
	raw, err := filelock.ReadFile(path)
	if err != nil && !os.IsNotExist(err) {
		return CustomRemoved{}, fmt.Errorf("cannot read %s for your added models: %v", path, err)
	}
	var entry *customModel
	if len(raw) > 0 {
		var doc struct {
			Custom []customModel `json:"custom_models"`
		}
		if err := json.Unmarshal(raw, &doc); err != nil {
			return CustomRemoved{}, fmt.Errorf("%s cannot be read (%v) — fix the file by hand or delete it", path, err)
		}
		for i := range doc.Custom {
			if SameLocalID(doc.Custom[i].ID, id) {
				entry = &doc.Custom[i]
				break
			}
		}
	}
	if entry == nil {
		return CustomRemoved{}, fmt.Errorf("%s is not a model you added, so it can't be removed here", id)
	}
	name := entry.DisplayName
	if name == "" {
		name = strings.TrimPrefix(entry.ID, "user.")
	}

	if err := c.deleteListed(ctx, *entry, name); err != nil {
		return CustomRemoved{}, err
	}
	cleared, err := forgetCustomModel(path, entry.ID)
	if err != nil {
		return CustomRemoved{}, err
	}
	return CustomRemoved{ID: entry.ID, DisplayName: name, Cleared: cleared}, nil
}

// deleteListed deletes the entry's download when Lemonade lists it under that
// name and checkpoint, so another model sharing the bare name is never touched.
// An FLM built-in is listed whether or not it is downloaded.
func (c *Client) deleteListed(ctx context.Context, entry customModel, name string) error {
	var reply struct {
		Data []struct {
			ID         string `json:"id"`
			Checkpoint string `json:"checkpoint"`
			Downloaded bool   `json:"downloaded"`
		} `json:"data"`
	}
	if err := c.request(ctx, "GET", "/models?show_all=true", nil, &reply); err != nil {
		return fmt.Errorf("could not list Lemonade's models to remove %s: %w", name, err)
	}
	for _, m := range reply.Data {
		if !SameLocalID(m.ID, entry.ID) || !strings.EqualFold(m.Checkpoint, entry.Checkpoint) {
			continue
		}
		if entry.Recipe == "flm" && !m.Downloaded {
			return nil
		}
		if err := c.request(ctx, "POST", "/delete", map[string]string{"model_name": m.ID}, nil); err != nil {
			return fmt.Errorf("could not delete %s from Lemonade: %w. %s is still in your list; try again "+
				"once nothing is using it", name, err, name)
		}
		return nil
	}
	return nil
}

// forgetCustomModel drops id from custom_models and from default_model and
// last_model (with last_provider), under the lock the Python side uses.
func forgetCustomModel(path, id string) ([]string, error) {
	lock, err := filelock.Acquire(path, filelock.Timeout)
	if err != nil {
		return nil, fmt.Errorf("could not save GAIA config at %s: %w", path, err)
	}
	defer lock.Release()
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("could not read GAIA config at %s: %w", path, err)
	}
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("GAIA config at %s is not valid JSON: %w. Fix or delete it, then try again", path, err)
	}
	if list, ok := doc["custom_models"].([]any); ok {
		kept := list[:0:0]
		for _, item := range list {
			if e, ok := item.(map[string]any); ok {
				if other, _ := e["id"].(string); SameLocalID(other, id) {
					continue
				}
			}
			kept = append(kept, item)
		}
		if len(kept) > 0 {
			doc["custom_models"] = kept
		} else {
			delete(doc, "custom_models")
		}
	}
	var cleared []string
	for _, key := range []string{"default_model", "last_model"} {
		if v, _ := doc[key].(string); SameLocalID(strings.TrimSpace(v), id) {
			delete(doc, key)
			cleared = append(cleared, key)
		}
	}
	for _, key := range cleared {
		if key == "last_model" {
			delete(doc, "last_provider")
		}
	}
	encoded, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return nil, fmt.Errorf("could not encode GAIA config: %w", err)
	}
	if err := filelock.WriteAtomic(path, append(encoded, '\n'), 0o600); err != nil {
		return nil, fmt.Errorf("could not write GAIA config to %s: %w", path, err)
	}
	return cleared, nil
}
