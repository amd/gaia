// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useMemo, useRef, type MutableRefObject } from 'react';
import { useChatStore } from '../stores/chatStore';
import { useNotificationStore, selectSessionPermissionPrompt } from '../stores/notificationStore';
import { useVoiceStore } from '../stores/voiceStore';
import { chatIdle, closeVoice, openVoice, type VoiceHost } from '../voice/controller';
import type { VoiceTurnTap } from '../voice/turnTap';
import { useMediaQuery } from './useMediaQuery';

/** Voice mode for one chat: each utterance is its next message; Stop is the chat's own. */
export function useVoiceMode(
    sessionId: string,
    isStreaming: boolean,
    sendMessageRef: MutableRefObject<(text?: string, options?: { voice?: VoiceTurnTap }) => Promise<boolean>>,
    handleStop: () => void,
) {
    const handleStopRef = useRef(handleStop);
    handleStopRef.current = handleStop;
    const streamingRef = useRef(isStreaming);
    streamingRef.current = isStreaming;
    const phone = useMediaQuery('(max-width: 640px)');
    const voiceOpen = useVoiceStore((s) => s.open && s.sessionId === sessionId);
    const voiceHost = useMemo<VoiceHost>(() => ({
        sendTurn: (text, tap) => {
            // At a turn's end the store is idle before the re-render that gives sendMessage the new isStreaming.
            if (useChatStore.getState().isStreaming || streamingRef.current) return false;
            sendMessageRef.current(text, { voice: tap });
            return true;
        },
        stopTurn: () => handleStopRef.current(),
        answerPermission: (allow) => {
            const prompt = selectSessionPermissionPrompt(sessionId)(useNotificationStore.getState());
            if (!prompt) return false;
            void useNotificationStore.getState().respondToPermission(prompt.id, allow ? 'allow' : 'deny');
            return true;
        },
    }), [sessionId, sendMessageRef]);
    const openVoiceMode = useCallback(() => openVoice(sessionId, voiceHost, { phone }), [sessionId, voiceHost, phone]);
    useEffect(() => () => { if (useVoiceStore.getState().sessionId === sessionId) closeVoice(); }, [sessionId]);
    useEffect(() => { if (!isStreaming) chatIdle(); }, [isStreaming]);
    return { phone, voiceOpen, openVoiceMode };
}
