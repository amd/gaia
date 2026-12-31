// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

interface NewChatPromptState {
    /** Text another screen left for the new-chat box, which takes it once, unsent. */
    prompt: string | null;
    leave(prompt: string | null): void;
}

export const useNewChatPromptStore = create<NewChatPromptState>((set) => ({
    prompt: null,
    leave: (prompt) => set({ prompt }),
}));
