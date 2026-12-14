// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build !windows && !linux && !darwin

package catalog

import "errors"

func installedRAMBytes() (uint64, error) {
	return 0, errors.New("installed RAM is not read on this OS")
}
