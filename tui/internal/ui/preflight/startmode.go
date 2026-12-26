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
	// guidance is a project's own instructions and skills for an agent, which the
	// agent loads only from a trusted folder, whatever the permission mode.
	guidance = []string{"CLAUDE.md", "AGENTS.md", ".claude"}
	// toolServers starts programs of the project's choosing once it is trusted
	// (_local_config_allowed in src/gaia/mcp/client/config.py).
	toolServers = []string{"mcp_servers.json"}
)

// agentChildEnv marks a process an agent's tool started
// (src/gaia/skills/human_only.py).
const agentChildEnv = "GAIA_AGENT_CHILD"

// StartMode is how a new session in a folder starts.
type StartMode struct {
	// AcceptEdits is false for ask.
	AcceptEdits bool
	// Note says why it asks, where the person can change that from here.
	Note string
	// AskTrust is the project to ask the person about, nil when there is
	// nothing to ask or an answer is saved.
	AskTrust *UntrustedProject
}

// UntrustedProject is a project that brings something only trust lets GAIA use.
type UntrustedProject struct {
	Folder       string
	Instructions bool
	ToolServers  bool
}

// ReadStartMode decides how a new session in folder starts. Anything that can't
// be read means ask.
func ReadStartMode(folder string) StartMode {
	p := realHostProbe()
	if TooBroadForWorkspace(folder) || asksByDefault(p) {
		return StartMode{}
	}
	start := canonicalFolder(folder)
	project := projectOf(start)
	decision, err := projectTrust(p, project)
	if err != nil {
		return StartMode{Note: fmt.Sprintf("Saving files asks first: GAIA can't read which folders you trust in %s. "+
			"Fix that file, or delete it to forget every answer.", trustStore(configPath(p)))}
	}
	brings := UntrustedProject{
		Folder: project, Instructions: hasAny(project, guidance), ToolServers: hasToolServers(start, project),
	}
	switch {
	case decision == "trusted" || (decision == "" && !brings.Instructions && !brings.ToolServers):
		return StartMode{AcceptEdits: true}
	case decision == "":
		return StartMode{AskTrust: &brings}
	}
	return StartMode{Note: "Saving files asks first here. If you trust this project and its instructions, type /trust."}
}

// SaveProjectTrust saves whether the person trusts the project folder is in,
// exactly as `gaia trust add` and `gaia trust decline` do, and returns that
// project's folder.
func SaveProjectTrust(folder string, trusted bool) (string, error) {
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
		decision := "declined"
		if trusted {
			decision = "trusted"
		}
		doc[key] = map[string]string{
			"decision": decision, "at": time.Now().UTC().Format("2006-01-02T15:04:05+00:00"),
		}
		return nil
	})
	return project, err
}

// HasToolServers reports whether trusting folder's project lets GAIA start tool
// servers the project itself names.
func HasToolServers(folder string) bool {
	start := canonicalFolder(folder)
	return hasToolServers(start, projectOf(start))
}

// hasToolServers looks where GAIA reads the file: in the folder it starts in,
// which is the project's own folder or one below it.
func hasToolServers(start, project string) bool {
	return hasAny(start, toolServers) || hasAny(project, toolServers)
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
