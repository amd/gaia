// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useIsFocused, useRouter } from 'expo-router';
import { useCallback } from 'react';

import { NewChatScreen } from '@/features/new-chat';

export default function NewChat() {
    const router = useRouter();
    // The start screen and /new both stay mounted; only the one on screen takes a waiting prompt.
    const focused = useIsFocused();
    const open = useCallback(
        (id: string) => router.replace({ pathname: '/chat/[id]', params: { id } }),
        [router],
    );
    return <NewChatScreen onOpen={open} takesPrompt={focused} />;
}
