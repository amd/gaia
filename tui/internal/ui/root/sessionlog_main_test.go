// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// TestMain points the session log at a temp dir: transport diagnostics are
// always written there, and a test run must not append to the developer's own
// ~/.gaia/logs/gaia-tui.log.
func TestMain(m *testing.M) {
	dir, err := os.MkdirTemp("", "gaia-tui-log-")
	if err != nil {
		panic(err)
	}
	os.Setenv(control.EnvHome, dir)
	// Nor read, or rewrite, the developer's own config.json.
	os.Setenv("GAIA_CONFIG_FILE", filepath.Join(dir, "config.json"))
	// Automatic features follow this PC's RAM; pin it so a test that saves no
	// mode runs Full on every machine.
	os.Setenv("GAIA_HARNESS_RAM_GB", "64")
	// The agent programs these tests name are fakes that print no --help.
	client.StubGaiacppFlagsForTest()
	// Nor register a text-only twin on the developer's real Lemonade.
	preflight.StubTextTwinForTest(func(_ context.Context, _, model string) error {
		if _, twin := catalog.TextTwinRegistration(model); !twin {
			return nil
		}
		return errors.New("test: no Lemonade")
	})
	// Nor read this PC's saved computer-use level; the tests of the offer set their own.
	offerComputerUse = func(modelsetup.ComputerUseStep, string) (bool, string) { return false, "" }
	code := m.Run()
	control.CloseLog()
	os.RemoveAll(dir)
	os.Exit(code)
}
