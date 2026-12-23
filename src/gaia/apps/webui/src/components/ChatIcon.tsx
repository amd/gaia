// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState } from 'react';
import { CHAT_ICONS, NEUTRAL_ICON, chatHue, chatIconName, type ChatIconName } from '../utils/chatIcons';
import { prefersReducedMotion } from '../utils/motion';
import './ChatIcon.css';

/** The last icon each chat was drawn with in this window, so a row that remounts doesn't arrive twice. */
const lastDrawn = new Map<string, ChatIconName>();

/** `with-title` when the icon came just now, together with the chat's title; `late` when a status sat in its place. */
type Arrival = 'with-title' | 'late' | null;

/**
 * Set while a chat's first real icon replaces the neutral one it had. A chat already
 * named when the list loads never arrives. `paused`: something else is in the icon's place.
 */
export function useIconArrival(sessionId: string, name: string | undefined, chosen: boolean, paused: boolean): [Arrival, () => void] {
    const [arrival, setArrival] = useState<Arrival>(null);
    const wasPaused = useRef(paused);
    const icon = chatIconName(name);
    useLayoutEffect(() => {
        const late = wasPaused.current;
        wasPaused.current = paused;
        if (paused) {
            // A new chat works from its first moment, so its neutral icon is only ever implied.
            if (icon === NEUTRAL_ICON) lastDrawn.set(sessionId, icon);
            return;
        }
        const before = lastDrawn.get(sessionId);
        lastDrawn.set(sessionId, icon);
        if (before === NEUTRAL_ICON && icon !== NEUTRAL_ICON && !chosen && !prefersReducedMotion()) {
            setArrival(late ? 'late' : 'with-title');
        }
    }, [sessionId, icon, chosen, paused]);
    return [arrival, () => setArrival(null)];
}

/** A chat's icon: outline in its hue over a faint fill of the same hue. Decoration; the title names the chat. */
export function ChatIcon({ name, hue, size = 16, arriving = false, onArrived }: {
    name?: string;
    hue?: string;
    size?: number;
    arriving?: boolean;
    onArrived?: () => void;
}) {
    const icon = chatIconName(name);
    const Glyph = CHAT_ICONS[icon].icon;
    const Neutral = CHAT_ICONS[NEUTRAL_ICON].icon;
    return (
        <span className={`chat-icon${arriving ? ' is-arriving' : ''}`} data-icon={icon} aria-hidden="true">
            <Glyph size={size} className="duo" data-hue={chatHue(hue, icon)} onAnimationEnd={(e) => { if (e.target === e.currentTarget) onArrived?.(); }} />
            {arriving && <Neutral size={size} className="duo chat-icon-leaving" data-hue="neutral" />}
        </span>
    );
}
