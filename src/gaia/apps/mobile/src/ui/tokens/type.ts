// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The phone scale, on Apple's text styles. Set here, not taken from the desktop: its sizes suit
// Source Sans 3, and the phone still ships Inter, which is wider.
// `display` is the greeting face and exists only on phones.
export const typeScale = {
    caption: 13,
    label: 14,
    ui: 15,
    body: 16,
    prose: 17,
    title: 20,
    display: 28,
} as const;

export type TypeRole = keyof typeof typeScale;
