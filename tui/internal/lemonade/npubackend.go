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

type localBackendInstall struct {
	Recipe  string `json:"recipe"`
	Backend string `json:"backend"`
	Force   bool   `json:"force,omitempty"`
}

// installNPUBackend installs or updates Lemonade's FLM backend. Lemonade can
// report success yet keep an older FLM, which lists no FLM model, so one
// still short of installed is installed once more with force.
func (c *Client) installNPUBackend(ctx context.Context) error {
	body := localBackendInstall{Recipe: "flm", Backend: "npu"}
	if err := c.request(ctx, "POST", "/install", body, nil); err != nil {
		return err
	}
	status, err := c.npuBackend(ctx)
	if err != nil {
		return err
	}
	if backendFixable[status.State] {
		body.Force = true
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

// preinstalledEngines mirrors PREINSTALLED_ENGINE_RECIPES in lemonade_client.py:
// engines Lemonade would install on a model's first load, after its download.
var preinstalledEngines = map[string]bool{"loom": true}

func (c *Client) engineBackends(ctx context.Context, recipe string) (map[string]npuBackendStatus, error) {
	var info struct {
		Recipes map[string]struct {
			Backends map[string]npuBackendStatus `json:"backends"`
		} `json:"recipes"`
	}
	if err := c.request(ctx, "GET", "/system-info", nil, &info); err != nil {
		return nil, err
	}
	return info.Recipes[recipe].Backends, nil
}

// installEngineBackend installs the engine recipe's models run on before one
// downloads, so a refused install costs seconds, not a 38 GB download. It
// mirrors LemonadeClient.ensure_engine_backend.
func (c *Client) installEngineBackend(ctx context.Context, recipe string) error {
	backends, err := c.engineBackends(ctx, recipe)
	if err != nil {
		return err
	}
	name := ""
	for n, b := range backends {
		if b.State == "installed" {
			return nil
		}
		if backendFixable[b.State] && (name == "" || n < name) {
			name = n
		}
	}
	if name == "" {
		return fmt.Errorf("this Lemonade reports no %s backend it can install on this PC. Update Lemonade, or choose another model", recipe)
	}
	body := localBackendInstall{Recipe: recipe, Backend: name}
	for _, force := range []bool{false, true} {
		if force {
			body.Force = true
		}
		if err := c.request(ctx, "POST", "/install", body, nil); err != nil {
			return fmt.Errorf("Lemonade couldn't install it (%s:%s): %w. %s", recipe, name, err, engineDownloadHint(recipe))
		}
		if backends, err = c.engineBackends(ctx, recipe); err != nil {
			return err
		}
		if !backendFixable[backends[name].State] {
			break
		}
	}
	if s := backends[name]; s.State != "installed" {
		state := s.State
		if state == "" {
			state = "not reported"
		}
		return fmt.Errorf("Lemonade's %s:%s backend isn't ready after installing it (%s). %s", recipe, name, state, engineDownloadHint(recipe))
	}
	return nil
}

// engineDownloadHint mirrors engine_download_hint in lemonade_client.py.
func engineDownloadHint(recipe string) string {
	return fmt.Sprintf("Lemonade downloads its %s engine from GitHub. Check that this PC "+
		"can reach github.com and try again later: GitHub limits how often one "+
		"network may ask, so a shared office, campus or CI network can be refused "+
		"for up to an hour.", recipe)
}
