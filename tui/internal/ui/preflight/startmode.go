// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"os"
	"path/filepath"
)

// projectMarkers make a folder a project whose contents somebody else may have
// written. Mirrors isCodeRepository in cpp/src/skill_library.cpp, plus the
// guidance files the agent reads only from a trusted folder.
var projectMarkers = []string{
	".git", ".hg", ".svn", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
	"package.json", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
	"CMakeLists.txt", "Makefile", "Gemfile", "composer.json",
	"CLAUDE.md", "AGENTS.md", ".claude",
}

// ReadStartMode decides whether a new session in folder starts in accept
// edits. Anything that can't be read means ask; untrusted says the only reason
// is a project folder the person hasn't trusted.
func ReadStartMode(folder string) (acceptEdits, untrusted bool) {
	p := realHostProbe()
	if TooBroadForWorkspace(folder) || asksByDefault(p) {
		return false, false
	}
	project := projectOf(canonicalFolder(folder))
	decision := projectTrust(p, project)
	if decision == "declined" || (decision != "trusted" && isProject(project)) {
		return false, true
	}
	return true, false
}

// asksByDefault reports the ask_mode setting; a config GAIA can't read asks.
func asksByDefault(p hostProbe) bool {
	path := configPath(p)
	if path == "" {
		return true
	}
	raw, ok, err := readSharedConfig(p, path)
	if err != nil {
		return true
	}
	var cfg struct {
		AskMode bool `json:"ask_mode"`
	}
	return ok && (json.Unmarshal(raw, &cfg) != nil || cfg.AskMode)
}

// projectTrust is the answer `gaia trust` saved for folder, or "".
func projectTrust(p hostProbe, folder string) string {
	raw, err := os.ReadFile(filepath.Join(filepath.Dir(configPath(p)), "project_trust.json"))
	entries := map[string]struct {
		Decision string `json:"decision"`
	}{}
	if err != nil || json.Unmarshal(raw, &entries) != nil {
		return ""
	}
	for key, entry := range entries {
		// The saved key is already resolved: following a link made there since
		// would move the trust to another folder.
		if sameFolder(filepath.Clean(key), folder) {
			return entry.Decision
		}
	}
	return ""
}

// projectOf is the project folder is in, looking up to the home folder, or
// folder itself.
func projectOf(folder string) string {
	home, _ := os.UserHomeDir()
	home = canonicalFolder(home)
	for at := folder; at != filepath.Dir(at) && !sameFolder(at, home); at = filepath.Dir(at) {
		if isProject(at) {
			return at
		}
	}
	return folder
}

func isProject(folder string) bool {
	for _, name := range projectMarkers {
		if _, err := os.Lstat(filepath.Join(folder, name)); err == nil {
			return true
		}
	}
	return false
}
