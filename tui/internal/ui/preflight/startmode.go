// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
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

	// A prompt covers these folders and sources, even if the same short
	// description would also fit a different set of instructions or servers.
	start                  string
	startInfo, projectInfo os.FileInfo
	sources                []projectSource
}

// Notice a server list edited while the question is up without reading its contents.
type projectSource struct {
	path     string
	size     int64
	modified time.Time
}

// ErrProjectChanged means the question no longer describes the current project.
var ErrProjectChanged = errors.New("the project changed while you were deciding")

func (p UntrustedProject) matches(other UntrustedProject) bool {
	return sameFolder(p.start, other.start) && sameFolder(p.Folder, other.Folder) &&
		os.SameFile(p.startInfo, other.startInfo) && os.SameFile(p.projectInfo, other.projectInfo) &&
		slices.Equal(p.sources, other.sources)
}

// ReadStartMode decides how a new session in folder starts. Anything that can't
// be read means ask.
func ReadStartMode(folder string) StartMode {
	p := realHostProbe()
	if TooBroadForWorkspace(folder) || asksByDefault(p) {
		return StartMode{}
	}
	brings, err := inspectProject(folder)
	if err != nil {
		return StartMode{Note: "Saving files asks first. " + err.Error()}
	}
	decision, err := projectTrust(p, brings.Folder)
	if err != nil {
		return StartMode{Note: fmt.Sprintf("Saving files asks first: GAIA can't read which folders you trust in %s. "+
			"Fix that file, or delete it to forget every answer.", trustStore(configPath(p)))}
	}
	switch {
	case decision == "trusted" || (decision == "" && !brings.Instructions && !brings.ToolServers):
		return StartMode{AcceptEdits: true}
	case decision == "":
		return StartMode{AskTrust: &brings}
	}
	return StartMode{Note: "Saving files asks first here. If you trust this project and its instructions, type /trust."}
}

// AllowsEdits checks the saved yes still applies before changing the live mode.
// A different project starting in accept edits is not a match.
func (p UntrustedProject) AllowsEdits() bool {
	current, err := inspectProject(p.start)
	if err != nil || !p.matches(current) {
		return false
	}
	host := realHostProbe()
	if asksByDefault(host) {
		return false
	}
	decision, err := projectTrust(host, p.Folder)
	return err == nil && decision == "trusted"
}

// SaveProjectTrust checks a pending question again under the trust store lock.
// An explicit /trust has no pending question.
func SaveProjectTrust(folder string, trusted bool, shown *UntrustedProject) (UntrustedProject, error) {
	var current UntrustedProject
	if os.Getenv(agentChildEnv) != "" {
		return current, fmt.Errorf("only you can trust a folder, from a terminal you opened yourself")
	}
	config := configPath(realHostProbe())
	if config == "" {
		return current, fmt.Errorf("cannot locate ~/.gaia (no home directory)")
	}
	_, err := editDoc(trustStore(config), func(doc map[string]any) error {
		project, err := inspectProject(folder)
		if err != nil {
			return err
		}
		if shown != nil && !shown.matches(project) {
			return ErrProjectChanged
		}
		current = project
		for key := range doc {
			if sameFolder(filepath.Clean(key), project.Folder) {
				// A different session already answered while this prompt was up.
				if shown != nil {
					return ErrProjectChanged
				}
				delete(doc, key)
			}
		}
		key := project.Folder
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
	return current, err
}

// On Windows os.Stat can defer looking up the file ID until os.SameFile
// runs. Capture it from an open handle now, before the folder can be replaced
// while the question is on screen.
func folderIdentity(path string) (os.FileInfo, error) {
	folder, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	info, err := folder.Stat()
	return info, errors.Join(err, folder.Close())
}

// The native engine applies GAIA_PROJECT_ROOT to project guidance, but
// accept edits applies to the launch folder. One answer must cover both.
func inspectProject(folder string) (UntrustedProject, error) {
	var project UntrustedProject
	if TooBroadForWorkspace(folder) {
		return project, fmt.Errorf("start GAIA in a project folder instead of your home folder or a drive root")
	}
	start, err := filepath.EvalSymlinks(folder)
	if err != nil {
		return project, err
	}
	start, err = filepath.Abs(start)
	if err != nil {
		return project, err
	}
	project.start = start
	project.startInfo, err = folderIdentity(start)
	if err != nil || !project.startInfo.IsDir() {
		return project, fmt.Errorf("the launch folder is unavailable. Restart GAIA in an existing project folder")
	}
	project.Folder = projectOf(start)
	project.projectInfo, err = folderIdentity(project.Folder)
	if err != nil || !project.projectInfo.IsDir() {
		return project, fmt.Errorf("the project folder is unavailable. Restart GAIA in an existing project folder")
	}
	if selected := strings.TrimSpace(os.Getenv("GAIA_PROJECT_ROOT")); selected != "" {
		root, info, err := explicitProjectRoot(start, selected)
		if err != nil || !info.IsDir() {
			return project, fmt.Errorf("GAIA_PROJECT_ROOT must point to an existing folder. Correct it or unset it and restart GAIA")
		}
		if !sameFolder(root, project.Folder) || !os.SameFile(info, project.projectInfo) {
			return project, fmt.Errorf("GAIA_PROJECT_ROOT selects a different project. Restart GAIA in that project or unset GAIA_PROJECT_ROOT and restart here")
		}
	}
	for _, group := range []struct {
		dir     string
		names   []string
		present *bool
	}{
		{project.Folder, guidance, &project.Instructions},
		{project.Folder, toolServers, &project.ToolServers},
		{start, toolServers, &project.ToolServers},
	} {
		for _, name := range group.names {
			path := filepath.Join(group.dir, name)
			if info, err := os.Lstat(path); err == nil {
				*group.present = true
				project.sources = append(project.sources, projectSource{path, info.Size(), info.ModTime()})
			} else if !os.IsNotExist(err) {
				return project, err
			}
		}
	}
	return project, nil
}

// Resolve relative paths from the session folder, as SkillLibrary::projectRoot does.
func explicitProjectRoot(start, selected string) (string, os.FileInfo, error) {
	selected = filepath.FromSlash(selected)
	if selected == "~" || strings.HasPrefix(selected, "~"+string(os.PathSeparator)) {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", nil, err
		}
		selected = home + selected[1:]
	}
	if !filepath.IsAbs(selected) {
		// Resolve links before "..", which filepath.Join would otherwise clean.
		selected = start + string(os.PathSeparator) + selected
	}
	root, err := filepath.EvalSymlinks(selected)
	if err != nil {
		return "", nil, err
	}
	info, err := os.Stat(root)
	return root, info, err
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
