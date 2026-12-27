// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"runtime"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
)

// twinRegisterTimeout bounds a registration: the weights are the original
// model's, already on disk, so Lemonade answers in seconds.
const twinRegisterTimeout = 30 * time.Second

// ErrTwinNeedsDownload marks a text-only twin that was not registered because
// the model it shares its weights with is not downloaded: registering it would
// download them.
var ErrTwinNeedsDownload = errors.New("its weights are not downloaded")

// TwinRemedy is how image reading is turned back on from outside a chat.
var TwinRemedy = twinRemedy(runtime.GOOS)

func twinRemedy(goos string) string {
	const set = "`gaia config set harness_parts "
	how := set + `'{"image_reading":true}'` + "`"
	if goos == "windows" {
		// Windows PowerShell 5.1 and cmd.exe drop inner quotes that aren't escaped.
		how = set + `'{\"image_reading\":true}'` + "` in Windows PowerShell, " +
			set + `"{\"image_reading\":true}"` + "` in Command Prompt, " +
			how + " in PowerShell 7.3+ and Git Bash,"
	}
	return "Check Lemonade is running, or turn image reading back on with " + how +
		" or in the app under Settings › Abilities"
}

// EnsureTextTwin registers model with Lemonade when it is a text-only twin
// (catalog/harness_modes.json) the server does not list yet: Lemonade answers
// 404 to a load of a twin it has never seen. It registers only when the model
// the twin shares its weights with is downloaded, so nothing is fetched; when
// it is not, the error is ErrTwinNeedsDownload. It reports whether it
// registered one; any other model, and a twin already listed, is left alone.
func (c *Client) EnsureTextTwin(ctx context.Context, model string) (bool, error) {
	twin, ok := catalog.TextTwinRegistration(model)
	if !ok {
		return false, nil
	}
	base := c.current()
	fail := func(doing string, err error) (bool, error) {
		return false, fmt.Errorf("could not %s %s (%s) on Lemonade at %s: %w. %s",
			doing, twin.DisplayName, twin.ID, base, err, TwinRemedy)
	}
	var listed struct {
		Data []Model `json:"data"`
	}
	if err := c.request(ctx, "GET", "/models?show_all=true", nil, &listed); err != nil {
		return fail("look up", err)
	}
	original, _ := catalog.VisionOriginal(twin.ID)
	downloaded := false
	for _, m := range listed.Data {
		if SameLocalID(m.ID, twin.ID) {
			return false, nil
		}
		downloaded = downloaded || (SameLocalID(m.ID, original) && m.Downloaded)
	}
	if !downloaded {
		return false, fmt.Errorf("%s (%s) was not set up on Lemonade at %s: %s is not downloaded there, and %w",
			twin.DisplayName, twin.ID, base, original, ErrTwinNeedsDownload)
	}
	if err := c.registerTwin(ctx, base, twin); err != nil {
		return fail("register", err)
	}
	return true, nil
}

func (c *Client) registerTwin(ctx context.Context, base string, twin catalog.TwinRegistration) error {
	// No mmproj: leaving the vision projector out is what makes it the twin.
	body, err := json.Marshal(map[string]string{
		"model_name": twin.ID, "checkpoint": twin.Checkpoint, "recipe": twin.Recipe,
	})
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/pull", bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("invalid Lemonade address")
	}
	req.Header.Set("Content-Type", "application/json")
	key, err := APIKeyFor(ctx, base)
	if err != nil {
		return err
	}
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	httpc := &http.Client{Timeout: twinRegisterTimeout, CheckRedirect: c.HTTP.CheckRedirect}
	resp, err := httpc.Do(req)
	if err != nil {
		return fmt.Errorf("Lemonade did not answer the registration (%v)", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var env errorEnvelope
		_ = json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&env)
		if env.Error.Message != "" {
			return fmt.Errorf("Lemonade refused it (HTTP %d): %s", resp.StatusCode, env.Error.Message)
		}
		return fmt.Errorf("Lemonade refused it (HTTP %d)", resp.StatusCode)
	}
	return nil
}
