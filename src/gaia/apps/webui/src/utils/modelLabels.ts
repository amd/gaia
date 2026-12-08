// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { WarmUpStatus } from '../types';

/** "your GPU", "your NPU", "the CPU"; null when the device is unknown. */
export function deviceLabel(device: WarmUpStatus['device']): string | null {
    if (device === 'gpu') return 'your GPU';
    if (device === 'npu') return 'your NPU';
    if (device === 'cpu') return 'the CPU';
    return null;
}

/** "23.3 GB", or "under 1 GB" for the embedding model. */
export function formatGb(gb: number): string {
    return gb < 1 ? 'under 1 GB' : `${gb.toFixed(1)} GB`;
}

/** Every GPU Lemonade reported, from a preflight or status report; empty when none. */
export function gpuNames(report: { gpu_name?: string | null; gpu_names?: string[] } | null | undefined): string[] {
    if (report?.gpu_names?.length) return report.gpu_names;
    return report?.gpu_name ? [report.gpu_name] : [];
}
