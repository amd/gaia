// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// Only trust the core packaged with this terminal. Looking for "gaia" in
// the workspace or on PATH could find a different install or a CLI shim.
func withBundledHelpers(env []string, self string) []string {
	if !filepath.IsAbs(self) {
		return env
	}
	resolved, err := filepath.EvalSymlinks(self)
	if err != nil {
		return env
	}
	dir := filepath.Dir(resolved)
	var cores []string
	switch strings.ToLower(filepath.Base(resolved)) {
	case "gaia-cli.exe":
		cores = []string{filepath.Join(dir, "gaia.exe")}
	case "gaia-cli":
		if filepath.Base(dir) != "bin" {
			return env
		}
		// The Linux and Mac packages, then install.sh (~/.gaia/bin beside ~/.gaia/core).
		cores = []string{
			filepath.Join(filepath.Dir(dir), "lib", "gaia", "gaia"),
			filepath.Join(filepath.Dir(dir), "core", "gaia"),
		}
	default:
		return env
	}
	i := slices.IndexFunc(cores, isFrozenCore)
	if i < 0 {
		return env
	}
	core := cores[i]
	for _, key := range []string{"GAIA_DATA_PYTHON", "GAIA_MAIL_PYTHON", "GAIA_MEDIA_PYTHON", "GAIA_SKILL_PYTHON", "GAIA_COMPUTER_USE_CLI"} {
		configured := false
		for _, item := range env {
			name, _, _ := strings.Cut(item, "=")
			if strings.EqualFold(name, key) {
				configured = true
				break
			}
		}
		if !configured {
			env = append(env, key+"="+core)
		}
	}
	return env
}

func isFrozenCore(core string) bool {
	file, err := os.Lstat(core)
	if err != nil || !file.Mode().IsRegular() {
		return false
	}
	bundle, err := os.Lstat(filepath.Join(filepath.Dir(core), "_internal"))
	return err == nil && bundle.IsDir()
}
