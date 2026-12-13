// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

// Trusted workspace folders.
//
// /workspace turns workspace mode on for one session: file edits in the folder
// GAIA was started in run without asking, and so do shell commands, inside an
// OS sandbox that can write only that folder. /workspace always also trusts the
// folder, so a later launch there starts in workspace mode, the way terminal
// tools ask once whether to trust a folder.
//
// The list lives in ~/.gaia/config.json as `workspace_folders`, the user's own
// file, and never in a project-local one: a repository you cloned must not be
// able to trust itself. Unreadable or absent means no folder is trusted.

const workspaceFoldersKey = "workspace_folders"

// WorkspaceConfig is the trusted folders plus where they are saved.
type WorkspaceConfig struct {
	Folders []string
	Path    string
	// Err is non-nil when the saved list could not be read; a caller must say
	// so rather than treat it as "nothing trusted".
	Err error
}

// ReadWorkspaceFolders reports the folders trusted with /workspace always.
func ReadWorkspaceFolders() WorkspaceConfig {
	return readWorkspaceFolders(realHostProbe())
}

func readWorkspaceFolders(p hostProbe) WorkspaceConfig {
	path := configPath(p)
	if path == "" {
		return WorkspaceConfig{}
	}
	raw, ok, err := readSharedConfig(p, path)
	if err != nil {
		return WorkspaceConfig{Path: path, Err: err}
	}
	if !ok {
		return WorkspaceConfig{Path: path}
	}
	var cfg struct {
		Folders []string `json:"workspace_folders"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		// Corrupt, or not a list of strings: not a trust anybody gave.
		return WorkspaceConfig{Path: path}
	}
	return WorkspaceConfig{Folders: cfg.Folders, Path: path}
}

// WorkspaceTrusted reports whether folder is one the user trusted.
func (c WorkspaceConfig) WorkspaceTrusted(folder string) bool {
	want := canonicalFolder(folder)
	if want == "" {
		return false
	}
	for _, f := range c.Folders {
		if sameFolder(canonicalFolder(f), want) {
			return true
		}
	}
	return false
}

// SetWorkspaceTrust trusts folder, or stops trusting it, keeping every other
// key in config.json as it was. Returns the file written.
func SetWorkspaceTrust(folder string, trusted bool) (string, error) {
	want := canonicalFolder(folder)
	if want == "" {
		return "", fmt.Errorf("cannot resolve the folder %q", folder)
	}
	return editConfigDoc(func(doc map[string]any) error {
		var kept []any
		if existing, ok := doc[workspaceFoldersKey].([]any); ok {
			for _, v := range existing {
				s, isString := v.(string)
				if isString && sameFolder(canonicalFolder(s), want) {
					continue
				}
				kept = append(kept, v)
			}
		}
		if trusted {
			kept = append(kept, want)
		}
		if len(kept) == 0 {
			delete(doc, workspaceFoldersKey)
			return nil
		}
		doc[workspaceFoldersKey] = kept
		return nil
	})
}

// TooBroadForWorkspace reports a home folder or a drive root: trusting one
// would trust everything the user owns, and the agent never takes one as its
// workspace either.
func TooBroadForWorkspace(folder string) bool {
	c := canonicalFolder(folder)
	if c == "" {
		return true
	}
	if filepath.Dir(c) == c {
		return true
	}
	home, err := os.UserHomeDir()
	return err == nil && sameFolder(canonicalFolder(home), c)
}

// canonicalFolder is folder absolute and with its links resolved, so one
// folder reached two ways is trusted once. "" when it can't be resolved.
func canonicalFolder(folder string) string {
	if strings.TrimSpace(folder) == "" {
		return ""
	}
	abs, err := filepath.Abs(folder)
	if err != nil {
		return ""
	}
	if resolved, err := filepath.EvalSymlinks(abs); err == nil {
		abs = resolved
	}
	return filepath.Clean(abs)
}

// sameFolder compares two canonical folders the way the file system does:
// case-insensitively on Windows and macOS.
func sameFolder(a, b string) bool {
	if a == "" || b == "" {
		return false
	}
	if runtime.GOOS == "windows" || runtime.GOOS == "darwin" {
		return strings.EqualFold(a, b)
	}
	return a == b
}
