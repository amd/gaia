// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"

	"github.com/amd/gaia/tui/internal/accounts"
	"github.com/amd/gaia/tui/internal/filelock"
)

// Full access as a persistent preference.
//
// `--full-access` and `/full-access confirm` are per-launch: deliberate, and
// gone when the session ends. That is right for trying it, and wrong for the
// person who works this way every day and re-types it every morning.
//
// So ~/.gaia/config.json carries `full_access`, written by
// `gaia config set full_access true` or by /full-access always. It is the ONE
// thing that can turn the mode on without somebody asking for it on this
// launch, which constrains where it may live:
//
//   - The USER's own file only. Never a project-local .env or a checked-in
//     config — a repo you cloned must not be able to switch off your
//     confirmation prompts. (This mirrors the Python side, which reads the
//     pre-dotenv environment for exactly this reason.)
//   - The banner is unaffected. It still draws on every frame the mode is on,
//     and the launch notice says WHICH source turned it on, so "why is this
//     on?" always has a visible answer.
//   - Unreadable or absent means OFF. A config that cannot be parsed must not
//     be read as permission; the safe direction is the silent one. Only a
//     JSON boolean counts: GaiaConfig.load refuses a string like "yes" for
//     this key, so the two readers of this file never disagree.

// FullAccessConfig is the persisted preference plus where it came from, so the
// UI can tell the user which file to edit without guessing the path again.
type FullAccessConfig struct {
	Enabled bool
	Path    string
	// Err is non-nil when the saved setting could not be read. Callers must
	// surface it instead of treating a lock timeout as "full access is off".
	Err error
}

// ReadFullAccess reports the persisted `full_access` preference.
//
// A missing file is the normal state and is not an error: it means off, the
// same answer GaiaConfig's default gives.
func ReadFullAccess() FullAccessConfig {
	return readFullAccess(realHostProbe())
}

func readFullAccess(p hostProbe) FullAccessConfig {
	path := configPath(p)
	if path == "" {
		return FullAccessConfig{}
	}
	raw, ok, err := readSharedConfig(p, path)
	if err != nil {
		return FullAccessConfig{Path: path, Err: err}
	}
	if !ok {
		return FullAccessConfig{Path: path}
	}
	var cfg struct {
		FullAccess *bool `json:"full_access"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil || cfg.FullAccess == nil {
		// Corrupt, or the key was never written. Either way: not permission.
		return FullAccessConfig{Path: path}
	}
	return FullAccessConfig{Enabled: *cfg.FullAccess, Path: path}
}

// WriteFullAccess persists the preference, creating config.json if needed.
//
// Read-modify-write over the raw JSON object rather than a typed struct: this
// file is Python's, and every key the Go side has never heard of — profile,
// default_device, default_model, anything added later — has to survive a write
// from here untouched. Marshalling a struct would silently drop them.
func WriteFullAccess(enabled bool) (string, error) {
	return writeConfigKeys(map[string]any{"full_access": enabled})
}

// writeConfigKeys sets keys in config.json, leaving every other key as it was.
func writeConfigKeys(keys map[string]any) (string, error) {
	return editConfigDoc(func(doc map[string]any) error {
		for k, v := range keys {
			doc[k] = v
		}
		return nil
	})
}

// editConfigDoc applies edit to config.json as one locked read-modify-write,
// leaving every key edit does not touch as it was.
func editConfigDoc(edit func(doc map[string]any) error) (string, error) {
	path := configPath(realHostProbe())
	if path == "" {
		return "", fmt.Errorf("cannot locate ~/.gaia/config.json (no home directory)")
	}

	// Python's GaiaConfig.save_keys holds this same lock around its own
	// read-modify-write, so the two writers take turns instead of each
	// merging into a stale copy and dropping the other's keys.
	lock, err := filelock.Acquire(path, filelock.Timeout)
	if err != nil {
		return path, err
	}
	defer lock.Release()

	doc := map[string]any{}
	raw, err := os.ReadFile(path)
	if err == nil {
		if err := json.Unmarshal(raw, &doc); err != nil {
			// Refuse rather than overwrite: this file holds settings the user
			// put there, and replacing it wholesale would lose them.
			return path, fmt.Errorf(
				"%s is not valid JSON (%v) — fix or delete it, then try again", path, err)
		}
	} else if !os.IsNotExist(err) {
		return path, fmt.Errorf("cannot read %s: %w", path, err)
	}

	if doc == nil {
		// A file holding just `null` decodes to no map at all.
		doc = map[string]any{}
	}
	// With accounts, the account's own keys are written to its own file (#10108).
	accountPath := accounts.ConfigPathFor(path)
	if accountPath == "" {
		if err := edit(doc); err != nil {
			return path, err
		}
		return path, writeConfigDoc(path, doc)
	}
	if err := os.MkdirAll(filepath.Dir(accountPath), 0o700); err != nil {
		return accountPath, fmt.Errorf("cannot create %s: %w", filepath.Dir(accountPath), err)
	}
	accountLock, err := filelock.Acquire(accountPath, filelock.Timeout)
	if err != nil {
		return accountPath, err
	}
	defer accountLock.Release()
	account := map[string]any{}
	if raw, err := os.ReadFile(accountPath); err == nil {
		if err := json.Unmarshal(raw, &account); err != nil {
			return accountPath, fmt.Errorf(
				"%s is not valid JSON (%v) — fix or delete it, then try again", accountPath, err)
		}
	} else if !os.IsNotExist(err) {
		return accountPath, fmt.Errorf("cannot read %s: %w", accountPath, err)
	}
	merged := accounts.Merge(doc, account)
	if err := edit(merged); err != nil {
		return path, err
	}
	machineDoc, accountDoc := accounts.Split(merged)
	if err := writeConfigDoc(path, machineDoc); err != nil {
		return path, err
	}
	return accountPath, writeConfigDoc(accountPath, accountDoc)
}

func writeConfigDoc(path string, doc map[string]any) error {
	body, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return fmt.Errorf("cannot encode %s: %w", path, err)
	}
	if err := filelock.WriteAtomic(path, append(body, '\n'), 0o600); err != nil {
		return fmt.Errorf("cannot write %s: %w", path, err)
	}
	return nil
}
