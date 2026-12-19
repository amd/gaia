// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build computerusetest

package computeruse

import (
	"fmt"
	"os"
	"strings"
)

// A GAIA built with -tags computerusetest keeps the level in a throwaway
// entry, so a test can drive a real raise without touching the real one. It
// only moves where the level is read and written: every check and the typed
// confirmation still run. No release is built with this tag.
const (
	TestTargetEnv    = "GAIA_COMPUTER_USE_TEST_TARGET"
	TestTargetPrefix = CredentialTarget + "-test-"
)

func credentialTarget() (string, error) {
	target := strings.TrimSpace(os.Getenv(TestTargetEnv))
	if !strings.HasPrefix(target, TestTargetPrefix) || target == TestTargetPrefix {
		return "", fmt.Errorf("this GAIA is a test build (-tags computerusetest): set %s to an entry named %s<something>",
			TestTargetEnv, TestTargetPrefix)
	}
	return target, nil
}
