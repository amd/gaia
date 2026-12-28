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
	"time"
)

// versionControl folders and projectManifests files make a folder a repository,
// as in isCodeRepository in cpp/src/skill_library.cpp.
var (
	versionControl   = []string{".git", ".hg", ".svn"}
	projectManifests = []string{
		"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
		"package.json", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
		"CMakeLists.txt", "Makefile", "Gemfile", "composer.json",
	}
	// guidance is what the agent reads only from a trusted folder.
	guidance = []string{"CLAUDE.md", "AGENTS.md", ".claude"}
)

// agentChildEnv marks a process an agent's tool started
// (src/gaia/skills/human_only.py).
const agentChildEnv = "GAIA_AGENT_CHILD"

// ReadStartMode decides whether a new session in folder starts in accept
// edits. Anything that can't be read means ask; note says why, where the person
// can change it from here.
func ReadStartMode(folder string) (acceptEdits bool, note string) {
	p := realHostProbe()
	if TooBroadForWorkspace(folder) || asksByDefault(p) {
		return false, ""
	}
	project, needsTrust := projectOf(canonicalFolder(folder))
	decision, err := projectTrust(p, project)
	if err != nil {
		return false, fmt.Sprintf("Saving files asks first: GAIA can't read which folders you trust in %s. "+
			"Fix that file, or delete it to forget every answer.", trustStore(configPath(p)))
	}
	if decision == "trusted" || (decision == "" && !needsTrust) {
		return true, ""
	}
	return false, "Saving files asks first here. If you trust this project and its instructions, type /trust."
}

// TrustProject saves that the person trusts the project folder is in, exactly
// as `gaia trust add` does, and returns that project's folder.
func TrustProject(folder string) (string, error) {
	if os.Getenv(agentChildEnv) != "" {
		return "", fmt.Errorf("only you can trust a folder, from a terminal you opened yourself")
	}
	if TooBroadForWorkspace(folder) {
		return "", fmt.Errorf("%s is your home folder or a drive root; start GAIA in a project folder instead", folder)
	}
	config := configPath(realHostProbe())
	if config == "" {
		return "", fmt.Errorf("cannot locate ~/.gaia (no home directory)")
	}
	project, _ := projectOf(canonicalFolder(folder))
	_, err := editDoc(trustStore(config), func(doc map[string]any) error {
		for key := range doc {
			if sameFolder(filepath.Clean(key), project) {
				delete(doc, key)
			}
		}
		key := project
		if runtime.GOOS == "windows" {
			key = strings.ToLower(key) // how Python's folder_key looks it up
		}
		doc[key] = map[string]string{
			"decision": "trusted", "at": time.Now().UTC().Format("2006-01-02T15:04:05+00:00"),
		}
		return nil
	})
	return project, err
}

func trustStore(config string) string {
	return filepath.Join(filepath.Dir(config), "project_trust.json")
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

// projectTrust is the answer saved for folder, "" when there is none. A damaged
// store may hide a refusal, so it is an error; a damaged entry is a refusal of
// its own folder only.
func projectTrust(p hostProbe, folder string) (string, error) {
	raw, err := os.ReadFile(trustStore(configPath(p)))
	if os.IsNotExist(err) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	var entries map[string]json.RawMessage
	if err := json.Unmarshal(raw, &entries); err != nil {
		return "", err
	}
	if entries == nil {
		return "", fmt.Errorf("not a JSON object")
	}
	for key, entry := range entries {
		// The saved key is already resolved: following a link made there since
		// would move the trust to another folder.
		if sameFolder(filepath.Clean(key), folder) {
			var saved struct {
				Decision string `json:"decision"`
			}
			if json.Unmarshal(entry, &saved) == nil && saved.Decision == "trusted" {
				return "trusted", nil
			}
			return "declined", nil
		}
	}
	return "", nil
}

// projectOf is the folder a trust answer for folder is saved under, by the rule
// of `gaia trust add` (resolve_project_folder in src/gaia/project_trust.py): the
// nearest repository below the home folder, else folder itself.
// tests/fixtures/project_folder_cases.json pins the two together.
func projectOf(folder string) (project string, needsTrust bool) {
	home, _ := os.UserHomeDir()
	home = canonicalFolder(home)
	// A worktree's .git file does not change the folder gaia trust add
	// saves. Its subfolders still contain someone else's project files.
	worktree := false
	for at := folder; at != filepath.Dir(at) && !sameFolder(at, home); at = filepath.Dir(at) {
		if isRepository(at) {
			return at, true
		}
		if info, err := os.Lstat(filepath.Join(at, ".git")); err == nil && !info.IsDir() {
			worktree = true
		}
	}
	return folder, worktree || hasAny(folder, guidance) || hasAny(folder, versionControl)
}

func isRepository(folder string) bool {
	for _, name := range versionControl {
		if info, err := os.Stat(filepath.Join(folder, name)); err == nil && info.IsDir() {
			return true
		}
	}
	for _, name := range projectManifests {
		if info, err := os.Stat(filepath.Join(folder, name)); err == nil && info.Mode().IsRegular() {
			return true
		}
	}
	return false
}

func hasAny(folder string, names []string) bool {
	for _, name := range names {
		if _, err := os.Lstat(filepath.Join(folder, name)); err == nil {
			return true
		}
	}
	return false
}
