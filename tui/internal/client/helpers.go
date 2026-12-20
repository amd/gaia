// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"os"
	"path/filepath"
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
	var core string
	switch strings.ToLower(filepath.Base(resolved)) {
	case "gaia-cli.exe":
		core = filepath.Join(dir, "gaia.exe")
	case "gaia-cli":
		if filepath.Base(dir) != "bin" {
			return env
		}
		core = filepath.Join(filepath.Dir(dir), "lib", "gaia", "gaia")
	default:
		return env
	}
	file, err := os.Lstat(core)
	if err != nil || !file.Mode().IsRegular() {
		return env
	}
	bundle, err := os.Lstat(filepath.Join(filepath.Dir(core), "_internal"))
	if err != nil || !bundle.IsDir() {
		return env
	}
	for _, key := range []string{"GAIA_DATA_PYTHON", "GAIA_MAIL_PYTHON", "GAIA_MEDIA_PYTHON", "GAIA_SKILL_PYTHON"} {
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
