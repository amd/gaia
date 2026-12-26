// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

export interface ForgetNotice {
    name: string;
    /** `retry`: finishing the leave failed and is tried again at the next start. `unreached`: the PC could not be told, and nothing retries. */
    kind: 'retry' | 'unreached';
}

interface ForgetNoticeState {
    /** A PC that is gone from this phone but may still list it. */
    notice: ForgetNotice | null;
    show(name: string, kind: ForgetNotice['kind']): void;
    dismiss(): void;
}

export const useForgetNoticeStore = create<ForgetNoticeState>((set) => ({
    notice: null,
    show: (name, kind) => set({ notice: { name, kind } }),
    dismiss: () => set({ notice: null }),
}));
