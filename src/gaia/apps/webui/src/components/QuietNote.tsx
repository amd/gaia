// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useState, type ReactNode } from 'react';
import './QuietNote.css';

/**
 * A caveat shown as a short chip instead of a sentence under every turn.
 * The full text is its tooltip, and a click (or Enter) opens it beneath for touch and keyboard.
 */
export function QuietNote({ icon, label, text, className, children }: {
    icon: ReactNode;
    label: string;
    text: string;
    className?: string;
    /** More detail shown under the text once opened. */
    children?: ReactNode;
}) {
    const [open, setOpen] = useState(false);
    const id = useId();
    return (
        <div className={`quiet-note${className ? ` ${className}` : ''}`}>
            <button
                type="button"
                className="quiet-note-chip"
                aria-expanded={open}
                aria-controls={id}
                title={open ? undefined : text}
                onClick={() => setOpen((v) => !v)}
            >
                {icon}
                <span>{label}</span>
            </button>
            {open && (
                <div id={id} className="quiet-note-detail" role="note">
                    {text}
                    {children}
                </div>
            )}
        </div>
    );
}
