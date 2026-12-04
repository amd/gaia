// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"bytes"
	"context"
	"os/exec"
	"sync"
	"time"
)

// A gaiacpp from an older GAIA release may still be installed, and it exits on
// an argument it doesn't know. So the session flags go only to a gaiacpp whose
// own help lists them.
var (
	nativeSessionsMu    sync.Mutex
	nativeSessionsKnown = map[string]bool{}
)

const nativeHelpTimeout = 5 * time.Second

// NativeKeepsSessions reports whether the gaiacpp at bin takes --history-file
// and --session-kind. A binary that can't be asked is treated as one that
// doesn't: the session then runs unlisted, as it did before gaiacpp kept any.
func NativeKeepsSessions(bin string) bool {
	nativeSessionsMu.Lock()
	defer nativeSessionsMu.Unlock()
	if known, ok := nativeSessionsKnown[bin]; ok {
		return known
	}
	ctx, cancel := context.WithTimeout(context.Background(), nativeHelpTimeout)
	defer cancel()
	out, err := exec.CommandContext(ctx, bin, "--help").CombinedOutput()
	keeps := bytes.Contains(out, []byte(HistoryFileFlag)) && bytes.Contains(out, []byte(SessionKindFlag))
	// A help that could not be read (a timeout, a missing file) is asked for again next time.
	if err == nil || keeps {
		nativeSessionsKnown[bin] = keeps
	}
	return keeps
}
