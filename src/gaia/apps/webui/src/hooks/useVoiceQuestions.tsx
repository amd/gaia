// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useMemo, useRef, type Dispatch, type SetStateAction } from 'react';
import { PermissionPrompt } from '../components/PermissionPrompt';
import { NeedsInputCard } from '../components/render/NeedsInputCard';
import { VoiceScreen } from '../components/voice/VoiceScreen';
import { VoiceWaitingLine } from '../components/voice/VoiceWaitingLine';
import { useChatStore } from '../stores/chatStore';
import { selectSessionPermissionPrompt, useNotificationStore } from '../stores/notificationStore';
import { useVoiceStore } from '../stores/voiceStore';
import type { RenderCardData } from '../types';
import { questionTyped } from '../voice/controller';

const NO_CARDS: RenderCardData[] = [];

/** Voice mode's side of GAIA's mid-turn questions: the cards the chat still shows, and the voice screen. */
export function useVoiceQuestions({ sessionId, voiceOpen, phone, cards, setInput, followToEnd }: {
    sessionId: string;
    voiceOpen: boolean;
    phone: boolean;
    cards: RenderCardData[];
    setInput: Dispatch<SetStateAction<string>>;
    followToEnd: () => void;
}) {
    const permissionOpen = useNotificationStore((s) => !!selectSessionPermissionPrompt(sessionId)(s));
    const lapsed = useVoiceStore((s) => s.lapsed);
    // An open question moves to the voice screen, so there is only ever one card to answer.
    const liveQuestions = useChatStore((s) => s.liveQuestions);
    const voiceQuestions = useMemo(() => (voiceOpen ? cards.filter((card) => {
        if (card.render !== 'needs_input') return false;
        const id = (card.data as { request_id: string }).request_id;
        return liveQuestions[id]?.sessionId === sessionId || lapsed.includes(id);
    }) : NO_CARDS), [voiceOpen, cards, liveQuestions, lapsed, sessionId]);
    const chatCards = useMemo(() => (voiceQuestions.length ? cards.filter((card) => !voiceQuestions.includes(card)) : cards),
        [cards, voiceQuestions]);

    // A half-typed answer left on the voice screen moves to the message box, which now answers that question.
    const voiceDrafts = useRef(new Map<string, string>());
    useEffect(() => {
        if (voiceOpen) return;
        for (const [requestId, text] of voiceDrafts.current) {
            const open = useChatStore.getState().liveQuestions[requestId]?.sessionId === sessionId;
            if (open && text.trim()) setInput((current) => current || text);
        }
        voiceDrafts.current.clear();
    }, [voiceOpen, sessionId, setInput]);

    // A card handed back by voice mode, or turning into its note, is followed like new text.
    useLayoutEffect(() => {
        followToEnd();
        const late = setTimeout(followToEnd, 100);
        return () => clearTimeout(late);
    }, [voiceOpen, liveQuestions, followToEnd]);

    const voiceScreen = voiceOpen && (
        <VoiceScreen
            phone={phone}
            prompt={(
                <>
                    <PermissionPrompt sessionId={sessionId} />
                    {permissionOpen && <VoiceWaitingLine sessionId={sessionId} />}
                    {voiceQuestions.map((card) => (
                        // Behind a permission card it stays mounted, keeping its text, but out of reach.
                        <div
                            key={(card.data as { request_id: string }).request_id}
                            className={`vs-held${permissionOpen ? ' is-aside' : ''}`}
                            inert={permissionOpen}
                        >
                            <NeedsInputCard
                                data={card.data}
                                ownField
                                onDraft={(text) => voiceDrafts.current.set((card.data as { request_id: string }).request_id, text)}
                                onTyping={(hasText) => questionTyped((card.data as { request_id: string }).request_id, hasText)}
                            />
                        </div>
                    ))}
                </>
            )}
        />
    );

    return { chatCards, voiceScreen };
}
