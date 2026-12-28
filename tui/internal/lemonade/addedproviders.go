// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"encoding/json"
	"fmt"
	"os"
	"regexp"
	"strings"

	"github.com/amd/gaia/tui/internal/filelock"
)

// ReadAddedProviders returns the ids of the cloud providers the user added,
// config.json's `cloud_providers` as gaia.llm.cloud_providers writes it. A
// missing file or key is none; a malformed one is an error.
func ReadAddedProviders() ([]string, error) {
	ids, _, err := readProviderRecords()
	return ids, err
}

// readProviderRecords returns the added providers and config.json's
// `last_provider`, which outlives the provider itself.
func readProviderRecords() ([]string, string, error) {
	path := ConfigPath()
	if path == "" {
		return nil, "", nil
	}
	raw, err := filelock.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, "", nil
	}
	if err != nil {
		return nil, "", fmt.Errorf("cannot read %s for your added cloud providers: %v", path, err)
	}
	ids, last, err := providerRecords(raw)
	if err != nil {
		return nil, "", fmt.Errorf("%s cannot be read for your added cloud providers (%v) — fix the file by hand", path, err)
	}
	return ids, last, nil
}

func providerRecords(raw []byte) ([]string, string, error) {
	var doc struct {
		Providers []struct {
			ID string `json:"id"`
		} `json:"cloud_providers"`
		Last string `json:"last_provider"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, "", err
	}
	ids := make([]string, 0, len(doc.Providers))
	for _, p := range doc.Providers {
		if p.ID != "" {
			ids = append(ids, p.ID)
		}
	}
	return ids, strings.TrimSpace(doc.Last), nil
}

// providerName is what Lemonade accepts as a provider name, so `Qwen3.5-2B`
// names none; gaia.llm.model_origin applies the same rule.
var providerName = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]*$`)

// CouldBeCloudID reports an id that may name a cloud provider's model. With no
// record of the provider, saying "not downloaded" would claim it runs here.
func CouldBeCloudID(id string) bool {
	provider, upstream, ok := strings.Cut(id, ".")
	switch provider {
	case "user", "local", "lemonade", "claude", "hybrid":
		return false
	}
	return ok && upstream != "" && providerName.MatchString(provider)
}

// NotFoundReason is why a model neither here nor at a known provider can't run.
const NotFoundReason = "GAIA can't find it — its cloud provider may not be connected any more, " +
	"or it was removed from this PC"

// IsAddedCloudID reports an id served by a cloud provider the user added, or by
// the one saved with the last model. Only a saved provider counts: `user.*` and
// versioned local ids contain dots too. gaia.llm.lemonade_client.cloud_model_provider
// applies the same rule.
func IsAddedCloudID(id string) (bool, error) {
	provider, upstream, ok := strings.Cut(id, ".")
	if !ok || provider == "" || upstream == "" {
		return false, nil
	}
	ids, last, err := readProviderRecords()
	if err != nil {
		return false, err
	}
	return addedCloudID(id, provider, ids, last), nil
}

func addedCloudID(id, provider string, ids []string, last string) bool {
	if CouldBeCloudID(id) && last == provider {
		return true
	}
	for _, p := range ids {
		if p == provider {
			return true
		}
	}
	return false
}
