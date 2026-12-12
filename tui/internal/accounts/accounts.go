// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package accounts is the terminal UI's view of GAIA's accounts (#10108):
// several people, or one person's work and private life, each with their own
// GAIA on one PC. It mirrors src/gaia/home.py and src/gaia/accounts: the
// machine home keeps what the PC shares, <machine home>/accounts/<id> keeps one
// account's data, and <machine home>/accounts.json lists them.
//
// The terminal UI runs for one account for its whole life: Pin puts it in
// GAIA_ACCOUNT, so the agent it starts works on that account's data too.
package accounts

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"github.com/amd/gaia/tui/internal/gaiahome"
)

// Env names the account a process works for.
const Env = "GAIA_ACCOUNT"

var idRE = regexp.MustCompile(`^[a-z0-9]{6,32}$`)

// ConfigKeys are the config.json keys that belong to a person; with accounts
// they live in the account's own config.json. Mirrors
// src/gaia/accounts/keys.py ACCOUNT_CONFIG_KEYS (a Python test keeps them equal).
var ConfigKeys = map[string]bool{
	"default_model":             true,
	"vision_model":              true,
	"full_access":               true,
	"last_provider":             true,
	"last_model":                true,
	"cloud_reasoning_effort":    true,
	"thinking_levels":           true,
	"undo_retention_days":       true,
	"undo_max_mb":               true,
	"chat_retention_days":       true,
	"project_context":           true,
	"image_model":               true,
	"image_size":                true,
	"image_steps":               true,
	"read_aloud_voice":          true,
	"read_aloud_speed":          true,
	"read_aloud_auto":           true,
	"dynamic_tools":             true,
	"history_compaction":        true,
	"developer_mode":            true,
	"developer_coder":           true,
	"developer_coder_model":     true,
	"feature_tier":              true,
	"flagship_agent":            true,
	"hybrid_cheap_model":        true,
	"hybrid_strong_model":       true,
	"hybrid_classifier_model":   true,
	"hybrid_classifier_timeout": true,
	"hybrid_policy":             true,
	"run_mode":                  true,
	"run_profiles":              true,
	"reduced_motion":            true,
	"harness_mode":              true,
	"harness_parts":             true,
	"features_notice_seen":      true,
	"harness_last_mode":         true,
	"cloud_providers":           true,
}

// Account is what the terminal UI shows of an account: never its data.
type Account struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Color   string `json:"color"`
	Role    string `json:"role"`
	Order   int    `json:"order"`
	Lock    any    `json:"lock"`
	Pending bool   `json:"pending_removal"`
}

// HasLock reports whether the account asks for a PIN or passphrase.
func (a Account) HasLock() bool { return a.Lock != nil }

// Doc is accounts.json.
type Doc struct {
	LastAccountID string    `json:"last_account_id"`
	Accounts      []Account `json:"accounts"`
}

// Listed is every account in the administrator's order, but those being removed.
func (d Doc) Listed() []Account {
	out := make([]Account, 0, len(d.Accounts))
	for _, a := range d.Accounts {
		if !a.Pending {
			out = append(out, a)
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Order < out[j].Order })
	return out
}

// Find is the account whose id is key, or whose name is (case ignored).
func (d Doc) Find(key string) (Account, error) {
	for _, a := range d.Listed() {
		if a.ID == key {
			return a, nil
		}
	}
	for _, a := range d.Listed() {
		if strings.EqualFold(a.Name, strings.TrimSpace(key)) {
			return a, nil
		}
	}
	names := make([]string, 0, len(d.Accounts))
	for _, a := range d.Listed() {
		names = append(names, a.Name)
	}
	return Account{}, fmt.Errorf("there is no account called %q; this PC has: %s",
		key, strings.Join(names, ", "))
}

// MachineHome mirrors gaia.home.machine_home: GAIA_HOME, then GAIA_CONFIG_DIR,
// then ~/.gaia. Empty when no home folder can be found.
func MachineHome() string {
	for _, name := range []string{"GAIA_HOME", "GAIA_CONFIG_DIR"} {
		if dir := strings.TrimSpace(os.Getenv(name)); dir != "" {
			return gaiahome.ExpandPath(dir)
		}
	}
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	return filepath.Join(home, ".gaia")
}

// Load reads accounts.json under machineHome; (nil, nil) before the PC has accounts.
func Load(machineHome string) (*Doc, error) {
	if machineHome == "" {
		return nil, nil
	}
	path := filepath.Join(machineHome, "accounts.json")
	raw, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("cannot read GAIA's accounts at %s: %w", path, err)
	}
	var doc Doc
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("GAIA's accounts at %s can't be read (%v); restore the file "+
			"from a backup, or run `gaia account reset-admin`", path, err)
	}
	return &doc, nil
}

// Current is the account this process works for: GAIA_ACCOUNT, else the one
// opened last. ok is false before the PC has accounts.
func Current() (acct Account, ok bool, err error) {
	doc, err := Load(MachineHome())
	if err != nil || doc == nil {
		return Account{}, false, err
	}
	id := strings.TrimSpace(os.Getenv(Env))
	if id == "" {
		id = doc.LastAccountID
	}
	for _, a := range doc.Accounts {
		if a.ID == id {
			return a, true, nil
		}
	}
	for _, a := range doc.Accounts {
		if a.Role == "admin" {
			return a, true, nil
		}
	}
	return Account{}, false, fmt.Errorf("accounts.json names no account %q and has no administrator", id)
}

