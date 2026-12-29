// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build !windows

package computeruse

// Computer use is Windows only, so a raise is refused here before the chain would matter.
func readAncestors() ([]Process, error) { return nil, nil }

func readJobStarters() ([]Process, error) { return nil, nil }
