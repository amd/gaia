// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build computerusetest && windows

package computeruse

// DeleteTestEntry removes the throwaway entry a test build wrote.
func DeleteTestEntry() error {
	target, err := credentialTarget()
	if err != nil {
		return err
	}
	return deleteCredential(target)
}
