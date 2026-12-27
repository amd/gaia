// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"

	"github.com/amd/gaia/tui/internal/filelock"
)

// customFloorCtx is ADDED_MODEL_CTX in gaia.llm.custom_models: the window an
// added model loads with unless its own context is smaller.
const customFloorCtx = 32768

// customModel is one entry of config.json's `custom_models`, which
// gaia.llm.custom_models writes after a pasted Hugging Face link passes its
// checks. Adding goes through `gaia model add`; RemoveCustomModel removes.
type customModel struct {
	ID            string  `json:"id"`
	DisplayName   string  `json:"display_name"`
	Checkpoint    string  `json:"checkpoint"`
	Recipe        string  `json:"recipe"`
	MMProj        string  `json:"mmproj"`
	Vision        bool    `json:"vision"`
	Reasoning     bool    `json:"reasoning"`
	SizeGB        float64 `json:"size_gb"`
	ContextLength int64   `json:"context_length"`
	SourceURL     string  `json:"source_url"`
}

// ReadCustomModels returns the models the user added from a Hugging Face link,
// as local recommendations that register on their first pull. A missing file
// or key is no models; a malformed one is an error, as it is in Python.
func ReadCustomModels() ([]Recommended, error) {
	path := ConfigPath()
	if path == "" {
		return nil, nil
	}
	raw, err := filelock.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read %s for your added models: %v", path, err)
	}
	return parseCustomModels(raw, path)
}

// ReadChosenModels returns config.json's default_model and last_model, the
// models the user already chose. A missing file or key is none.
func ReadChosenModels() ([]string, error) {
	path := ConfigPath()
	if path == "" {
		return nil, nil
	}
	raw, err := filelock.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read %s for the models you chose: %v", path, err)
	}
	var doc struct {
		Default string `json:"default_model"`
		Last    string `json:"last_model"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("%s cannot be read (%v) — fix the file by hand or delete it", path, err)
	}
	var out []string
	for _, id := range []string{doc.Default, doc.Last} {
		if id = strings.TrimSpace(id); id != "" {
			out = append(out, id)
		}
	}
	return out, nil
}

// OnlyProvenNPU drops NPU builds GAIA has not run its evals on: an NPU entry
// stays only when it is recommended (GAIA's NPU models), added from a link, or in
// keep, the models the user already chose, so an earlier choice still loads.
func OnlyProvenNPU(entries []Entry, keep []string) []Entry {
	out := entries[:0:0]
	for _, e := range entries {
		npu := e.OnNPU() || strings.HasSuffix(strings.ToLower(e.Model.ID), "-flm")
		kept := e.Recommended != nil
		for _, id := range keep {
			kept = kept || strings.EqualFold(id, e.Model.ID)
		}
		if npu && !kept {
			continue
		}
		out = append(out, e)
	}
	return out
}

func parseCustomModels(raw []byte, path string) ([]Recommended, error) {
	var doc struct {
		Custom []customModel `json:"custom_models"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("%s cannot be read (%v) — fix the file by hand or delete it", path, err)
	}
	out := make([]Recommended, 0, len(doc.Custom))
	for _, c := range doc.Custom {
		// An FLM entry names a Lemonade built-in, which never registers.
		builtin := strings.HasSuffix(c.ID, "-FLM")
		if (!strings.HasPrefix(c.ID, "user.") && !builtin) || c.Checkpoint == "" || c.Recipe == "" {
			return nil, fmt.Errorf("%s: an entry in custom_models has no user. or -FLM id, checkpoint or recipe "+
				"(%q). Remove it with `gaia model remove`, or fix the file by hand", path, c.ID)
		}
		ctx := int64(customFloorCtx)
		if c.ContextLength > 0 && c.ContextLength < ctx {
			ctx = c.ContextLength
		}
		label := c.DisplayName
		if label == "" {
			label = strings.TrimPrefix(c.ID, "user.")
		}
		registerAs, device := c.ID, ""
		if builtin {
			registerAs, device = "", "npu"
		}
		out = append(out, Recommended{
			ID:         c.ID,
			Provider:   "local",
			Label:      label,
			Note:       "added by you from " + c.SourceURL,
			Device:     device,
			RegisterAs: registerAs,
			SizeGB:     c.SizeGB,
			Checkpoint: c.Checkpoint,
			Recipe:     c.Recipe,
			MMProj:     c.MMProj,
			Vision:     c.Vision,
			Reasoning:  c.Reasoning,
			MinCtxSize: ctx,
			Custom:     true,
			SourceURL:  c.SourceURL,
		})
	}
	return out, nil
}

// SameLocalID compares two local model ids the way Lemonade names them: a
// registered `user.X` is listed as `X`, and case is not significant.
func SameLocalID(a, b string) bool {
	trim := func(s string) string {
		s = strings.ToLower(s)
		return strings.TrimPrefix(s, "user.")
	}
	return a != "" && b != "" && trim(a) == trim(b)
}

// SameModelID tells whether two ids, local or cloud, name one model: case,
// surrounding space and a `user.` prefix don't matter, and Fireworks lists
// `fireworks.x` as `fireworks.accounts/fireworks/models/x` too.
func SameModelID(a, b string) bool {
	if a == "" || b == "" {
		return false
	}
	key := func(id string) string {
		id = strings.TrimPrefix(strings.TrimSpace(id), "user.")
		if IsCloudID(id) {
			return rankKey(id)
		}
		return id
	}
	return strings.EqualFold(key(a), key(b))
}
