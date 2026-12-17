// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

// A graphics driver known to crash local models on their first reply. A
// warning, never a blocker: the user may continue, and the row offers the
// one recovery GAIA can apply itself.

import (
	"context"

	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/ui/status"
)

const gpuDriverRowLabel = "GPU driver"

// safeGPUModeNote is the quiet line while the workaround runs.
const safeGPUModeNote = "GAIA is using a slower, safe GPU mode until the AMD graphics driver is updated"

// safeGPUMode is the recovery the row's fix runs. A var so tests spawn nothing.
var safeGPUMode = gaiainit.SafeGPUMode

// gpuDriverRow is the row for what setup found about the graphics driver, and
// false when there is nothing to say: no report, or no known problem.
func gpuDriverRow(d *gaiainit.GPUDriver) (Row, bool) {
	if d == nil || d.Problem == nil {
		return Row{}, false
	}
	row := Row{Key: KeyGPUDriver, Label: gpuDriverRowLabel}
	if d.WorkaroundInEffect {
		row.State = StateOK
		row.Line = safeGPUModeNote
		return row, true
	}
	name, version := "This graphics", ""
	if d.GPU != nil {
		if d.GPU.Name != "" {
			name = d.GPU.Name
		}
		version = d.GPU.DriverVersion
	}
	row.State = StateUnknown
	row.Disposition = status.DispositionNotify
	row.Optional = true
	row.Line = name + " driver"
	if version != "" {
		row.Line += " " + version
	}
	row.Line += " is known to crash local models"
	row.Detail = d.Problem.Symptom
	action := "Update the AMD graphics driver"
	if good := d.Problem.KnownGoodDriver; good != "" {
		action += " to " + good + " or newer"
	}
	action += "."
	if d.GAIAServer && d.Problem.CoopmatWorkaround {
		row.Fix = FixSafeGPUMode
		action += " Until then, press f to use safe GPU mode."
	}
	row.Remedy = Remedy{Action: action, Where: d.Problem.DownloadURL}
	row.Raw = d.Summary
	return row, true
}

// useSafeGPUMode restarts GAIA's model server in safe GPU mode; the screen
// re-checks after it.
func useSafeGPUMode(ctx context.Context) FixResult {
	out, err := safeGPUMode(ctx)
	log := lastLines(out, maxSetupLog)
	if err != nil {
		return FixResult{Err: err, Log: log, Diagnosis: Diagnosis{
			Cause:  "GAIA could not switch to safe GPU mode: " + err.Error() + ".",
			Remedy: "Press f to retry, or update the AMD graphics driver.",
		}}
	}
	return FixResult{Note: "GAIA now uses safe GPU mode.", Log: log}
}
