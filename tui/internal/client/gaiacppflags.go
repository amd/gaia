// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
)

var (
	helpFlagRE    = regexp.MustCompile(`(?:^|[^\w-])(--[a-z][a-z0-9-]*)`)
	helpFlagsMu   sync.Mutex
	helpFlagsSeen = map[string]map[string]bool{}
)

// gaiacppKnownFlags lists every --flag the gaiacpp at bin prints under --help,
// read once per build. A variable so tests can answer for a program they fake.
var gaiacppKnownFlags = func(bin string) (map[string]bool, error) {
	info, err := os.Stat(bin)
	if err != nil {
		return nil, fmt.Errorf("could not read %s: %w", bin, err)
	}
	key := fmt.Sprintf("%s|%d|%d", bin, info.ModTime().UnixNano(), info.Size())
	helpFlagsMu.Lock()
	defer helpFlagsMu.Unlock()
	if known, ok := helpFlagsSeen[key]; ok {
		return known, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, bin, "--help").Output()
	if err != nil {
		return nil, fmt.Errorf("could not run %s --help to read its options: %w", bin, err)
	}
	known := parseHelpFlags(string(out))
	if len(known) == 0 {
		return nil, fmt.Errorf("%s --help listed no options: %q", bin, strings.TrimSpace(firstRunes(string(out), 200)))
	}
	helpFlagsSeen[key] = known
	return known, nil
}

func parseHelpFlags(help string) map[string]bool {
	known := map[string]bool{}
	for _, m := range helpFlagRE.FindAllStringSubmatch(help, -1) {
		known[m[1]] = true
	}
	return known
}

func firstRunes(s string, n int) string {
	r := []rune(s)
	if len(r) > n {
		r = r[:n]
	}
	return string(r)
}

// StubGaiacppFlagsForTest makes every gaiacpp look as new as this code, for
// tests whose agent program is a fake that prints no --help. It returns the undo.
func StubGaiacppFlagsForTest() func() {
	old := gaiacppKnownFlags
	gaiacppKnownFlags = func(string) (map[string]bool, error) {
		known := map[string]bool{}
		for _, part := range catalog.HarnessParts() {
			for _, f := range part.GaiacppFlagsWhenOff {
				known[f] = true
			}
		}
		for _, sw := range catalog.HarnessSwitches() {
			for _, f := range sw.GaiacppFlagsWhenOn {
				known[f] = true
			}
		}
		return known, nil
	}
	return func() { gaiacppKnownFlags = old }
}
