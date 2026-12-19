// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build !computerusetest

package computeruse

import "testing"

func TestAReleasedBuildCannotBePointedAtAnotherEntry(t *testing.T) {
	t.Setenv("GAIA_COMPUTER_USE_TEST_TARGET", CredentialTarget+"-test-elsewhere")
	target, err := credentialTarget()
	if err != nil || target != CredentialTarget {
		t.Fatalf("credentialTarget() = %q, %v: want %q whatever the environment says", target, err, CredentialTarget)
	}
}