// Pin runs this process, and every program it starts, for key (a name or id);
// with key empty, for the account opened last. It returns the account, or
// ok false on a PC without accounts.
func Pin(key string) (acct Account, ok bool, err error) {
	doc, err := Load(MachineHome())
	if err != nil {
		return Account{}, false, err
	}
	if doc == nil {
		if key != "" {
			return Account{}, false, errors.New("this PC has no GAIA accounts yet; open the GAIA app once to make the first one")
		}
		return Account{}, false, nil
	}
	if key != "" {
		acct, err = doc.Find(key)
	} else {
		acct, ok, err = Current()
		if err == nil && !ok {
			err = errors.New("no account to open")
		}
	}
	if err != nil {
		return Account{}, false, err
	}
	if !idRE.MatchString(acct.ID) {
		return Account{}, false, fmt.Errorf("accounts.json has a damaged account id %q", acct.ID)
	}
	if err := os.Setenv(Env, acct.ID); err != nil {
		return Account{}, false, err
	}
	if len(doc.Listed()) > 1 {
		label = acct.Name
	}
	return acct, true, nil
}

// label is the pinned account's name when the PC has several, for the header.
var label string

// Label is the account the header names: "" with one account or none.
func Label() string { return label }

// Home is the folder that keeps the current account's data: the machine home
// on a PC without accounts.
func Home() string {
	machine := MachineHome()
	acct, ok, err := Current()
	if err != nil || !ok || machine == "" {
		return machine
	}
	return filepath.Join(machine, "accounts", acct.ID)
}

// ConfigPathFor is the account's own config.json when machineConfig is the
// PC's config.json and the PC has accounts; "" otherwise (one file holds all).
func ConfigPathFor(machineConfig string) string {
	if machineConfig == "" || strings.TrimSpace(os.Getenv("GAIA_CONFIG_FILE")) != "" {
		return ""
	}
	machine := MachineHome()
	if filepath.Clean(machineConfig) != filepath.Join(machine, "config.json") {
		return ""
	}
	acct, ok, err := Current()
	if err != nil || !ok {
		return ""
	}
	return filepath.Join(machine, "accounts", acct.ID, "config.json")
}

// Merge is one config document: the PC's keys, then the account's own over them.
func Merge(machine, account map[string]any) map[string]any {
	out := map[string]any{}
	for k, v := range machine {
		if !ConfigKeys[k] {
			out[k] = v
		}
	}
	for k, v := range account {
		if ConfigKeys[k] {
			out[k] = v
		}
	}
	return out
}

// Split is Merge's inverse: the PC's keys and the account's.
func Split(doc map[string]any) (machine, account map[string]any) {
	machine, account = map[string]any{}, map[string]any{}
	for k, v := range doc {
		if ConfigKeys[k] {
			account[k] = v
		} else {
			machine[k] = v
		}
	}
	return machine, account
}

// MergedConfig is machineRaw with the account's own keys over it, as JSON,
// when the PC has accounts; machineRaw unchanged otherwise. read reads a file
// (under the shared lock); a missing account file is an empty one.
func MergedConfig(machineConfig string, machineRaw []byte, read func(string) ([]byte, error)) ([]byte, error) {
	accountConfig := ConfigPathFor(machineConfig)
	if accountConfig == "" {
		return machineRaw, nil
	}
	machine := map[string]any{}
	if len(machineRaw) > 0 {
		if err := json.Unmarshal(machineRaw, &machine); err != nil {
			return nil, fmt.Errorf("%s is not valid JSON: %w", machineConfig, err)
		}
	}
	account := map[string]any{}
	raw, err := read(accountConfig)
	switch {
	case err == nil && len(raw) > 0:
		if err := json.Unmarshal(raw, &account); err != nil {
			return nil, fmt.Errorf("%s is not valid JSON: %w", accountConfig, err)
		}
	case err != nil && !errors.Is(err, os.ErrNotExist):
		return nil, fmt.Errorf("cannot read %s: %w", accountConfig, err)
	}
	return json.Marshal(Merge(machine, account))
}

// DirFor is the current account's folder below machineDir, or machineDir on a
// PC without accounts. lookup reads GAIA_ACCOUNT (nil: the process env).
func DirFor(machineDir string, lookup func(string) (string, bool)) string {
	doc, err := Load(machineDir)
	if err != nil || doc == nil {
		return machineDir
	}
	if lookup == nil {
		lookup = os.LookupEnv
	}
	id, _ := lookup(Env)
	id = strings.TrimSpace(id)
	if id == "" {
		id = doc.LastAccountID
	}
	if !idRE.MatchString(id) {
		for _, a := range doc.Accounts {
			if a.Role == "admin" {
				id = a.ID
			}
		}
	}
	if !idRE.MatchString(id) {
		return machineDir
	}
	return filepath.Join(machineDir, "accounts", id)
}
