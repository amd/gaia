// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build race

package chat

// The race detector slows the code several times over.
const raceSlowdown = 5
