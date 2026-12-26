// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build !computerusetest

package computeruse

// credentialTarget is the entry the level is kept in. A released GAIA has no
// way to be pointed at another: nothing in its environment or config is read.
func credentialTarget() (string, error) { return CredentialTarget, nil }
