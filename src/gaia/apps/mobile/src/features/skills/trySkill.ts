// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { router } from 'expo-router';

import { openNewChat } from '@/features/nav/navigation';
import type { useT } from '@/i18n/useT';
import { useNewChatPromptStore } from '@/state/newChatPrompt';

/** Opens a new chat with a request for this skill in the box, for the person to read and send. */
export function trySkill(name: string, t: ReturnType<typeof useT>): void {
    useNewChatPromptStore.getState().leave(t.bare('settings.skills.tryPrompt', { name }));
    openNewChat(router);
}
