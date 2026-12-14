// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { useT } from '../i18n/useT';
import { pauseUndo, resumeUndo, undoNow, useUndoStore, type UndoHold } from '../stores/undoStore';
import { Presence } from './motion';
import './UndoBar.css';

function UndoBarBody({ message, focus }: { message: UndoHold['message']; focus: boolean }) {
    const t = useT();
    const [hover, setHover] = useState(false);
    const [focused, setFocused] = useState(false);
    const button = useRef<HTMLButtonElement>(null);
    const paused = hover || focused;
    useEffect(() => {
        if (focus) button.current?.focus();
    }, [focus]);
    useEffect(() => {
        if (paused) pauseUndo(); else resumeUndo();
    }, [paused]);
    return (
        <div
            className="undo-bar"
            onMouseEnter={() => setHover(true)}
            onMouseLeave={() => setHover(false)}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
        >
            <span className="undo-bar-text" dir="auto">{t(message.key, message.params)}</span>
            <button type="button" className="undo-bar-action" ref={button} onClick={undoNow}>{t('undo.action')}</button>
        </div>
    );
}

/** The one Undo bar: what was just removed and an Undo for the next 5 s. The clock stops while it has focus or the pointer. */
export function UndoBar() {
    const entry = useUndoStore((s) => s.entry);
    return (
        <div className="undo-region" role="status" aria-live="polite" aria-atomic="true">
            <Presence show={!!entry} kind="slideUp">
                {entry ? <UndoBarBody key={entry.seq} message={entry.message} focus={entry.focus} /> : null}
            </Presence>
        </div>
    );
}
