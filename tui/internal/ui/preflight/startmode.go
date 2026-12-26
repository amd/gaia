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
// edits. Anything that can't be read means ask; untrusted says the only reason
// is a project folder the person hasn't trusted.
func ReadStartMode(folder string) (acceptEdits, untrusted bool) {
	p := realHostProbe()
	if TooBroadForWorkspace(folder) || asksByDefault(p) {
		return false, false
	}
	project := projectOf(canonicalFolder(folder))
	decision := projectTrust(p, project)
	if decision == "declined" || (decision != "trusted" && hasOthersFiles(project)) {
		return false, true
	}
	return true, false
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
	project := projectOf(canonicalFolder(folder))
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

// projectTrust is the answer `gaia trust` saved for folder, or "".
func projectTrust(p hostProbe, folder string) string {
	raw, err := os.ReadFile(trustStore(configPath(p)))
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

// projectOf is the folder a trust answer for folder is saved under, by the rule
// of `gaia trust add` (resolve_project_folder in src/gaia/project_trust.py): the
// nearest repository below the home folder, else folder itself.
// tests/fixtures/project_folder_cases.json pins the two together.
func projectOf(folder string) string {
	home, _ := os.UserHomeDir()
	home = canonicalFolder(home)
	for at := folder; at != filepath.Dir(at) && !sameFolder(at, home); at = filepath.Dir(at) {
		if isRepository(at) {
			return at
		}
	}
	return folder
}

// hasOthersFiles reports a project somebody else may have written: a
// repository, guidance for an agent, or a git worktree, whose .git is a file.
func hasOthersFiles(project string) bool {
	return isRepository(project) || hasAny(project, guidance) || hasAny(project, versionControl)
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
