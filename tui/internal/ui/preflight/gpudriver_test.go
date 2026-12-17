// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/ui/status"
)

func flaggedDriver(gaiaServer, workaround, inEffect bool) *gaiainit.GPUDriver {
	return &gaiainit.GPUDriver{
		GPU:     &gaiainit.GPU{Name: "AMD Radeon(TM) 8060S Graphics", DriverVersion: "32.0.12078.30", OS: "windows"},
		Summary: "known-bad driver",
		Problem: &gaiainit.DriverProblem{
			ID:                "coopmat-crash",
			Symptom:           "Local models crash on their first reply.",
			KnownGoodDriver:   "32.0.31041.1004",
			CoopmatWorkaround: workaround,
			DownloadURL:       "https://www.amd.com/en/support/download/drivers.html",
		},
		GAIAServer:         gaiaServer,
		WorkaroundInEffect: inEffect,
	}
}

func TestGPUDriverRowStates(t *testing.T) {
	cases := []struct {
		name     string
		driver   *gaiainit.GPUDriver
		wantRow  bool
		state    State
		fix      FixKind
		line     string
		inAction string
	}{
		{name: "older gaia: no report", driver: nil},
		{name: "no known problem (Linux)", driver: &gaiainit.GPUDriver{Summary: "ok", GAIAServer: true}},
		{
			name: "flagged, GAIA's server", driver: flaggedDriver(true, true, false), wantRow: true,
			state: StateUnknown, fix: FixSafeGPUMode,
			line:     "AMD Radeon(TM) 8060S Graphics driver 32.0.12078.30 is known to crash local models",
			inAction: "Update the AMD graphics driver to 32.0.31041.1004 or newer. Until then, press f to use safe GPU mode.",
		},
		{
			name: "flagged, user's own server", driver: flaggedDriver(false, true, false), wantRow: true,
			state: StateUnknown, fix: FixNone,
			line:     "AMD Radeon(TM) 8060S Graphics driver 32.0.12078.30 is known to crash local models",
			inAction: "Update the AMD graphics driver to 32.0.31041.1004 or newer.",
		},
		{
			name: "flagged, no workaround", driver: flaggedDriver(true, false, false), wantRow: true,
			state: StateUnknown, fix: FixNone,
			inAction: "Update the AMD graphics driver to 32.0.31041.1004 or newer.",
		},
		{
			name: "workaround in effect", driver: flaggedDriver(true, true, true), wantRow: true,
			state: StateOK, fix: FixNone, line: safeGPUModeNote,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			row, ok := gpuDriverRow(tc.driver)
			if ok != tc.wantRow {
				t.Fatalf("row shown = %v, want %v", ok, tc.wantRow)
			}
			if !ok {
				return
			}
			if row.State != tc.state || row.Fix != tc.fix {
				t.Errorf("state %s fix %v, want %s %v", row.State.Word(), row.Fix, tc.state.Word(), tc.fix)
			}
			if tc.line != "" && row.Line != tc.line {
				t.Errorf("line = %q, want %q", row.Line, tc.line)
			}
			if tc.inAction != "" && row.Remedy.Action != tc.inAction {
				t.Errorf("action = %q, want %q", row.Remedy.Action, tc.inAction)
			}
			if row.State != StateOK {
				if row.Remedy.Where != "https://www.amd.com/en/support/download/drivers.html" {
					t.Errorf("where = %q, want the driver download page", row.Remedy.Where)
				}
				if row.Disposition != status.DispositionNotify || !row.Optional {
					t.Error("a driver warning must not block or halt the launch")
				}
			}
			// Never a command for the user to type.
			if row.Remedy.Command != "" || row.Remedy.PowerShell != "" {
				t.Errorf("remedy carries a command: %+v", row.Remedy)
			}
			for _, text := range []string{row.Line, row.Detail, row.Remedy.Action} {
				if strings.Contains(text, "gaia ") || strings.Contains(text, "--") {
					t.Errorf("user-facing text names a CLI: %q", text)
				}
			}
			rep := Report{Rows: []Row{{Key: KeyModel, State: StateOK}, row}}
			if rep.Blocked() || rep.HasHalt() {
				t.Error("a driver warning blocked the launch")
			}
		})
	}
}

