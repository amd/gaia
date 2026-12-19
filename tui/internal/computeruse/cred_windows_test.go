// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"fmt"
	"os"
	"testing"
)

// A throwaway entry: these tests never read or write the real saved level.
func throwawayTarget(t *testing.T) string {
	t.Helper()
	target := fmt.Sprintf("gaia-tui-credential-test-%d", os.Getpid())
	t.Cleanup(func() {
		if err := deleteCredential(target); err != nil {
			t.Errorf("could not remove the test credential %s: %v", target, err)
		}
	})
	return target
}

func TestACredentialReadsBackAsWritten(t *testing.T) {
	target := throwawayTarget(t)
	if _, _, found, err := readTarget(target); err != nil || found {
		t.Fatalf("before writing: found=%v err=%v", found, err)
	}
	for _, secret := range []string{"system", "apps", "off"} {
		if err := writeCredential(target, secret); err != nil {
			t.Fatalf("write %q: %v", secret, err)
		}
		user, got, found, err := readTarget(target)
		if err != nil || !found {
			t.Fatalf("read after writing %q: found=%v err=%v", secret, found, err)
		}
		// The user name is what Python's keyring matches before it trusts the entry.
		if user != CredentialUser || got != secret {
			t.Fatalf("read back user=%q secret=%q, want %q and %q", user, got, CredentialUser, secret)
		}
	}
}

func TestDeletingAMissingCredentialIsNotAnError(t *testing.T) {
	if err := deleteCredential(fmt.Sprintf("gaia-tui-credential-test-missing-%d", os.Getpid())); err != nil {
		t.Fatal(err)
	}
}
