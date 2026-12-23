// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Opens the "How to pair" screen; the router loads on use, so a composer test needn't import it. */
export async function openPairing(): Promise<void> {
    const { router } = await import('expo-router');
    router.push('/pair');
}
