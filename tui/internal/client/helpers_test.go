// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"os"
	"path/filepath"
	"slices"
	"testing"
)

func TestBundledHelpersUseOnlyTheTerminalInstall(t *testing.T) {
	for _, layout := range []struct{ terminal, core string }{
		{"gaia-cli.exe", "gaia.exe"},
		{"bin/gaia-cli", "lib/gaia/gaia"},
		{"bin/gaia-cli", "core/gaia"},
	} {
		t.Run(layout.core, func(t *testing.T) {
			root := filepath.Join(t.TempDir(), "GAIA install")
			terminal, core := filepath.Join(root, layout.terminal), filepath.Join(root, layout.core)
			for _, file := range []string{terminal, core} {
				if err := os.MkdirAll(filepath.Dir(file), 0755); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(file, nil, 0755); err != nil {
					t.Fatal(err)
				}
			}
			env := []string{"PATH=" + root, "GAIA_MAIL_PYTHON=explicit", "GAIA_DATA_PYTHON="}
			if got := withBundledHelpers(env, terminal); !slices.Equal(got, env) {
				t.Fatalf("accepted a standalone shim as the frozen core: %v", got)
			}
			if err := os.Mkdir(filepath.Join(filepath.Dir(core), "_internal"), 0755); err != nil {
				t.Fatal(err)
			}
			target, err := filepath.EvalSymlinks(core)
			if err != nil {
				t.Fatal(err)
			}
			want := append(slices.Clone(env), "GAIA_MEDIA_PYTHON="+target, "GAIA_SKILL_PYTHON="+target, "GAIA_COMPUTER_USE_CLI="+target)
			if got := withBundledHelpers(env, terminal); !slices.Equal(got, want) {
				t.Fatalf("helper env %v, want %v", got, want)
			}
			custom := []string{"GAIA_COMPUTER_USE_CLI=explicit"}
			got := withBundledHelpers(custom, terminal)
			if !slices.Contains(got, custom[0]) || slices.Contains(got, "GAIA_COMPUTER_USE_CLI="+target) {
				t.Fatalf("overrode configured computer-use CLI: %v", got)
			}
		})
	}
}
