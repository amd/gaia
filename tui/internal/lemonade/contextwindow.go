// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"testing"

	"github.com/amd/gaia/tui/internal/daemon"
)

const contextWindowPath = daemon.APIPrefix + "/lemonade/context-window"

// fetchContextWindow asks the daemon (host API 1.6+) for the window model
// loads with on this PC; nil for a cloud model. A var so tests never reach a daemon.
var fetchContextWindow = func(ctx context.Context, model string) (*int, error) {
	if testing.Testing() {
		return nil, errors.New("a test reached the real GAIA daemon; stub it with lemonade.StubContextWindowForTest")
	}
	path := contextWindowPath + "?" + url.Values{"model": {model}}.Encode()
	body, err := daemon.CallContext(ctx, http.MethodGet, path, nil, true,
		"work out the context window for "+model, "")
	if err != nil {
		return nil, err
	}
	var answer struct {
		CtxSize *int `json:"ctx_size"`
	}
	if err := json.Unmarshal(body, &answer); err != nil {
		return nil, fmt.Errorf("the GAIA daemon answered %s with something unreadable: %v", contextWindowPath, err)
	}
	return answer.CtxSize, nil
}

// ContextWindow is the window model loads with on this PC, as the Agent UI
// sends gaiacpp: the size chosen in Settings, else sized to memory. The daemon
// works it out so the terminal app keeps no copy of that rule. 0 for a cloud
// model, which has no local window.
func ContextWindow(ctx context.Context, model string) (int, error) {
	if IsCloudID(model) {
		return 0, nil
	}
	window, err := fetchContextWindow(ctx, model)
	if err != nil {
		return 0, err
	}
	if window == nil {
		return 0, nil
	}
	if *window < 1024 {
		return 0, fmt.Errorf("the GAIA daemon gave %s a context window of %d tokens; it must be 1024 or more", model, *window)
	}
	return *window, nil
}

// StubContextWindowForTest replaces the daemon call.
func StubContextWindowForTest(fn func(ctx context.Context, model string) (*int, error)) (restore func()) {
	old := fetchContextWindow
	fetchContextWindow = fn
	return func() { fetchContextWindow = old }
}
