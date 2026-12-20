// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { ChevronRight, MousePointer2, PauseCircle } from 'lucide-react';
import { useT } from '../i18n/useT';
import './AgentActivity.css';

export const DESKTOP_READING_MS = 2400;

// Skip intermediate updates instead of queueing stale narrations. Interruptions
// and prompts must replace the current message immediately.
export function DesktopProgress({ label, urgent, open, toggle }: {
    label: string; urgent: boolean; open: boolean; toggle: () => void;
}) {
    const [shown, setShown] = useState(label);
    // tool_start can arrive one frame before tool_args. Hold meaningful
    // actions for reading, but let the detailed label replace that placeholder.
    const t = useT();
    const placeholder = shown === t('tool.pc_app.active') || shown === t('tool.pc_app.done');
    const since = useRef(Date.now());
    const pendingPrompt = useRef<string | null>(urgent ? label : null);
    useEffect(() => {
        if (label === shown) return;
        const update = () => {
            since.current = Date.now();
            setShown(label);
        };
        if (urgent || placeholder || shown === pendingPrompt.current) { pendingPrompt.current = urgent ? label : null; update(); return; }
        const timer = window.setTimeout(update, Math.max(0, DESKTOP_READING_MS - (Date.now() - since.current)));
        return () => window.clearTimeout(timer);
    }, [label, urgent, shown, placeholder]);
    const Icon = urgent ? PauseCircle : MousePointer2;
    return (
        <button className={`flow-steps-summary desktop-progress${urgent ? ' attention' : ' is-live'}`}
            aria-expanded={open} onClick={toggle}>
            <Icon size={15} aria-hidden="true" />
            <span role="status" aria-atomic="true"><span key={shown}>{shown}</span></span>
            <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />
        </button>
    );
}
