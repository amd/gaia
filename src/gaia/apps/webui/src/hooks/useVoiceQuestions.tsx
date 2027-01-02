// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import {
    useEffect, useLayoutEffect, useMemo, useRef, useState,
    type CSSProperties, type Dispatch, type KeyboardEvent, type SetStateAction,
} from 'react';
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
/** A returned question fades in this long and can't be pressed, so a double click on the permission doesn't answer it. */
const RETURN_HOLD_MS = 500;
const HOLD_STYLE = { '--duration-hold': `${RETURN_HOLD_MS}ms` } as CSSProperties;

/** A key still held from the permission card must not press a choice or send the answer. */
function ignoreRepeat(e: KeyboardEvent): void {
    const pressing = e.key === 'Enter' ? 'button, input' : e.key === ' ' ? 'button' : null;
    if (e.repeat && pressing && (e.target as Element).matches(pressing)) e.preventDefault();
}

/**
 * `held`: questions back from behind a permission card, not yet pressable.
 * `still`: their hover look is off until the pointer has really moved.
 */
function useReturnHold(permissionOpen: boolean, ids: string[]) {
    // Both set while rendering, so no render between the permission going and the hold is clickable.
    const [held, setHeld] = useState<string[]>([]);
    const behind = permissionOpen ? ids.filter((id) => !held.includes(id)) : [];
    if (behind.length) setHeld([...held, ...behind]);
    useEffect(() => {
        if (permissionOpen || !held.length) return;
        const timer = setTimeout(() => setHeld([]), RETURN_HOLD_MS);
        return () => clearTimeout(timer);
    }, [permissionOpen, held]);

    const [still, setStill] = useState(false);
    if (permissionOpen && ids.length && !still) setStill(true);
    const pointer = useRef('');
    useEffect(() => {
        if (!still) {
            pointer.current = '';
            return;
        }
        // A layout change can send a pointermove that hasn't moved, so positions are compared.
        const seen = (e: PointerEvent) => {
            const at = `${e.clientX},${e.clientY}`;
            if (!permissionOpen && e.type === 'pointermove' && pointer.current && at !== pointer.current) setStill(false);
            pointer.current = at;
        };
        window.addEventListener('pointerdown', seen, true);
        window.addEventListener('pointermove', seen, true);
        return () => {
            window.removeEventListener('pointerdown', seen, true);
            window.removeEventListener('pointermove', seen, true);
        };
    }, [still, permissionOpen]);

    return { held, still };
}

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

    const { held, still } = useReturnHold(permissionOpen, voiceQuestions.map((card) => (card.data as { request_id: string }).request_id));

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
                            className={`vs-held${permissionOpen ? ' is-aside' : ''}${still ? ' is-still' : ''}`}
                            style={HOLD_STYLE}
                            onKeyDown={ignoreRepeat}
                            inert={permissionOpen || held.includes((card.data as { request_id: string }).request_id)}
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
