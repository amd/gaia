// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build darwin

package catalog

import "golang.org/x/sys/unix"

func installedRAMBytes() (uint64, error) {
	return unix.SysctlUint64("hw.memsize")
}