// argvStub is a `gaia` that records its arguments and exits with code.
func argvStub(t *testing.T, code int) (bin, argsFile string) {
	t.Helper()
	dir := t.TempDir()
	argsFile = filepath.Join(dir, "args.txt")
	if runtime.GOOS == "windows" {
		bin = filepath.Join(dir, "gaia-stub.bat")
		script := fmt.Sprintf("@echo off\r\necho %%*> \"%s\"\r\necho restarting\r\nexit /b %d\r\n", argsFile, code)
		if err := os.WriteFile(bin, []byte(script), 0o755); err != nil {
			t.Fatal(err)
		}
		return bin, argsFile
	}
	bin = filepath.Join(dir, "gaia-stub.sh")
	script := fmt.Sprintf("#!/bin/sh\necho \"$*\" > '%s'\necho restarting\nexit %d\n", argsFile, code)
	if err := os.WriteFile(bin, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	return bin, argsFile
}

func TestSafeGPUModeFixRunsTheRecoveryCommand(t *testing.T) {
	for _, code := range []int{0, 1} {
		bin, argsFile := argvStub(t, code)
		stubGaiaInit(t, func() (string, error) { return bin, nil })

		res := localRunner{}.Fix(context.Background(), localCfg(), FixSafeGPUMode, nil)

		got, err := os.ReadFile(argsFile)
		if err != nil {
			t.Fatalf("exit %d: the recovery command never ran: %v", code, err)
		}
		if want := "init --server-only --yes --vulkan-coopmat auto"; strings.TrimSpace(string(got)) != want {
			t.Errorf("argv = %q, want %q", strings.TrimSpace(string(got)), want)
		}
		if code == 0 && (!res.OK() || res.Note == "") {
			t.Errorf("a clean run did not succeed: %+v", res)
		}
		if code != 0 {
			if res.OK() {
				t.Error("a failed recovery reported success")
			}
			if res.Diagnosis.Command != "" || strings.Contains(res.Diagnosis.Remedy, "gaia ") {
				t.Errorf("failure tells the user to run a command: %+v", res.Diagnosis)
			}
		}
	}
}

func TestSafeGPUModeWithoutTheCLIFailsLoudly(t *testing.T) {
	stubGaiaInit(t, func() (string, error) { return "", gaiainit.ErrNoCLI })
	res := localRunner{}.Fix(context.Background(), localCfg(), FixSafeGPUMode, nil)
	if !errors.Is(res.Err, gaiainit.ErrNoCLI) {
		t.Errorf("err = %v, want ErrNoCLI", res.Err)
	}
}

func TestTheModelRowCarriesTheDriverWarningIntoTheReport(t *testing.T) {
	body := `{"ready": true, "stage": null, "reasons": [], "models": [], "gpu_driver": ` +
		`{"gpu": {"name": "AMD Radeon(TM) 8060S Graphics", "driver_version": "32.0.12078.30"}, "summary": "s", ` +
		`"problem": {"id": "x", "symptom": "crash", "known_good_driver": "32.0.31041.1004", "coopmat_workaround": true, ` +
		`"download_url": "https://www.amd.com/en/support/download/drivers.html"}, "gaia_server": true, "workaround_in_effect": false}}`
	stubGaiaInit(t, func() (string, error) { return jsonStub(t, 0, body), nil })

	_, _, _, st := localRunner{}.verifyModelsStatus(context.Background(), localCfg())
	row, ok := gpuDriverRow(st.GPUDriver)
	if !ok || row.Fix != FixSafeGPUMode {
		t.Fatalf("the check's gpu_driver did not reach a row: %+v (%v)", row, ok)
	}
}

func TestPressingFOnTheDriverRowUsesSafeGPUMode(t *testing.T) {
	row, _ := gpuDriverRow(flaggedDriver(true, true, false))
	row.Label = gpuDriverRowLabel
	rep := Report{AgentID: "gaia", AgentName: "GAIA", Rows: []Row{
		{Key: KeyBinary, Label: "GAIA agent", State: StateOK, Line: "ok"},
		{Key: KeyModel, Label: modelRowLabel, State: StateOK, Line: "ok"},
		row,
	}}
	m, fixes := settledOn(t, rep, 120, 40)
	if m.FocusKey() != KeyGPUDriver {
		t.Fatalf("focus = %q, want the driver row", m.FocusKey())
	}
	screen := plain(m)
	for _, want := range []string{"is known to crash local models", "use safe GPU mode"} {
		if !strings.Contains(oneLine(screen), want) {
			t.Errorf("screen lacks %q:\n%s", want, screen)
		}
	}
	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("f")})
	if !updated.(Model).Busy() || cmd == nil {
		t.Fatal("f did nothing on the driver row")
	}
	runBatch(cmd)
	if len(*fixes) != 1 || (*fixes)[0] != FixSafeGPUMode {
		t.Errorf("fixes = %v, want [FixSafeGPUMode]", *fixes)
	}
}
