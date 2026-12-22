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

// ReadAddedProviders returns the ids of the cloud providers the user added,
// config.json's `cloud_providers` as gaia.llm.cloud_providers writes it. A
// missing file or key is none; a malformed one is an error.
func ReadAddedProviders() ([]string, error) {
	path := ConfigPath()
	if path == "" {
		return nil, nil
	}
	raw, err := filelock.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read %s for your added cloud providers: %v", path, err)
	}
	var doc struct {
		Providers []struct {
			ID string `json:"id"`
		} `json:"cloud_providers"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("%s cannot be read for your added cloud providers (%v) — fix the file by hand", path, err)
	}
	ids := make([]string, 0, len(doc.Providers))
	for _, p := range doc.Providers {
		if p.ID != "" {
			ids = append(ids, p.ID)
		}
	}
	return ids, nil
}

// IsAddedCloudID reports an id served by a cloud provider the user added. Only
// a saved provider counts: `user.*` and versioned local ids contain dots too.
// gaia.llm.lemonade_client.cloud_model_provider applies the same rule.
func IsAddedCloudID(id string) (bool, error) {
	provider, upstream, ok := strings.Cut(id, ".")
	if !ok || provider == "" || upstream == "" {
		return false, nil
	}
	ids, err := ReadAddedProviders()
	if err != nil {
		return false, err
	}
	for _, p := range ids {
		if p == provider {
			return true, nil
		}
	}
	return false, nil
}
