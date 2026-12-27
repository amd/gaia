// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestNoFolderIsTrustedUnlessTheConfigSaysSo(t *testing.T) {
	dir := t.TempDir()
	folder := t.TempDir()
	for name, body := range map[string]string{
		"missing":    "",
		"empty":      `{}`,
		"corrupt":    `{not json`,
		"wrong-type": `{"workspace_folders":"` + filepath.ToSlash(folder) + `"}`,
		"others":     `{"workspace_folders":["/somewhere/else"]}`,
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(dir, name+".json")
			if body != "" {
				if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			if readWorkspaceFolders(probeWith(path)).WorkspaceTrusted(folder) {
				t.Errorf("%s must not read as trust", name)
			}
		})
	}
}

func TestTrustingAFolderRoundTripsAndKeepsOtherKeys(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv(configFileEnv, path)
	if err := os.WriteFile(path, []byte(`{"profile":"npu","full_access":false}`), 0o600); err != nil {
		t.Fatal(err)
	}
	folder := t.TempDir()
	other := t.TempDir()

	for _, f := range []string{folder, other, folder} {
		if _, err := SetWorkspaceTrust(f, true); err != nil {
			t.Fatalf("trust %s: %v", f, err)
		}
	}
	got := ReadWorkspaceFolders()
	if !got.WorkspaceTrusted(folder) || !got.WorkspaceTrusted(other) {
		t.Fatalf("both folders should be trusted, got %v", got.Folders)
	}
	if len(got.Folders) != 2 {
		t.Errorf("trusting a folder twice keeps one entry, got %v", got.Folders)
	}

	if _, err := SetWorkspaceTrust(folder, false); err != nil {
		t.Fatal(err)
	}
	got = ReadWorkspaceFolders()
	if got.WorkspaceTrusted(folder) || !got.WorkspaceTrusted(other) {
		t.Errorf("only %s should stay trusted, got %v", other, got.Folders)
	}

	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc["profile"] != "npu" || doc["full_access"] != false {
		t.Errorf("a write from the TUI must not drop Python's keys: %v", doc)
	}
}

func TestALinkedFolderIsTheFolderItPointsAt(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv(configFileEnv, path)
	target := t.TempDir()
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(target, link); err != nil {
		t.Skipf("cannot make a symlink here: %v", err)
	}
	if _, err := SetWorkspaceTrust(link, true); err != nil {
		t.Fatal(err)
	}
	if !ReadWorkspaceFolders().WorkspaceTrusted(target) {
		t.Error("trusting a link trusts the folder it points at")
	}
}

func TestAHomeFolderOrADriveRootIsTooBroad(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("no home folder here")
	}
	if !TooBroadForWorkspace(home) {
		t.Error("the home folder must be too broad")
	}
	root := filepath.VolumeName(home) + string(filepath.Separator)
	if !TooBroadForWorkspace(root) {
		t.Error("a drive root must be too broad")
	}
	if TooBroadForWorkspace(t.TempDir()) {
		t.Error("a project-sized folder is not too broad")
	}
}
