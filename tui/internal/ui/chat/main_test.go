// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/computeruse"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/setupapi/setupapitest"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// TestMain keeps the package off the developer's own GAIA home and logs: a fake
// Lemonade on loopback would otherwise be taken for GAIA's server and its
// requests followed to the real one.
func TestMain(m *testing.M) {
	if os.Getenv("GAIA_TEST_SKILL_LINK_CLI") == "1" {
		os.Exit(skillLinkCLI(os.Args[1:]))
	}
	home, err := os.MkdirTemp("", "gaia-chat-test-")
	if err != nil {
		panic(err)
	}
	os.Setenv("GAIA_HOME", home)
	// Pasting an image deletes old pastes under the home folder, wherever GAIA_HOME points.
	os.Setenv("HOME", home)        // os.UserHomeDir on POSIX
	os.Setenv("USERPROFILE", home) // os.UserHomeDir on Windows
	// Automatic features follow this PC's RAM; pin it so a test that saves no
	// mode runs Full on every machine.
	os.Setenv("GAIA_HARNESS_RAM_GB", "64")
	// The agent programs these tests name are fakes that print no --help.
	client.StubGaiacppFlagsForTest()
	// Diagnostics are always written to the session log; keep them off the
	// developer's own ~/.gaia/logs.
	os.Setenv(control.EnvHome, home)
	// The first screen's suggestions read installed skills; keep them off the
	// developer's own ~/.gaia/skills.
	skillsDir = func() string { return filepath.Join(home, "skills") }
	// A developer's own Local only must not change what these tests send.
	os.Setenv("GAIA_POLICY_FILE", home+"/policy.json")
	os.Setenv("LEMONADE_BASE_URL", "")
	// Nor attach to, or start, the developer's own daemon.
	os.Setenv(daemon.EnvHome, filepath.Join(home, "daemon"))
	daemon.StubDefaultStartForTest(func(context.Context) (*exec.Cmd, error) {
		return nil, errors.New("test: no daemon")
	})
	lemonade.StubEnsureEmbeddedForTest(func(context.Context) error {
		return errors.New("test: no daemon")
	})
	// The setup screens and the /gpu probe must never start a real daemon.
	newChatSetupAPI = func() setupapi.API {
		return &setupapitest.Fake{PlanErr: errors.New("test: no daemon"), GPUErr: errors.New("test: no daemon")}
	}
	newGPUProbeAPI = newChatSetupAPI
	// Tests run an answer's hold out for real; keep that wait off the clock.
	confirmAnswerHold = time.Millisecond
	// Nor register a text-only twin on the developer's real Lemonade.
	preflight.StubTextTwinForTest(func(_ context.Context, _, model string) error {
		if _, twin := catalog.TextTwinRegistration(model); !twin {
			return nil
		}
		return errors.New("test: no Lemonade")
	})
	// No test reads or writes the real saved computer-use level.
	computeruse.Saved = func() computeruse.Store { return &fakeLevelStore{} }
	code := m.Run()
	control.CloseLog()
	os.RemoveAll(home)
	os.Exit(code)
}
