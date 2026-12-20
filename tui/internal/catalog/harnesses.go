// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package catalog

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"runtime"
)

// Harness is a program that can answer as the GAIA agent (flagship_agent in config.json).
type Harness struct {
	Name     string `json:"name"`
	Native   bool   `json:"native"`
	Label    string `json:"label"`
	Status   string `json:"status"`
	Runnable bool   `json:"runnable"`
}

//go:embed harnesses.json
var harnessesJSON []byte

// harnessDefault is which harness runs when the user never chose one.
type harnessDefault struct {
	Harness         string   `json:"harness"`
	NativePlatforms []string `json:"native_platforms"`
	Elsewhere       string   `json:"elsewhere"`
}

var harnesses, defaultHarness = func() ([]Harness, harnessDefault) {
	var doc struct {
		Harnesses []Harness      `json:"harnesses"`
		Default   harnessDefault `json:"default"`
	}
	if err := json.Unmarshal(harnessesJSON, &doc); err != nil {
		panic(fmt.Sprintf("catalog: harnesses.json is not valid: %v", err))
	}
	if doc.Default.Harness == "" || doc.Default.Elsewhere == "" {
		panic("catalog: harnesses.json has no default harness")
	}
	return doc.Harnesses, doc.Default
}()

// platformKey is GOOS/GOARCH in the release's platform names (win32-x64),
// the ones gaia.daemon.sidecars.platform.current_platform_key gives.
func platformKey(goos, goarch string) string {
	osName := goos
	if goos == "windows" {
		osName = "win32"
	}
	arch := goarch
	if goarch == "amd64" {
		arch = "x64"
	}
	return osName + "-" + arch
}

// DefaultFlagshipChoice is the flagship_agent value that runs when none is
// saved: gaiacpp on a PC a release builds it for, else gaiapy. It mirrors
// gaia.harnesses.default_harness, so both apps run the same program.
func DefaultFlagshipChoice() string {
	return defaultFlagshipChoiceFor(runtime.GOOS, runtime.GOARCH)
}

func defaultFlagshipChoiceFor(goos, goarch string) string {
	key := platformKey(goos, goarch)
	for _, p := range defaultHarness.NativePlatforms {
		if p == key {
			return defaultHarness.Harness
		}
	}
	return defaultHarness.Elsewhere
}

// HarnessNamed is the harness called name, and whether this build knows it.
func HarnessNamed(name string) (Harness, bool) {
	for _, h := range harnesses {
		if h.Name == name {
			return h, true
		}
	}
	return Harness{}, false
}

// HarnessLabel is the name both apps show for the harness called name:
// "Full-featured" or "Fast and light". A name this build does not know is
// returned unchanged, so a caller still has something to show.
func HarnessLabel(name string) string {
	if h, ok := HarnessNamed(name); ok && h.Label != "" {
		return h.Label
	}
	return name
}
