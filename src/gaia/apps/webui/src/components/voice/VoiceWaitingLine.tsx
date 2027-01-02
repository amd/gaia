// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { timeLeftText, useTimeLeft } from '../render/NeedsInputCard';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { useVoiceStore } from '../../stores/voiceStore';

/** The longest wait a question can be given, so the room kept for the line always fits it. */
const LONGEST_WAIT_MS = 600_000;
const GAP_PX = 10;

/**
 * Under a permission card: says a question comes next. Its room is taken from the
 * empty part of the captions and held while the card is open, so nothing moves when
 * the line comes or goes; without that room it is left out.
 */
export function VoiceWaitingLine({ sessionId }: { sessionId: string }) {
    const t = useT();
    const requestId = useChatStore((s) => Object.keys(s.liveQuestions)
        .find((id) => s.liveQuestions[id].sessionId === sessionId && !(id in s.questionAnswers)));
    const expiresAt = useChatStore((s) => (requestId ? s.liveQuestions[requestId]?.expiresAt : null));
    const left = useTimeLeft(expiresAt);
    const text = !requestId ? ''
        : left ? t('voice.questionAfterTimed', { time: timeLeftText(left, t) }) : t('voice.questionAfter');
    // A screen reader hears it as it appears, not at every change of the figure.
    const heard = useMemo(() => text, [requestId]); // eslint-disable-line react-hooks/exhaustive-deps -- the text then, not each change of the figure

    const words = useVoiceStore((s) => `${s.heard}\n${s.caption?.text ?? ''}`);
    const box = useRef<HTMLDivElement>(null);
    const size = useRef<HTMLParagraphElement>(null);
    const [fits, setFits] = useState(false);
    useLayoutEffect(() => {
        const lower = box.current?.closest<HTMLElement>('.vs-lower');
        const caps = lower?.querySelector<HTMLElement>('.vs-caps');
        if (!lower || !caps) return;
        const measure = () => {
            const need = size.current!.offsetHeight + GAP_PX;
            const parts = Array.from(caps.children) as HTMLElement[];
            const filled = parts.filter((part) => part.textContent);
            const used = filled.reduce((sum, part) => sum + part.offsetHeight, 0)
                + (parseFloat(getComputedStyle(caps).rowGap) || 0) * Math.max(0, filled.length - 1);
            const room = parseFloat(getComputedStyle(caps).getPropertyValue('--vs-caps-min')) - used;
            const ok = need <= room;
            lower.style.setProperty('--vs-line-room', ok ? `${need}px` : '0px');
            lower.classList.toggle('has-line', ok);
            setFits(ok);
        };
        measure();
        const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
        [size.current!, caps, ...Array.from(caps.children)].forEach((el) => observer?.observe(el));
        return () => {
            observer?.disconnect();
            lower.style.removeProperty('--vs-line-room');
            lower.classList.remove('has-line');
        };
    }, [words]);

    return (
        <div ref={box} className={`vs-after${fits ? '' : ' is-left-out'}`}>
            <p ref={size} className="vs-after-size" aria-hidden="true">
                {t('voice.questionAfterTimed', { time: timeLeftText(LONGEST_WAIT_MS, t) })}
            </p>
            <p className={`vs-after-line${text ? ' is-on' : ''}`} aria-hidden="true">{text}</p>
            <p className="vs-heard" role="status">{heard}</p>
        </div>
    );
}
