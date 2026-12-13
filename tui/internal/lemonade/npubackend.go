// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"fmt"
	"strings"
)

// npuBackendStatus is recipes.flm.backends.npu from /system-info.
type npuBackendStatus struct {
	State      string `json:"state"`
	Version    string `json:"version"`
	Message    string `json:"message"`
	ReleaseURL string `json:"release_url"`
}

// backendFixable mirrors _BACKEND_FIXABLE_STATES in lemonade_client.py.
var backendFixable = map[string]bool{
	"installable":      true,
	"update_required":  true,
	"update_available": true,
}

func (c *Client) npuBackend(ctx context.Context) (npuBackendStatus, error) {
	var info struct {
		Recipes struct {
			FLM struct {
				Backends struct {
					NPU npuBackendStatus `json:"npu"`
				} `json:"backends"`
			} `json:"flm"`
		} `json:"recipes"`
	}
	if err := c.request(ctx, "GET", "/system-info", nil, &info); err != nil {
		return npuBackendStatus{}, err
	}
	return info.Recipes.FLM.Backends.NPU, nil
}

// installNPUBackend installs or updates Lemonade's FLM backend. Lemonade can
// report success yet keep an older FLM, which lists no FLM model, so one
// still short of installed is installed once more with force.
func (c *Client) installNPUBackend(ctx context.Context) error {
	body := map[string]any{"recipe": "flm", "backend": "npu"}
	if err := c.request(ctx, "POST", "/install", body, nil); err != nil {
		return err
	}
	status, err := c.npuBackend(ctx)
	if err != nil {
		return err
	}
	if backendFixable[status.State] {
		body["force"] = true
		if err := c.request(ctx, "POST", "/install", body, nil); err != nil {
			return err
		}
		if status, err = c.npuBackend(ctx); err != nil {
			return err
		}
	}
	if status.State != "installed" {
		return fmt.Errorf("%s", npuRuntimeNotReady(status))
	}
	return nil
}

// npuRuntimeNotReady mirrors npu_runtime_not_ready in lemonade_client.py.
func npuRuntimeNotReady(s npuBackendStatus) string {
	runtime := "FastFlowLM"
	if v := strings.TrimSpace(s.Version); v != "" {
		runtime += " " + v
	}
	state := s.State
	if state == "" {
		state = "not reported"
	}
	said := state
	if detail := strings.TrimRight(strings.TrimSpace(s.Message), "."); detail != "" {
		said += ": " + detail
	}
	todo := "Restart Lemonade and try again"
	if backendFixable[s.State] {
		todo = "GAIA couldn't update it to the release Lemonade needs"
		if r := strings.TrimSpace(s.ReleaseURL); r != "" {
			todo += " (" + r + ")"
		}
		todo += ". Check that this PC can reach github.com, then try again"
	}
	return fmt.Sprintf("Lemonade's NPU runtime (%s) isn't ready (%s). %s; if it still fails, "+
		"Lemonade's log names the reason, and https://amd-gaia.ai/docs/guides/npu has the setup steps.",
		runtime, said, todo)
}
