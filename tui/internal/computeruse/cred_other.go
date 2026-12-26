// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build !windows

package computeruse

const credentialStore = false

func readCredential() (string, bool, error) { return "", false, ErrUnsupported }

func writeCredential(string, string) error { return ErrUnsupported }
